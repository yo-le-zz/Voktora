//! Recherche (noms de fichiers et contenu), en parallèle. Équivalent Python : `fleet._name_search`.

use std::collections::HashSet;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

use rayon::prelude::*;

/// Taille d'un lot : l'appelant peut tester l'annulation entre deux lots.
pub const BATCH: usize = 256;
const PER_FILE: usize = 5;
const TEXT_CHARS: usize = 160;

/// (chemin relatif, numéro de ligne — 0 pour un nom de fichier —, texte)
pub type Hit = (String, usize, String);

/// Parcourt `root` sans suivre les liens et sans entrer dans les dossiers `skip`.
pub fn list_files(root: &Path, skip: &HashSet<String>) -> Vec<PathBuf> {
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

/// Chemin relatif à `root`, avec des `/` quelle que soit la plateforme.
pub fn relative_of(root: &Path, path: &Path) -> String {
    let relative = path.strip_prefix(root).unwrap_or(path).to_string_lossy();
    if cfg!(windows) {
        relative.replace('\\', "/")
    } else {
        relative.into_owned()
    }
}

/// Le nom du fichier (sans son dossier) contient-il `needle` (déjà en minuscules) ?
pub fn name_matches(path: &Path, needle: &str) -> bool {
    path.file_name()
        .is_some_and(|n| n.to_string_lossy().to_lowercase().contains(needle))
}

/// Un fichier contenant un octet nul dans ses premiers 4 Kio est considéré comme binaire.
pub fn looks_binary(data: &[u8]) -> bool {
    data.iter().take(4096).any(|&b| b == 0)
}

/// Lignes de contenu contenant `needle` (au plus `PER_FILE`) ; vide pour un fichier binaire, illisible ou trop gros.
pub fn content_hits(path: &Path, relative: &str, needle: &str, max: u64) -> Vec<Hit> {
    let Some(data) = read_small(path, max) else {
        return Vec::new();
    };
    if looks_binary(&data) {
        return Vec::new();
    }
    String::from_utf8_lossy(&data)
        .lines()
        .enumerate()
        .filter(|(_, line)| line.to_lowercase().contains(needle))
        .take(PER_FILE)
        .map(|(i, line)| {
            (
                relative.to_string(),
                i + 1,
                line.trim().chars().take(TEXT_CHARS).collect(),
            )
        })
        .collect()
}

fn search_file(root: &Path, path: &Path, needle: &str, content: bool, max: u64) -> Vec<Hit> {
    let relative = relative_of(root, path);
    let mut hits = Vec::new();
    if name_matches(path, needle) {
        hits.push((relative.clone(), 0, String::new()));
    }
    if content {
        hits.extend(content_hits(path, &relative, needle, max));
    }
    hits
}

pub fn search_batch(
    root: &Path,
    batch: &[PathBuf],
    needle: &str,
    content: bool,
    max: u64,
) -> Vec<Hit> {
    batch
        .par_iter()
        .flat_map_iter(|path| search_file(root, path, needle, content, max))
        .collect()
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
