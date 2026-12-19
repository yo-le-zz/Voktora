//! Voktora — liaisons Python des crates Rust (`crates/`). Extension optionnelle.
//!
//! Chaque fonction a un équivalent en Python pur dans `voktora/core/native.py` (utilisé quand cette
//! extension n'est pas installée) et doit rester **strictement équivalente** : mêmes résultats,
//! mêmes règles pour les liens symboliques, annulation par la même voie.
//!
//! Fonctions exposées :
//!   * `scan_tree(path)`                       -> (nb_fichiers, octets)        vk-fs
//!   * `disk_usage(path)`                      -> (octets sur disque, fichiers) vk-fs
//!   * `crc32_files(paths, threads)`           -> [crc32 | None, …]            vk-hash
//!   * `sha256_files(paths, cancel, progress)` -> [sha256 hex | None, …]       vk-hash
//!   * `search_tree(...)`                      -> [(chemin, ligne, texte)]     vk-search
//!   * `index_search(...)`                     -> [(chemin, ligne, texte)]     vk-index (index persistant)
//!   * `Watcher(paths, callback, debounce_ms)` -> surveillance de dossiers      vk-watch
//!   * `copy_tree(src, dst, callback, threads)`-> (nb_fichiers, octets) | None copie parallèle (ici)
//!
//! Le GIL est relâché pendant tout le travail ; il n'est repris que pour appeler les fonctions de
//! progression ou d'annulation (au plus ~20 fois par seconde).

use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

use std::collections::HashSet;

use pyo3::exceptions::{PyInterruptedError, PyOSError};
use pyo3::prelude::*;
use rayon::prelude::*;

const CHUNK: usize = 4 * 1024 * 1024;
const PROGRESS_INTERVAL: Duration = Duration::from_millis(50);

fn thread_count(threads: usize) -> usize {
    if threads == 0 {
        std::thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(2)
            .min(8)
    } else {
        threads
    }
}

/// Pool partagé (créé une seule fois) pour le cas courant `threads == 0` ; pool dédié sinon.
fn build_pool(threads: usize) -> PyResult<Arc<rayon::ThreadPool>> {
    static SHARED: OnceLock<Arc<rayon::ThreadPool>> = OnceLock::new();
    if threads == 0 {
        if let Some(pool) = SHARED.get() {
            return Ok(pool.clone());
        }
    }
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(thread_count(threads).max(1))
        .build()
        .map(Arc::new)
        .map_err(|e| PyOSError::new_err(format!("pool de threads : {e}")))?;
    if threads == 0 {
        return Ok(SHARED.get_or_init(|| pool).clone());
    }
    Ok(pool)
}

// ─────────────────────────── scan_tree ───────────────────────────

#[pyfunction]
fn scan_tree(py: Python<'_>, path: String) -> PyResult<(u64, u64)> {
    let pool = build_pool(0)?;
    Ok(py.detach(|| pool.install(|| vk_fs::scan_dir(Path::new(&path)))))
}

#[pyfunction]
fn disk_usage(py: Python<'_>, path: String) -> PyResult<(u64, u64)> {
    let pool = build_pool(0)?;
    Ok(py.detach(|| pool.install(|| vk_fs::disk_usage(Path::new(&path)))))
}

// ─────────────────────────── copy_tree ───────────────────────────

struct Job {
    src: PathBuf,
    dst: PathBuf,
    size: u64,
}

struct Plan {
    dirs: Vec<PathBuf>,
    files: Vec<Job>,
    links: Vec<(PathBuf, PathBuf)>,
}

fn plan_copy(src: &Path, dst: &Path) -> std::io::Result<Plan> {
    let mut plan = Plan {
        dirs: vec![dst.to_path_buf()],
        files: Vec::new(),
        links: Vec::new(),
    };
    let mut stack = vec![(src.to_path_buf(), dst.to_path_buf())];
    while let Some((from, to)) = stack.pop() {
        for entry in fs::read_dir(&from)? {
            let entry = entry?;
            let kind = entry.file_type()?;
            let target = to.join(entry.file_name());
            if kind.is_symlink() {
                plan.links.push((entry.path(), target));
            } else if kind.is_dir() {
                plan.dirs.push(target.clone());
                stack.push((entry.path(), target));
            } else {
                let size = entry.metadata().map(|m| m.len()).unwrap_or(0);
                plan.files.push(Job {
                    src: entry.path(),
                    dst: target,
                    size,
                });
            }
        }
    }
    Ok(plan)
}

/// Pont vers la fonction de progression Python, partagé entre les threads.
struct Progress {
    callback: Option<Py<PyAny>>,
    done: AtomicU64,
    cancelled: AtomicBool,
    last: Mutex<Instant>,
    error: Mutex<Option<PyErr>>,
}

