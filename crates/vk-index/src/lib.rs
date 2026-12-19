//! Index de recherche persistant.
//!
//! Pour chaque fichier : chemin relatif, taille, date de modification et — pour les fichiers texte de moins de
//! 1 Mio — un **filtre de Bloom de trigrammes**, dimensionné d'après le nombre de trigrammes distincts du fichier
//! (de 32 octets à 4 Kio : un filtre trop petit serait saturé et n'écarterait plus rien). Une recherche de contenu ne lit plus que les fichiers
//! dont le filtre contient tous les trigrammes de la requête ; chaque candidat est ensuite **relu et vérifié**, donc
//! le résultat est exactement celui d'une recherche complète (`vk-search`) : le filtre ne fait qu'éviter des lectures.
//!
//! La mise à jour est incrémentale (seuls les fichiers dont la taille ou la date a changé sont relus). Un fichier modifié
//! il y a moins de 2 s n'est pas « de confiance » (la date a une granularité limitée) : il est relu à chaque mise à jour.
//! Le fichier d'index est protégé par un CRC32 et écrit de façon atomique ; tout fichier illisible ou périmé est ignoré
//! (l'index est alors reconstruit).

use std::collections::{HashMap, HashSet};
use std::fs;
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use rayon::prelude::*;
use vk_search::{
    content_hits, list_files, looks_binary, name_matches, relative_of, Hit, BATCH as SEARCH_BATCH,
};

const MAGIC: &[u8; 8] = b"VKIDX\x02\0\0";
/// Taille minimale et maximale d'un filtre, en octets.
const BLOOM_MIN: usize = 32;
pub const BLOOM_MAX: usize = 4096;
/// Bits par trigramme distinct : avec 3 fonctions de hachage, environ 60 % des bits sont à 1.
const BITS_PER_TRIGRAM_X10: usize = 33;
const HASHES: u64 = 3;
/// Au-delà, un fichier n'a pas de filtre : il reste candidat tant que sa taille est permise par la recherche.
pub const BLOOM_MAX_FILE: u64 = 1 << 20;
const TRUST_AFTER_NS: i128 = 2_000_000_000;
/// Taille d'un lot de recherche (identique à `vk-search`) : l'appelant teste l'annulation entre deux lots.
pub const BATCH: usize = SEARCH_BATCH;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Kind {
    /// Binaire, illisible ou pas un fichier ordinaire : jamais de contenu.
    Binary = 0,
    /// Texte avec filtre de trigrammes.
    Text = 1,
    /// Texte potentiel trop gros pour un filtre : candidat si la taille est permise.
    Large = 2,
}

#[derive(Clone, Debug)]
struct Entry {
    rel: String,
    mtime_ns: i64,
    size: u64,
    kind: Kind,
    /// Date récente au moment de l'indexation : à relire à la prochaine mise à jour.
    volatile: bool,
    bloom: Option<Vec<u8>>,
}

#[derive(Default, Debug, PartialEq, Eq)]
pub struct Refresh {
    pub added: usize,
    pub updated: usize,
    pub removed: usize,
    pub unchanged: usize,
}

impl Refresh {
    pub fn changed(&self) -> bool {
        self.added + self.updated + self.removed > 0
    }
}

pub struct Index {
    root: String,
    skip_key: String,
    entries: Vec<Entry>,
}

// ───────────────────────────── filtre de Bloom ─────────────────────────────

fn trigram_hash(window: &[u8]) -> (u64, u64) {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for &b in window {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    (h, (h.rotate_left(32) ^ 0x9e37_79b9_7f4a_7c15) | 1)
}

fn bloom_insert(bloom: &mut [u8], hashes: (u64, u64)) {
    let bits = (bloom.len() * 8) as u64;
    let (h1, h2) = hashes;
    for i in 0..HASHES {
        let bit = h1.wrapping_add(i.wrapping_mul(h2)) % bits;
        bloom[(bit / 8) as usize] |= 1 << (bit % 8);
    }
}

fn bloom_has(bloom: &[u8], window: &[u8]) -> bool {
    let bits = (bloom.len() * 8) as u64;
    let (h1, h2) = trigram_hash(window);
    (0..HASHES).all(|i| {
        let bit = h1.wrapping_add(i.wrapping_mul(h2)) % bits;
        bloom[(bit / 8) as usize] & (1 << (bit % 8)) != 0
    })
}

fn bloom_for(data: &[u8]) -> Vec<u8> {
    // Même transformation que la recherche : texte décodé puis mis en minuscules.
    let lower = String::from_utf8_lossy(data).to_lowercase();
    let mut hashes: Vec<(u64, u64)> = lower.as_bytes().windows(3).map(trigram_hash).collect();
    hashes.sort_unstable();
    hashes.dedup();
    let bytes = (hashes.len() * BITS_PER_TRIGRAM_X10 / 10 / 8).clamp(BLOOM_MIN, BLOOM_MAX);
    let mut bloom = vec![0u8; bytes];
    for h in hashes {
        bloom_insert(&mut bloom, h);
    }
    bloom
}

// ───────────────────────────── construction ─────────────────────────────

fn now_ns() -> i128 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as i128)
        .unwrap_or(0)
}

