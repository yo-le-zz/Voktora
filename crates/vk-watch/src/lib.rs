//! Surveillance de dossiers, **non récursive** : chaque dossier est surveillé pour ses propres entrées seulement.
//! Voktora surveille la racine de chaque projet et son dossier `.git` (HEAD, index, refs) : deux surveillances par
//! projet, donc aucun risque d'épuiser les `inotify watches` du système avec de gros dépôts.
//!
//! Les événements sont regroupés : le rappel reçoit, une seule fois après `debounce` de calme, la liste des dossiers
//! surveillés où quelque chose a changé. Les simples lectures (événements « accès ») sont ignorées, sinon lire
//! `.git/index` pour afficher l'état Git déclencherait une boucle infinie.

use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use notify::{
    recommended_watcher, Event, EventKind, RecommendedWatcher, RecursiveMode, Watcher as _,
};

pub struct WatchHandle {
    watcher: Arc<Mutex<Option<RecommendedWatcher>>>,
    thread: Option<JoinHandle<()>>,
}

fn is_change(kind: &EventKind) -> bool {
    !matches!(kind, EventKind::Access(_))
}

/// Les fichiers `*.lock` (par exemple `.git/index.lock`, créé puis supprimé à chaque `git status`) sont ignorés :
/// sinon rafraîchir l'état Git relancerait indéfiniment la surveillance.
fn is_noise(path: &Path) -> bool {
    path.extension().is_some_and(|e| e == "lock")
}

/// Démarre la surveillance. `on_change` est appelé depuis un thread dédié.
pub fn watch<F>(paths: &[PathBuf], debounce: Duration, on_change: F) -> notify::Result<WatchHandle>
where
    F: Fn(Vec<PathBuf>) + Send + 'static,
{
    let (tx, rx) = mpsc::channel::<PathBuf>();
    let roots: Arc<Mutex<Vec<PathBuf>>> = Arc::new(Mutex::new(paths.to_vec()));
    let roots_for_events = roots.clone();
    let mut watcher = recommended_watcher(move |result: notify::Result<Event>| {
        let Ok(event) = result else { return };
        if !is_change(&event.kind) {
            return;
        }
        let known = roots_for_events
            .lock()
            .map(|r| r.clone())
            .unwrap_or_default();
        for path in event.paths {
            if is_noise(&path) {
                continue;
            }
            // dossier surveillé qui contient l'élément modifié (ou l'élément lui-même)
            if let Some(root) = known
                .iter()
                .find(|r| path == **r || path.parent() == Some(r.as_path()))
            {
                let _ = tx.send(root.clone());
            }
        }
    })?;
    for path in paths {
        watcher.watch(path, RecursiveMode::NonRecursive)?;
    }
    let thread = thread::Builder::new()
        .name("voktora-watch".into())
        .spawn(move || {
            // Le canal se ferme quand le watcher (et donc l'émetteur) est détruit : le thread se termine seul.
            while let Ok(first) = rx.recv() {
                let mut changed = BTreeSet::from([first]);
                loop {
                    match rx.recv_timeout(debounce) {
                        Ok(path) => {
                            changed.insert(path);
                        }
                        Err(RecvTimeoutError::Timeout) => break,
                        Err(RecvTimeoutError::Disconnected) => return,
                    }
                }
                on_change(changed.into_iter().collect());
            }
        })
        .map_err(notify::Error::io)?;
    Ok(WatchHandle {
        watcher: Arc::new(Mutex::new(Some(watcher))),
        thread: Some(thread),
    })
}

impl WatchHandle {
    pub fn add(&self, path: &Path) -> notify::Result<()> {
        match self
            .watcher
            .lock()
            .map_err(|_| notify::Error::generic("verrou"))?
            .as_mut()
        {
            Some(w) => w.watch(path, RecursiveMode::NonRecursive),
            None => Ok(()),
        }
    }

