//! Parcours de dossiers, liens symboliques jamais suivis.

use std::fs;
use std::path::{Path, PathBuf};

use rayon::prelude::*;

/// (fichiers, octets) d'un dossier. Même règle que `archive._tree_size` en Python :
/// lien vers un dossier ignoré ; lien vers un fichier compté (taille 0) ; erreur → +1 fichier.
pub fn scan_dir(dir: &Path) -> (u64, u64) {
    let Ok(read) = fs::read_dir(dir) else {
        return (0, 0);
    };
    let mut count = 0u64;
    let mut bytes = 0u64;
    let mut subdirs: Vec<PathBuf> = Vec::new();
    for entry in read.flatten() {
        let Ok(kind) = entry.file_type() else {
            count += 1;
            continue;
        };
        if kind.is_symlink() {
            if !fs::metadata(entry.path())
                .map(|m| m.is_dir())
                .unwrap_or(false)
            {
                count += 1;
            }
        } else if kind.is_dir() {
            subdirs.push(entry.path());
        } else {
            count += 1;
            if let Ok(m) = entry.metadata() {
                bytes += m.len();
            }
        }
    }
    let (c, b) = subdirs
        .par_iter()
        .map(|d| scan_dir(d))
        .reduce(|| (0, 0), |a, b| (a.0 + b.0, a.1 + b.1));
    (count + c, bytes + b)
}

#[cfg(unix)]
fn on_disk(meta: &fs::Metadata) -> u64 {
    use std::os::unix::fs::MetadataExt;
    meta.blocks() * 512
}

#[cfg(not(unix))]
fn on_disk(meta: &fs::Metadata) -> u64 {
    meta.len()
}

/// (octets réellement occupés sur le disque, nombre de fichiers). Équivalent de `diskusage.dir_size` :
/// aucun lien symbolique n'est suivi ni compté ; une entrée illisible est ignorée.
pub fn disk_usage(dir: &Path) -> (u64, u64) {
    let Ok(read) = fs::read_dir(dir) else {
        return (0, 0);
    };
    let mut bytes = 0u64;
    let mut files = 0u64;
    let mut subdirs: Vec<PathBuf> = Vec::new();
    for entry in read.flatten() {
        let Ok(kind) = entry.file_type() else {
            continue;
        };
        if kind.is_symlink() {
            continue;
        }
        if kind.is_dir() {
            subdirs.push(entry.path());
        } else if let Ok(meta) = entry.metadata() {
            bytes += on_disk(&meta);
            files += 1;
        }
    }
    let (b, f) = subdirs
        .par_iter()
        .map(|d| disk_usage(d))
        .reduce(|| (0, 0), |a, b| (a.0 + b.0, a.1 + b.1));
    (bytes + b, files + f)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("vk-fs-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("sub/deep")).unwrap();
        dir
    }

    #[test]
    fn scan_counts_files_and_bytes() {
        let dir = temp("scan");
        fs::write(dir.join("a"), b"123").unwrap();
        fs::write(dir.join("sub/b"), b"4567").unwrap();
        fs::write(dir.join("sub/deep/c"), b"").unwrap();
        assert_eq!(scan_dir(&dir), (3, 7));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn missing_folder_is_empty() {
        assert_eq!(scan_dir(Path::new("/nonexistent-voktora")), (0, 0));
        assert_eq!(disk_usage(Path::new("/nonexistent-voktora")), (0, 0));
    }

    #[cfg(unix)]
    #[test]
    fn disk_usage_ignores_symlinks_and_counts_blocks() {
        let dir = temp("disk");
        fs::write(dir.join("a"), vec![1u8; 10_000]).unwrap();
        fs::write(dir.join("sub/b"), b"x").unwrap();
        std::os::unix::fs::symlink(dir.join("a"), dir.join("link-file")).unwrap();
        std::os::unix::fs::symlink(dir.join("sub"), dir.join("link-dir")).unwrap();
        let (bytes, files) = disk_usage(&dir);
        assert_eq!(files, 2);
        assert!(bytes >= 10_001 && bytes % 512 == 0, "{bytes}");
        // le parcours « apparent » compte en revanche le lien vers un fichier
        assert_eq!(scan_dir(&dir).0, 3);
        fs::remove_dir_all(dir).unwrap();
    }
}