impl Progress {
    fn advance(&self, bytes: u64, name: &str, force: bool) {
        let total = self.done.fetch_add(bytes, Ordering::Relaxed) + bytes;
        let Some(callback) = &self.callback else {
            return;
        };
        {
            let mut last = self.last.lock().unwrap();
            if !force && last.elapsed() < PROGRESS_INTERVAL {
                return;
            }
            *last = Instant::now();
        }
        Python::attach(|py| match callback.call1(py, (total, name)) {
            // La fonction renvoie False pour demander l'annulation ; None / True = continuer.
            Ok(value) => {
                if let Ok(flag) = value.extract::<bool>(py) {
                    if !flag {
                        self.cancelled.store(true, Ordering::Relaxed);
                    }
                }
            }
            Err(err) => {
                self.cancelled.store(true, Ordering::Relaxed);
                *self.error.lock().unwrap() = Some(err);
            }
        });
    }

    fn should_stop(&self) -> bool {
        self.cancelled.load(Ordering::Relaxed)
    }
}

fn copy_one(job: &Job, progress: &Progress) -> std::io::Result<()> {
    let result = copy_content(job, progress);
    // Un fichier tronqué (annulation, disque plein…) ne doit pas passer pour une copie valide.
    if result.is_err() || progress.should_stop() {
        let _ = fs::remove_file(&job.dst);
    }
    result
}

fn copy_content(job: &Job, progress: &Progress) -> std::io::Result<()> {
    let name = job
        .src
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();
    let mut reader = File::open(&job.src)?;
    let mut writer = File::create(&job.dst)?;
    let mut buffer = vec![0u8; CHUNK.min((job.size as usize).max(64 * 1024))];
    loop {
        if progress.should_stop() {
            return Ok(());
        }
        let read = reader.read(&mut buffer)?;
        if read == 0 {
            break;
        }
        writer.write_all(&buffer[..read])?;
        progress.advance(read as u64, &name, false);
    }
    // Équivalent de shutil.copystat : droits et date de modification (échec silencieux).
    if let Ok(meta) = reader.metadata() {
        let _ = fs::set_permissions(&job.dst, meta.permissions());
        if let Ok(modified) = meta.modified() {
            let _ = writer.set_modified(modified);
        }
    }
    Ok(())
}

#[cfg(unix)]
fn make_link(src: &Path, dst: &Path) -> std::io::Result<()> {
    std::os::unix::fs::symlink(fs::read_link(src)?, dst)
}

#[cfg(windows)]
fn make_link(src: &Path, dst: &Path) -> std::io::Result<()> {
    let target = fs::read_link(src)?;
    if fs::metadata(src).map(|m| m.is_dir()).unwrap_or(false) {
        std::os::windows::fs::symlink_dir(target, dst)
    } else {
        std::os::windows::fs::symlink_file(target, dst)
    }
}

/// Copie `src` dans `dst` (dossier créé si besoin, jamais effacé). Retourne (fichiers, octets), ou
/// `None` si `callback(octets_copiés, nom)` a renvoyé False. Une exception du callback est relancée.
#[pyfunction]
#[pyo3(signature = (src, dst, callback=None, threads=0))]
fn copy_tree(
    py: Python<'_>,
    src: String,
    dst: String,
    callback: Option<Py<PyAny>>,
    threads: usize,
) -> PyResult<Option<(u64, u64)>> {
    let pool = build_pool(threads)?;
    let progress = Progress {
        callback,
        done: AtomicU64::new(0),
        cancelled: AtomicBool::new(false),
        last: Mutex::new(Instant::now() - PROGRESS_INTERVAL),
        error: Mutex::new(None),
    };

    let outcome: Result<(u64, u64), std::io::Error> = py.detach(|| {
        let plan = plan_copy(Path::new(&src), Path::new(&dst))?;
        for dir in &plan.dirs {
            fs::create_dir_all(dir)?;
        }
        let total_files = plan.files.len() as u64;
        let first_error: Mutex<Option<std::io::Error>> = Mutex::new(None);
        pool.install(|| {
            plan.files.par_iter().for_each(|job| {
                if progress.should_stop() {
                    return;
                }
                if let Err(err) = copy_one(job, &progress) {
                    progress.cancelled.store(true, Ordering::Relaxed);
                    let mut slot = first_error.lock().unwrap();
                    if slot.is_none() {
                        *slot = Some(err);
                    }
                }
            });
        });
        if let Some(err) = first_error.into_inner().unwrap() {
            return Err(err);
        }
        if !progress.should_stop() {
            // Une copie qui perd des liens doit échouer : l'appelant peut supprimer la source ensuite.
            for (from, to) in &plan.links {
                make_link(from, to)?;
            }
            progress.advance(0, "", true);
        }
        Ok((
            total_files + plan.links.len() as u64,
            progress.done.load(Ordering::Relaxed),
        ))
    });

    if let Some(err) = progress.error.lock().unwrap().take() {
        return Err(err);
    }
    match outcome {
        Err(err) => Err(PyOSError::new_err(err.to_string())),
        Ok(_) if progress.should_stop() => Ok(None),
        Ok(result) => Ok(Some(result)),
    }
}