    pub fn remove(&self, path: &Path) {
        if let Ok(mut guard) = self.watcher.lock() {
            if let Some(w) = guard.as_mut() {
                let _ = w.unwatch(path);
            }
        }
    }

    /// Arrête la surveillance et attend la fin du thread.
    pub fn close(&mut self) {
        if let Ok(mut guard) = self.watcher.lock() {
            guard.take();
        }
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

impl Drop for WatchHandle {
    fn drop(&mut self) {
        self.close();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::sync::mpsc::channel;

    fn temp(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("vk-watch-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("sub")).unwrap();
        dir
    }

    #[test]
    fn reports_a_change_once_after_the_quiet_period() {
        let dir = temp("once");
        let (tx, rx) = channel();
        let mut handle = watch(
            std::slice::from_ref(&dir),
            Duration::from_millis(150),
            move |p| {
                let _ = tx.send(p);
            },
        )
        .unwrap();
        for i in 0..5 {
            fs::write(dir.join(format!("f{i}")), "x").unwrap();
        }
        let first = rx
            .recv_timeout(Duration::from_secs(5))
            .expect("un événement");
        assert_eq!(first, vec![dir.clone()]);
        assert!(
            rx.recv_timeout(Duration::from_millis(600)).is_err(),
            "événements regroupés en un seul rappel"
        );
        handle.close();
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn ignores_reads_and_subfolders() {
        let dir = temp("quiet");
        fs::write(dir.join("a"), "x").unwrap();
        let (tx, rx) = channel();
        let mut handle = watch(
            std::slice::from_ref(&dir),
            Duration::from_millis(100),
            move |p| {
                let _ = tx.send(p);
            },
        )
        .unwrap();
        for _ in 0..3 {
            let _ = fs::read(dir.join("a")); // simple lecture
        }
        fs::write(dir.join("sub/deep"), "x").unwrap(); // surveillance non récursive
        assert!(rx.recv_timeout(Duration::from_millis(800)).is_err());
        fs::write(dir.join("b"), "x").unwrap();
        assert!(rx.recv_timeout(Duration::from_secs(5)).is_ok());
        handle.close();
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn lock_files_are_ignored() {
        let dir = temp("lock");
        let (tx, rx) = channel();
        let mut handle = watch(
            std::slice::from_ref(&dir),
            Duration::from_millis(100),
            move |p| {
                let _ = tx.send(p);
            },
        )
        .unwrap();
        fs::write(dir.join("index.lock"), "x").unwrap();
        fs::remove_file(dir.join("index.lock")).unwrap();
        assert!(rx.recv_timeout(Duration::from_millis(700)).is_err());
        fs::write(dir.join("index"), "x").unwrap();
        assert!(rx.recv_timeout(Duration::from_secs(5)).is_ok());
        handle.close();
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn add_remove_and_close_are_safe() {
        let dir = temp("add");
        let other = temp("add2");
        let (tx, rx) = channel();
        let mut handle = watch(
            std::slice::from_ref(&dir),
            Duration::from_millis(100),
            move |p| {
                let _ = tx.send(p);
            },
        )
        .unwrap();
        handle.add(&other).unwrap();
        // ajouter un dossier après coup : ses changements ne sont pas attribués faute d'être dans la liste des racines
        fs::write(other.join("x"), "1").unwrap();
        let _ = rx.recv_timeout(Duration::from_millis(500));
        handle.remove(&other);
        handle.close();
        handle.close(); // idempotent
        fs::write(dir.join("after"), "x").unwrap();
        assert!(
            rx.recv_timeout(Duration::from_millis(500)).is_err(),
            "plus rien après close()"
        );
        fs::remove_dir_all(dir).unwrap();
        fs::remove_dir_all(other).unwrap();
    }

    #[test]
    fn missing_folder_is_an_error() {
        assert!(watch(
            &[PathBuf::from("/nonexistent-voktora-dir")],
            Duration::from_millis(50),
            |_| {}
        )
        .is_err());
    }
}
