//! Empreintes de fichiers. Les valeurs sont identiques à `hashlib.sha256(...).hexdigest()` et `zlib.crc32`.

use std::fs::File;
use std::io::Read;
use std::path::Path;

use rayon::prelude::*;
use sha2::{Digest, Sha256};

const CHUNK: usize = 1024 * 1024;

fn hex(bytes: &[u8]) -> String {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        out.push(DIGITS[(b >> 4) as usize] as char);
        out.push(DIGITS[(b & 15) as usize] as char);
    }
    out
}

/// SHA-256 hexadécimal d'un fichier, `None` s'il est illisible.
pub fn sha256_file(path: &Path) -> Option<String> {
    let mut file = File::open(path).ok()?;
    let mut hasher = Sha256::new();
    let mut buffer = vec![0u8; CHUNK];
    loop {
        let read = file.read(&mut buffer).ok()?;
        if read == 0 {
            return Some(hex(&hasher.finalize()));
        }
        hasher.update(&buffer[..read]);
    }
}

/// SHA-256 de chaque fichier d'un lot, en parallèle ; l'ordre du résultat suit celui de `paths`.
pub fn sha256_batch<P: AsRef<Path> + Sync>(paths: &[P]) -> Vec<Option<String>> {
    paths.par_iter().map(|p| sha256_file(p.as_ref())).collect()
}

/// CRC32 d'un fichier (même valeur que `zlib.crc32`), `None` s'il est illisible.
pub fn crc32_file(path: &Path) -> Option<u32> {
    let mut file = File::open(path).ok()?;
    let mut hasher = crc32fast::Hasher::new();
    let mut buffer = vec![0u8; CHUNK];
    loop {
        let read = file.read(&mut buffer).ok()?;
        if read == 0 {
            return Some(hasher.finalize());
        }
        hasher.update(&buffer[..read]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    fn temp_file(name: &str, content: &[u8]) -> std::path::PathBuf {
        let path = std::env::temp_dir().join(format!("vk-hash-{name}-{}", std::process::id()));
        File::create(&path).unwrap().write_all(content).unwrap();
        path
    }

    #[test]
    fn known_vectors() {
        let empty = temp_file("empty", b"");
        let abc = temp_file("abc", b"abc");
        assert_eq!(
            sha256_file(&empty).unwrap(),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_file(&abc).unwrap(),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert_eq!(crc32_file(&abc).unwrap(), 0x352441c2);
    }

    #[test]
    fn file_larger_than_one_chunk() {
        let data = vec![7u8; CHUNK * 2 + 123];
        let path = temp_file("big", &data);
        let mut hasher = Sha256::new();
        hasher.update(&data);
        assert_eq!(sha256_file(&path).unwrap(), hex(&hasher.finalize()));
    }

    #[test]
    fn batch_keeps_order_and_reports_unreadable_files() {
        let a = temp_file("ba", b"a");
        let b = temp_file("bb", b"b");
        let missing = std::path::PathBuf::from("/nonexistent-voktora/file");
        let out = sha256_batch(&[a.clone(), missing, b.clone()]);
        assert_eq!(out[0], sha256_file(&a));
        assert!(out[1].is_none());
        assert_eq!(out[2], sha256_file(&b));
    }
}