// ─────────────────────────── crc32_files ───────────────────────────

/// CRC32 de chaque fichier (même valeur que `zlib.crc32`), None si illisible.
#[pyfunction]
#[pyo3(signature = (paths, threads=0))]
fn crc32_files(py: Python<'_>, paths: Vec<String>, threads: usize) -> PyResult<Vec<Option<u32>>> {
    let pool = build_pool(threads)?;
    Ok(py.detach(|| {
        pool.install(|| {
            paths
                .par_iter()
                .map(|p| vk_hash::crc32_file(Path::new(p)))
                .collect()
        })
    }))
}

/// SHA-256 hexadécimal de chaque fichier (même valeur que `hashlib.sha256`), None si illisible.
/// Travaille par lots ; `cancel()` (vrai = arrêter, lève InterruptedError) et `progress(faits, total)`
/// sont appelés entre deux lots.
#[pyfunction]
#[pyo3(signature = (paths, cancel=None, progress=None, threads=0))]
fn sha256_files(
    py: Python<'_>,
    paths: Vec<String>,
    cancel: Option<Py<PyAny>>,
    progress: Option<Py<PyAny>>,
    threads: usize,
) -> PyResult<Vec<Option<String>>> {
    const LOT: usize = 32;
    let pool = build_pool(threads)?;
    let total = paths.len();
    let mut out = Vec::with_capacity(total);
    for lot in paths.chunks(LOT) {
        if let Some(cancel) = &cancel {
            if cancel.call0(py)?.is_truthy(py)? {
                return Err(PyInterruptedError::new_err("annulé"));
            }
        }
        out.extend(py.detach(|| pool.install(|| vk_hash::sha256_batch(lot))));
        if let Some(progress) = &progress {
            progress.call1(py, (out.len(), total))?;
        }
    }
    Ok(out)
}

