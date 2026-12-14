//! Recherche (noms de fichiers et contenu) parallèle, GIL relâché. Équivalent Python : `fleet._name_search`.

use std::collections::HashSet;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use pyo3::prelude::*;
use rayon::prelude::*;

const BATCH: usize = 256;
const PER_FILE: usize = 5;
const TEXT_CHARS: usize = 160;

/// (chemin relatif, numéro de ligne — 0 pour un nom de fichier —, texte)
type Hit = (String, usize, String);

/// Parcourt `root` sans suivre les liens et sans entrer dans les dossiers `skip`.
fn list_files(root: &Path, skip: &HashSet<String>) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(read) = fs::read_dir(&dir) else {
            continue;
        };
        for entry in read.flatten() {
            let Ok(kind) = entry.file_type() else {
                continue;
            };
            if kind.is_dir() {
                if !skip.contains(entry.file_name().to_string_lossy().as_ref()) {
                    stack.push(entry.path());
                }
            } else {
                files.push(entry.path());
            }
        }
    }
    files.sort_unstable();
    files
}

/// Lit au plus `max` octets d'un fichier ordinaire : ni tube nommé, ni périphérique (lecture infinie).
fn read_small(path: &Path, max: u64) -> Option<Vec<u8>> {
    let meta = fs::metadata(path).ok()?;
    if !meta.is_file() || meta.len() > max {
        return None;
    }
    let mut data = Vec::new();
    fs::File::open(path)
        .ok()?
        .take(max)
        .read_to_end(&mut data)
        .ok()?;
    Some(data)
}

fn search_file(root: &Path, path: &Path, needle: &str, content: bool, max: u64) -> Vec<Hit> {
    let relative = path.strip_prefix(root).unwrap_or(path).to_string_lossy();
    let relative = if cfg!(windows) {
        relative.replace('\\', "/")
    } else {
        relative.into_owned()
    };
    let mut hits = Vec::new();
    let named = path
        .file_name()
        .is_some_and(|n| n.to_string_lossy().to_lowercase().contains(needle));
    if named {
        hits.push((relative.clone(), 0, String::new()));
    }
    if !content {
        return hits;
    }
    let Some(data) = read_small(path, max) else {
        return hits;
    };
    if data.iter().take(4096).any(|&b| b == 0) {
        return hits;
    }
    let found = String::from_utf8_lossy(&data)
        .lines()
        .enumerate()
        .filter(|(_, line)| line.to_lowercase().contains(needle))
        .take(PER_FILE)
        .map(|(i, line)| {
            (
                relative.clone(),
                i + 1,
                line.trim().chars().take(TEXT_CHARS).collect(),
            )
        })
        .collect::<Vec<Hit>>();
    hits.extend(found);
    hits
}

fn search_batch(root: &Path, batch: &[PathBuf], needle: &str, content: bool, max: u64) -> Vec<Hit> {
    batch
        .par_iter()
        .flat_map_iter(|path| search_file(root, path, needle, content, max))
        .collect()
}

/// Au plus `limit` résultats. `cancel()` est consulté entre deux lots.
#[pyfunction]
#[pyo3(signature = (root, query, skip, limit, content, max_file, cancel=None))]
#[allow(clippy::too_many_arguments)]
pub fn search_tree(
    py: Python<'_>,
    root: PathBuf,
    query: &str,
    skip: Vec<String>,
    limit: usize,
    content: bool,
    max_file: u64,
    cancel: Option<Py<PyAny>>,
) -> PyResult<Vec<Hit>> {
    let needle = query.to_lowercase();
    let skip: HashSet<String> = skip.into_iter().collect();
    let files = py.detach(|| list_files(&root, &skip));
    let mut hits = Vec::new();
    for batch in files.chunks(BATCH) {
        if hits.len() >= limit {
            break;
        }
        if let Some(cancel) = &cancel {
            if cancel.call0(py)?.is_truthy(py)? {
                break;
            }
        }
        hits.extend(py.detach(|| search_batch(&root, batch, &needle, content, max_file)));
    }
    hits.truncate(limit);
    Ok(hits)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_names_and_lines_and_skips_folders() {
        let root = std::env::temp_dir().join(format!("vk-search-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("node_modules")).unwrap();
        fs::write(root.join("Needle.txt"), "rien\n  un NEEDLE ici  \n").unwrap();
        fs::write(root.join("node_modules/needle.js"), "needle").unwrap();
        fs::write(root.join("bin"), b"needle\0").unwrap();
        let skip = HashSet::from(["node_modules".to_string()]);
        let files = list_files(&root, &skip);
        let hits = search_batch(&root, &files, "needle", true, 1000);
        assert_eq!(
            hits,
            vec![
                ("Needle.txt".to_string(), 0, String::new()),
                ("Needle.txt".to_string(), 2, "un NEEDLE ici".to_string()),
            ]
        );
        fs::remove_dir_all(root).unwrap();
    }
}