fn mtime_of(meta: &fs::Metadata) -> i64 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos().min(i64::MAX as u128) as i64)
        .unwrap_or(0)
}

fn build_entry(root: &Path, path: &Path) -> Entry {
    let rel = relative_of(root, path);
    let Ok(meta) = fs::metadata(path) else {
        return Entry {
            rel,
            mtime_ns: -1,
            size: 0,
            kind: Kind::Binary,
            volatile: true,
            bloom: None,
        };
    };
    let mtime_ns = mtime_of(&meta);
    let volatile = now_ns() - i128::from(mtime_ns) < TRUST_AFTER_NS;
    let size = meta.len();
    let plain = |kind| Entry {
        rel: rel.clone(),
        mtime_ns,
        size,
        kind,
        volatile,
        bloom: None,
    };
    if !meta.is_file() {
        return plain(Kind::Binary);
    }
    if size > BLOOM_MAX_FILE {
        return plain(Kind::Large);
    }
    let mut data = Vec::with_capacity(size as usize);
    match fs::File::open(path).and_then(|f| f.take(BLOOM_MAX_FILE).read_to_end(&mut data)) {
        Err(_) => plain(Kind::Binary),
        Ok(_) if looks_binary(&data) => plain(Kind::Binary),
        Ok(_) => Entry {
            rel,
            mtime_ns,
            size,
            kind: Kind::Text,
            volatile,
            bloom: Some(bloom_for(&data)),
        },
    }
}

fn skip_key(skip: &HashSet<String>) -> String {
    let mut names: Vec<&str> = skip.iter().map(String::as_str).collect();
    names.sort_unstable();
    names.join("\n")
}

impl Index {
    /// Index vide pour `root` et ce jeu de dossiers ignorés.
    pub fn empty(root: &Path, skip: &HashSet<String>) -> Self {
        Index {
            root: root.to_string_lossy().into_owned(),
            skip_key: skip_key(skip),
            entries: Vec::new(),
        }
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }

    /// Met l'index à jour : relit seulement les fichiers nouveaux ou modifiés, oublie les disparus.
    pub fn refresh(&mut self, root: &Path, skip: &HashSet<String>) -> Refresh {
        let key = skip_key(skip);
        let root_text = root.to_string_lossy().into_owned();
        if self.root != root_text || self.skip_key != key {
            *self = Index::empty(root, skip); // autre dossier ou autres exclusions : on repart de zéro
        }
        let old: HashMap<String, Entry> = std::mem::take(&mut self.entries)
            .into_iter()
            .map(|e| (e.rel.clone(), e))
            .collect();
        let files = list_files(root, skip);
        let mut stats = Refresh::default();
        let fresh: Vec<Option<Entry>> = files
            .par_iter()
            .map(|path| {
                let rel = relative_of(root, path);
                if let (Some(prev), Ok(meta)) = (old.get(&rel), fs::metadata(path)) {
                    if !prev.volatile && prev.size == meta.len() && prev.mtime_ns == mtime_of(&meta)
                    {
                        return None; // inchangé : on garde l'ancienne entrée
                    }
                }
                Some(build_entry(root, path))
            })
            .collect();
        let mut entries = Vec::with_capacity(files.len());
        let mut old = old;
        for (path, built) in files.iter().zip(fresh) {
            let rel = relative_of(root, path);
            match built {
                Some(entry) => {
                    if old.remove(&rel).is_some() {
                        stats.updated += 1;
                    } else {
                        stats.added += 1;
                    }
                    entries.push(entry);
                }
                None => {
                    stats.unchanged += 1;
                    entries.push(old.remove(&rel).expect("entrée conservée"));
                }
            }
        }
        stats.removed = old.len();
        entries.sort_unstable_by(|a, b| a.rel.cmp(&b.rel));
        self.entries = entries;
        stats
    }