/// Au plus `limit` résultats. `cancel()` est consulté entre deux lots.
#[pyfunction]
#[pyo3(signature = (root, query, skip, limit, content, max_file, cancel=None))]
#[allow(clippy::too_many_arguments)]
fn search_tree(
    py: Python<'_>,
    root: PathBuf,
    query: &str,
    skip: Vec<String>,
    limit: usize,
    content: bool,
    max_file: u64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Vec<vk_search::Hit>> {
    let needle = query.to_lowercase();
    let skip: HashSet<String> = skip.into_iter().collect();
    let pool = build_pool(0)?;
    let files = py.detach(|| vk_search::list_files(&root, &skip));
    let mut hits = Vec::new();
    for batch in files.chunks(vk_search::BATCH) {
        if hits.len() >= limit {
            break;
        }
        if let Some(cancel) = &cancel {
            if cancel.call0(py)?.is_truthy(py)? {
                break;
            }
        }
        hits.extend(py.detach(|| {
            pool.install(|| vk_search::search_batch(&root, batch, &needle, content, max_file))
        }));
    }
    hits.truncate(limit);
    Ok(hits)
}

/// Recherche avec index persistant : met l'index à jour (seuls les fichiers modifiés sont relus), l'enregistre s'il a
/// changé, puis ne relit que les fichiers dont le filtre de trigrammes peut correspondre. Résultat identique à
/// `search_tree`. Un index illisible ou d'un autre dossier est reconstruit.
#[pyfunction]
#[pyo3(signature = (index_path, root, query, skip, limit, content, max_file, cancel=None))]
#[allow(clippy::too_many_arguments)]
fn index_search(
    py: Python<'_>,
    index_path: PathBuf,
    root: PathBuf,
    query: &str,
    skip: Vec<String>,
    limit: usize,
    content: bool,
    max_file: u64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Vec<vk_search::Hit>> {
    let needle = query.to_lowercase();
    let skip: HashSet<String> = skip.into_iter().collect();
    let pool = build_pool(0)?;
    let mut index = vk_index::Index::load(&index_path, &root, &skip)
        .unwrap_or_else(|| vk_index::Index::empty(&root, &skip));
    let stats = py.detach(|| pool.install(|| index.refresh(&root, &skip)));
    if stats.changed() {
        let _ = py.detach(|| index.save(&index_path)); // un disque en lecture seule ne doit pas empêcher de chercher
    }
    let mut hits = Vec::new();
    let mut start = 0;
    while start < index.len() && hits.len() < limit {
        if let Some(cancel) = &cancel {
            if cancel.call0(py)?.is_truthy(py)? {
                break;
            }
        }
        let end = start + vk_index::BATCH;
        hits.extend(py.detach(|| {
            pool.install(|| index.query_range(&root, start..end, &needle, content, max_file))
        }));
        start = end;
    }
    hits.truncate(limit);
    Ok(hits)
}

/// Construit ou met à jour l'index d'un dossier sans rien chercher (pour le faire en arrière-plan).
/// Renvoie le nombre de fichiers indexés.
#[pyfunction]
fn index_refresh(
    py: Python<'_>,
    index_path: PathBuf,
    root: PathBuf,
    skip: Vec<String>,
) -> PyResult<usize> {
    let skip: HashSet<String> = skip.into_iter().collect();
    let pool = build_pool(0)?;
    let mut index = vk_index::Index::load(&index_path, &root, &skip)
        .unwrap_or_else(|| vk_index::Index::empty(&root, &skip));
    let stats = py.detach(|| pool.install(|| index.refresh(&root, &skip)));
    if stats.changed() {
        py.detach(|| index.save(&index_path))
            .map_err(|e| PyOSError::new_err(format!("index : {e}")))?;
    }
    Ok(index.len())
}

/// Surveillance de dossiers (non récursive) : `callback(liste_de_dossiers)` après `debounce_ms` de calme.
#[pyclass]
struct Watcher {
    handle: Option<vk_watch::WatchHandle>,
}

#[pymethods]
impl Watcher {
    #[new]
    #[pyo3(signature = (paths, callback, debounce_ms=400))]
    fn new(paths: Vec<PathBuf>, callback: Py<PyAny>, debounce_ms: u64) -> PyResult<Self> {
        let handle = vk_watch::watch(
            &paths,
            std::time::Duration::from_millis(debounce_ms),
            move |changed| {
                Python::attach(|py| {
                    let names: Vec<String> = changed
                        .iter()
                        .map(|p| p.to_string_lossy().into_owned())
                        .collect();
                    if let Err(err) = callback.call1(py, (names,)) {
                        err.print(py);
                    }
                });
            },
        )
        .map_err(|e| PyOSError::new_err(e.to_string()))?;
        Ok(Watcher {
            handle: Some(handle),
        })
    }

    fn add(&self, path: PathBuf) -> PyResult<()> {
        match &self.handle {
            Some(handle) => handle
                .add(&path)
                .map_err(|e| PyOSError::new_err(e.to_string())),
            None => Ok(()),
        }
    }

    fn remove(&self, path: PathBuf) {
        if let Some(handle) = &self.handle {
            handle.remove(&path);
        }
    }

    /// Arrête la surveillance (le GIL est relâché pendant l'attente du thread).
    fn close(&mut self, py: Python<'_>) {
        if let Some(mut handle) = self.handle.take() {
            py.detach(move || handle.close());
        }
    }
}

#[pyfunction]
fn version() -> &'static str {
    env!("CARGO_PKG_VERSION")
}

#[pymodule]
fn voktora_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(scan_tree, m)?)?;
    m.add_function(wrap_pyfunction!(copy_tree, m)?)?;
    m.add_function(wrap_pyfunction!(crc32_files, m)?)?;
    m.add_function(wrap_pyfunction!(version, m)?)?;
    m.add_function(wrap_pyfunction!(search_tree, m)?)?;
    m.add_function(wrap_pyfunction!(disk_usage, m)?)?;
    m.add_function(wrap_pyfunction!(sha256_files, m)?)?;
    m.add_function(wrap_pyfunction!(index_search, m)?)?;
    m.add_function(wrap_pyfunction!(index_refresh, m)?)?;
    m.add_class::<Watcher>()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("vk-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("sub")).unwrap();
        dir
    }

    #[test]
    fn cancelled_copy_leaves_no_partial_file() {
        let dir = temp("cancel");
        fs::write(dir.join("a"), b"data").unwrap();
        let job = Job {
            src: dir.join("a"),
            dst: dir.join("copy"),
            size: 4,
        };
        let progress = Progress {
            callback: None,
            done: AtomicU64::new(0),
            cancelled: AtomicBool::new(true),
            last: Mutex::new(Instant::now()),
            error: Mutex::new(None),
        };
        copy_one(&job, &progress).unwrap();
        assert!(!job.dst.exists());
        fs::remove_dir_all(dir).unwrap();
    }
}