    /// Résultats pour les entrées `start..end` (même forme que `vk-search`). `needle` est en minuscules.
    pub fn query_range(
        &self,
        root: &Path,
        range: std::ops::Range<usize>,
        needle: &str,
        content: bool,
        max_file: u64,
    ) -> Vec<Hit> {
        let end = range.end.min(self.entries.len());
        let start = range.start.min(end);
        let trigrams = needle.as_bytes();
        self.entries[start..end]
            .par_iter()
            .flat_map_iter(|entry| {
                let path = root.join(&entry.rel);
                let mut hits = Vec::new();
                if name_matches(&path, needle) {
                    hits.push((entry.rel.clone(), 0, String::new()));
                }
                if content && entry.size <= max_file && Self::may_contain(entry, trigrams) {
                    hits.extend(content_hits(&path, &entry.rel, needle, max_file));
                }
                hits
            })
            .collect()
    }

    fn may_contain(entry: &Entry, needle: &[u8]) -> bool {
        match (&entry.kind, &entry.bloom) {
            (Kind::Binary, _) => false,
            (Kind::Text, Some(bloom)) if needle.len() >= 3 => {
                needle.windows(3).all(|w| bloom_has(bloom, w))
            }
            _ => true, // requête courte ou fichier sans filtre : à vérifier
        }
    }

    // ───────────────────────────── persistance ─────────────────────────────

    pub fn save(&self, path: &Path) -> io::Result<()> {
        let mut body: Vec<u8> = Vec::with_capacity(self.entries.len() * 300);
        put_str(&mut body, &self.root);
        put_str(&mut body, &self.skip_key);
        body.extend_from_slice(&(self.entries.len() as u64).to_le_bytes());
        for e in &self.entries {
            put_str(&mut body, &e.rel);
            body.extend_from_slice(&e.mtime_ns.to_le_bytes());
            body.extend_from_slice(&e.size.to_le_bytes());
            body.push(e.kind as u8 | if e.volatile { 0x80 } else { 0 });
            if let Some(bloom) = &e.bloom {
                body.extend_from_slice(&(bloom.len() as u16).to_le_bytes());
                body.extend_from_slice(bloom);
            }
        }
        let tmp = path.with_extension("tmp");
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut file = fs::File::create(&tmp)?;
        file.write_all(MAGIC)?;
        file.write_all(&crc32fast::hash(&body).to_le_bytes())?;
        file.write_all(&body)?;
        file.sync_all().ok();
        drop(file);
        fs::rename(&tmp, path)
    }

    /// Charge un index ; `None` si le fichier est absent, corrompu, d'une autre version ou d'un autre dossier.
    pub fn load(path: &Path, root: &Path, skip: &HashSet<String>) -> Option<Self> {
        let data = fs::read(path).ok()?;
        if data.len() < 12 || &data[..8] != MAGIC {
            return None;
        }
        let crc = u32::from_le_bytes(data[8..12].try_into().ok()?);
        let body = &data[12..];
        if crc32fast::hash(body) != crc {
            return None;
        }
        let mut cur = Cursor { data: body, pos: 0 };
        let stored_root = cur.string()?;
        let stored_skip = cur.string()?;
        if stored_root != root.to_string_lossy() || stored_skip != skip_key(skip) {
            return None;
        }
        let count = cur.u64()? as usize;
        let mut entries = Vec::with_capacity(count.min(1 << 22));
        for _ in 0..count {
            let rel = cur.string()?;
            let mtime_ns = i64::from_le_bytes(cur.take(8)?.try_into().ok()?);
            let size = cur.u64()?;
            let flags = cur.take(1)?[0];
            let kind = match flags & 0x7f {
                0 => Kind::Binary,
                1 => Kind::Text,
                2 => Kind::Large,
                _ => return None,
            };
            let bloom = if kind == Kind::Text {
                let len = u16::from_le_bytes(cur.take(2)?.try_into().ok()?) as usize;
                if !(BLOOM_MIN..=BLOOM_MAX).contains(&len) {
                    return None;
                }
                Some(cur.take(len)?.to_vec())
            } else {
                None
            };
            entries.push(Entry {
                rel,
                mtime_ns,
                size,
                kind,
                volatile: flags & 0x80 != 0,
                bloom,
            });
        }
        (cur.pos == body.len()).then_some(Index {
            root: stored_root,
            skip_key: stored_skip,
            entries,
        })
    }
}

fn put_str(out: &mut Vec<u8>, text: &str) {
    out.extend_from_slice(&(text.len() as u32).to_le_bytes());
    out.extend_from_slice(text.as_bytes());
}

struct Cursor<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Cursor<'a> {
    fn take(&mut self, n: usize) -> Option<&'a [u8]> {
        let end = self.pos.checked_add(n)?;
        let slice = self.data.get(self.pos..end)?;
        self.pos = end;
        Some(slice)
    }
    fn u64(&mut self) -> Option<u64> {
        Some(u64::from_le_bytes(self.take(8)?.try_into().ok()?))
    }
    fn string(&mut self) -> Option<String> {
        let len = u32::from_le_bytes(self.take(4)?.try_into().ok()?) as usize;
        String::from_utf8(self.take(len)?.to_vec()).ok()
    }
}

/// Chemin du fichier d'index pour un dossier (nom stable dérivé du chemin).
pub fn index_file_name(root: &Path) -> String {
    format!(
        "{:08x}.vkidx",
        crc32fast::hash(root.to_string_lossy().as_bytes())
    )
}

pub fn root_join(cache_dir: &Path, root: &Path) -> PathBuf {
    cache_dir.join(index_file_name(root))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::thread::sleep;
    use std::time::Duration;

    fn tree(name: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!("vk-index-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("src")).unwrap();
        fs::create_dir_all(root.join("node_modules/x")).unwrap();
        fs::write(root.join("README.md"), "Bonjour le MONDE\nautre ligne\n").unwrap();
        fs::write(
            root.join("src/main.rs"),
            "fn main() {\n    println!(\"Needle ici\");\n}\n",
        )
        .unwrap();
        fs::write(root.join("src/Needle.txt"), "rien\n").unwrap();
        fs::write(root.join("src/été.txt"), "Éléphant et café\n").unwrap();
        fs::write(root.join("bin.dat"), b"needle\0binaire").unwrap();
        fs::write(root.join("node_modules/x/n.js"), "needle").unwrap();
        fs::write(
            root.join("big.txt"),
            format!("{}needle fin\n", "x".repeat(2 * 1024 * 1024)),
        )
        .unwrap();
        root
    }

    fn skip() -> HashSet<String> {
        HashSet::from(["node_modules".to_string()])
    }

    fn full_scan(root: &Path, needle: &str, content: bool, max: u64) -> Vec<Hit> {
        let files = list_files(root, &skip());
        let mut hits = vk_search::search_batch(root, &files, needle, content, max);
        hits.sort();
        hits
    }

    fn indexed(root: &Path, index: &Index, needle: &str, content: bool, max: u64) -> Vec<Hit> {
        let mut hits = index.query_range(root, 0..index.len(), needle, content, max);
        hits.sort();
        hits
    }

    #[test]
    fn identical_to_a_full_scan() {
        let root = tree("parity");
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        let max = 4 * 1024 * 1024;
        for needle in [
            "needle",
            "monde",
            "éléphant",
            "café",
            "ne",
            "x",
            "zzz",
            "println!(\"needle",
            "fin",
            "ligne",
        ] {
            for content in [false, true] {
                assert_eq!(
                    indexed(&root, &index, needle, content, max),
                    full_scan(&root, needle, content, max),
                    "requête {needle:?} contenu={content}"
                );
            }
        }
        // limite de taille de recherche plus basse que les gros fichiers
        assert_eq!(
            indexed(&root, &index, "needle", true, 1000),
            full_scan(&root, "needle", true, 1000)
        );
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn bloom_filter_skips_files_that_cannot_match() {
        let root = tree("bloom");
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        let readme = index.entries.iter().find(|e| e.rel == "README.md").unwrap();
        assert!(Index::may_contain(readme, b"monde"));
        assert!(!Index::may_contain(readme, b"inexistant-quelque-part"));
        let binary = index.entries.iter().find(|e| e.rel == "bin.dat").unwrap();
        assert!(!Index::may_contain(binary, b"needle"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn filters_scale_with_the_file_and_are_not_saturated() {
        let root = tree("scale");
        let mut noisy = String::new();
        let mut seed = 12345u64;
        for _ in 0..4000 {
            seed = seed
                .wrapping_mul(6364136223846793005)
                .wrapping_add(1442695040888963407);
            noisy.push_str(&format!("mot{} ", seed >> 40));
            if seed.is_multiple_of(9) {
                noisy.push('\n');
            }
        }
        fs::write(root.join("noisy.txt"), &noisy).unwrap();
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        let small = index.entries.iter().find(|e| e.rel == "README.md").unwrap();
        let big = index.entries.iter().find(|e| e.rel == "noisy.txt").unwrap();
        let (small_f, big_f) = (small.bloom.as_ref().unwrap(), big.bloom.as_ref().unwrap());
        assert!(small_f.len() < big_f.len() && big_f.len() <= BLOOM_MAX);
        let bits_set: u32 = big_f.iter().map(|b| b.count_ones()).sum();
        let fill = f64::from(bits_set) / (big_f.len() * 8) as f64;
        assert!(fill < 0.8, "filtre saturé : {fill}");
        assert!(!Index::may_contain(big, b"zzqxjkvw-absent"));
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn incremental_refresh_sees_edits_additions_and_deletions() {
        let root = tree("incr");
        let mut index = Index::empty(&root, &skip());
        let first = index.refresh(&root, &skip());
        assert_eq!(first.added, 6);
        assert!(
            index.refresh(&root, &skip()).changed() || index.entries.iter().any(|e| e.volatile)
        );
        sleep(Duration::from_millis(2100)); // les dates deviennent « de confiance »
        index.refresh(&root, &skip());
        assert_eq!(
            index.refresh(&root, &skip()),
            Refresh {
                unchanged: 6,
                ..Refresh::default()
            }
        );

        fs::write(root.join("README.md"), "tout autre texte avec zébulon\n").unwrap();
        fs::write(root.join("nouveau.txt"), "zébulon aussi\n").unwrap();
        fs::remove_file(root.join("src/Needle.txt")).unwrap();
        let stats = index.refresh(&root, &skip());
        assert_eq!((stats.added, stats.updated, stats.removed), (1, 1, 1));
        let hits = indexed(&root, &index, "zébulon", true, 1 << 22);
        assert_eq!(hits, full_scan(&root, "zébulon", true, 1 << 22));
        assert_eq!(hits.len(), 2);
        assert!(indexed(&root, &index, "needle.txt", false, 10).is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn rewrite_within_the_same_second_and_size_is_not_missed() {
        let root = tree("volatile");
        fs::write(root.join("v.txt"), "aaaa\n").unwrap();
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        fs::write(root.join("v.txt"), "bbbb\n").unwrap(); // même taille, même seconde
        index.refresh(&root, &skip());
        assert_eq!(indexed(&root, &index, "bbbb", true, 1000).len(), 1);
        assert!(indexed(&root, &index, "aaaa", true, 1000).is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn save_and_load_round_trip_and_reject_damage() {
        let root = tree("persist");
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        let file = root.join("test.vkidx");
        index.save(&file).unwrap();
        let loaded = Index::load(&file, &root, &skip()).expect("rechargé");
        assert_eq!(loaded.len(), index.len());
        assert_eq!(
            indexed(&root, &loaded, "monde", true, 1 << 22),
            indexed(&root, &index, "monde", true, 1 << 22)
        );

        assert!(
            Index::load(&file, &root, &HashSet::new()).is_none(),
            "autres exclusions"
        );
        assert!(
            Index::load(&file, &root.join("src"), &skip()).is_none(),
            "autre dossier"
        );

        let mut bytes = fs::read(&file).unwrap();
        let middle = bytes.len() / 2;
        bytes[middle] ^= 0xff;
        fs::write(&file, &bytes).unwrap();
        assert!(
            Index::load(&file, &root, &skip()).is_none(),
            "somme de contrôle"
        );
        fs::write(&file, b"VKIDX").unwrap();
        assert!(Index::load(&file, &root, &skip()).is_none(), "tronqué");
        assert!(Index::load(&root.join("absent"), &root, &skip()).is_none());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn truncated_files_never_panic() {
        let root = tree("fuzz");
        let mut index = Index::empty(&root, &skip());
        index.refresh(&root, &skip());
        let file = root.join("t.vkidx");
        index.save(&file).unwrap();
        let bytes = fs::read(&file).unwrap();
        for cut in (0..bytes.len()).step_by(37) {
            fs::write(&file, &bytes[..cut]).unwrap();
            assert!(Index::load(&file, &root, &skip()).is_none());
        }
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn index_file_name_is_stable_and_distinct() {
        assert_eq!(
            index_file_name(Path::new("/a")),
            index_file_name(Path::new("/a"))
        );
        assert_ne!(
            index_file_name(Path::new("/a")),
            index_file_name(Path::new("/b"))
        );
    }
}
