use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::exit;
use std::time::{Duration, Instant, UNIX_EPOCH};

const MAX_ENTRIES: usize = 10000;
const MAX_GROUPS: usize = 500;
const MAX_COUNTS: usize = 500;
const SEARCH_TIMEOUT_MS: u64 = 5000;
const STATS_TIMEOUT_MS: u64 = 8000;

fn fail(msg: impl AsRef<str>) -> ! {
    println!("{}", json!({ "error": msg.as_ref() }));
    exit(1);
}

fn args_map() -> (String, HashMap<String, String>) {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.is_empty() {
        fail("Perintah wajib diisi.");
    }
    let cmd = args[0].clone();
    let mut map = HashMap::new();
    let mut i = 1;
    while i < args.len() {
        let token = &args[i];
        if let Some(rest) = token.strip_prefix("--") {
            if let Some((k, v)) = rest.split_once('=') {
                map.insert(k.to_string(), v.to_string());
                i += 1;
            } else if i + 1 < args.len() {
                map.insert(rest.to_string(), args[i + 1].clone());
                i += 2;
            } else {
                fail(format!("Nilai argumen --{} tidak ada.", rest));
            }
        } else {
            fail(format!("Argumen tidak dikenal: {}", token));
        }
    }
    (cmd, map)
}

fn truthy(args: &HashMap<String, String>, key: &str) -> bool {
    args.get(key)
        .map(|v| matches!(v.as_str(), "1" | "true" | "yes" | "on"))
        .unwrap_or(false)
}

fn canon_root(raw: &str) -> PathBuf {
    let root = fs::canonicalize(raw).unwrap_or_else(|_| fail("Root tidak ditemukan."));
    if !root.is_dir() {
        fail("Root bukan folder.");
    }
    root
}

fn resolve_rel(root: &Path, rel: &str) -> PathBuf {
    let rel = rel.replace('\\', "/");
    if rel.starts_with('/') {
        fail("Path harus relatif.");
    }
    let mut target = root.to_path_buf();
    for part in rel.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part == ".." {
            fail("Path tidak valid.");
        }
        target.push(part);
    }
    match fs::canonicalize(&target) {
        Ok(canon) => {
            if canon != root && !canon.starts_with(root) {
                fail("Path berada di luar root.");
            }
            if let Ok(meta) = fs::symlink_metadata(&canon) {
                if meta.file_type().is_symlink() {
                    fail("Symlink tidak didukung.");
                }
            }
            canon
        }
        Err(_) => fail("File atau folder tidak ditemukan."),
    }
}

fn resolve_rel_checked(root: &Path, rel: &str) -> Option<PathBuf> {
    let rel = rel.replace('\\', "/");
    if rel.starts_with('/') {
        return None;
    }
    let mut target = root.to_path_buf();
    for part in rel.split('/') {
        if part.is_empty() || part == "." {
            continue;
        }
        if part == ".." {
            return None;
        }
        target.push(part);
    }
    let canon = fs::canonicalize(&target).ok()?;
    if canon != root && !canon.starts_with(root) {
        return None;
    }
    let meta = fs::symlink_metadata(&canon).ok()?;
    if meta.file_type().is_symlink() {
        return None;
    }
    Some(canon)
}

fn rel_string(root: &Path, path: &Path) -> String {
    path.strip_prefix(root)
        .map(|p| p.to_string_lossy().replace('\\', "/"))
        .unwrap_or_default()
}

fn mtime_ms(meta: &fs::Metadata) -> i64 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn ext_of(path: &Path) -> String {
    path.extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
}

fn child_count(path: &Path) -> Option<usize> {
    let rd = fs::read_dir(path).ok()?;
    let mut count = 0usize;
    for entry in rd.flatten() {
        if entry.file_type().map(|t| t.is_symlink()).unwrap_or(false) {
            continue;
        }
        count += 1;
    }
    Some(count)
}

fn entry_json(path: &Path, root: &Path, count: Option<usize>) -> Option<Value> {
    let meta = fs::metadata(path).ok()?;
    let is_dir = meta.is_dir();
    let name = path.file_name()?.to_string_lossy().to_string();
    Some(json!({
        "name": name,
        "path": rel_string(root, path),
        "is_dir": is_dir,
        "size": if is_dir { 0 } else { meta.len() },
        "mtime_ms": mtime_ms(&meta),
        "ext": if is_dir { String::new() } else { ext_of(path) },
        "child_count": if is_dir { count } else { None::<usize> },
    }))
}

fn entry_from_dirent(entry: &fs::DirEntry, root: &Path, count: Option<usize>) -> Option<Value> {
    let file_type = entry.file_type().ok()?;
    if file_type.is_symlink() {
        return None;
    }
    let meta = entry.metadata().ok()?;
    let is_dir = file_type.is_dir() || meta.is_dir();
    let path = entry.path();
    Some(json!({
        "name": entry.file_name().to_string_lossy().to_string(),
        "path": rel_string(root, &path),
        "is_dir": is_dir,
        "size": if is_dir { 0 } else { meta.len() },
        "mtime_ms": mtime_ms(&meta),
        "ext": if is_dir { String::new() } else { ext_of(&path) },
        "child_count": if is_dir { count } else { None::<usize> },
    }))
}

fn direct_entries(path: &Path) -> Vec<fs::DirEntry> {
    let rd = match fs::read_dir(path) {
        Ok(rd) => rd,
        Err(_) => fail("Tidak bisa membaca folder."),
    };
    let mut out: Vec<fs::DirEntry> = rd.flatten().collect();
    out.sort_by_key(|e| e.file_name().to_string_lossy().to_lowercase());
    out.truncate(MAX_ENTRIES);
    out
}

fn base_rel_string(target: &Path, root: &Path) -> String {
    rel_string(root, target)
}

fn is_restricted_dir(name: &str, rel: &str, base_rel: &str) -> bool {
    if base_rel == rel || base_rel.starts_with(&format!("{rel}/")) {
        return false;
    }
    if name == ".thumbnails" {
        return true;
    }
    rel == "Android/data" || rel == "Android/obb"
}

fn walk_files(base: &Path, root: &Path) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let mut stack = vec![base.to_path_buf()];
    let base_rel = base_rel_string(base, root);
    while let Some(dir) = stack.pop() {
        let rd = match fs::read_dir(&dir) {
            Ok(rd) => rd,
            Err(_) => continue,
        };
        let mut dirs = Vec::new();
        for entry in rd.flatten() {
            let file_type = match entry.file_type() {
                Ok(ft) => ft,
                Err(_) => continue,
            };
            if file_type.is_symlink() {
                continue;
            }
            let p = entry.path();
            if file_type.is_dir() {
                let rel = rel_string(root, &p);
                let name = entry.file_name().to_string_lossy().to_string();
                if is_restricted_dir(&name, &rel, &base_rel) {
                    continue;
                }
                dirs.push(p);
            } else if file_type.is_file() {
                files.push(p);
            }
        }
        dirs.sort_by_key(|p| p.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default());
        for d in dirs.into_iter().rev() {
            stack.push(d);
        }
    }
    files
}

struct QueryToken {
    text: String,
    chars: Vec<char>,
    char_len: usize,
}

fn fuzzy_subsequence(hay: &str, token: &QueryToken) -> Option<i32> {
    let hay_chars: Vec<char> = hay.chars().collect();
    let mut hi = 0usize;
    let mut prev: Option<usize> = None;
    let mut score = 0i32;
    let mut consecutive = 0i32;
    for &ch in &token.chars {
        let mut found = None;
        while hi < hay_chars.len() {
            if hay_chars[hi] == ch {
                found = Some(hi);
                hi += 1;
                break;
            }
            hi += 1;
        }
        let idx = found?;
        if let Some(prev_idx) = prev {
            let gap = idx.saturating_sub(prev_idx + 1);
            if gap == 0 {
                consecutive += 1;
                score += 14 + consecutive.min(6) * 6;
            } else {
                consecutive = 0;
                score += 4 - (gap.min(40) as i32);
            }
        } else {
            score += 20 - (idx.min(30) as i32);
        }
        prev = Some(idx);
    }
    Some(score.max(1))
}

fn match_token(hay: &str, token: &QueryToken) -> Option<i32> {
    if hay == token.text {
        return Some(1200);
    }
    if hay.starts_with(&token.text) {
        let diff = hay.chars().count().saturating_sub(token.char_len);
        return Some((800 - diff.min(200) as i32).max(120));
    }
    if let Some(pos) = hay.find(&token.text) {
        let prefix_chars = hay[..pos].chars().count();
        let diff = hay.chars().count().saturating_sub(token.char_len);
        return Some((520 - prefix_chars.min(200) as i32 - diff.min(80) as i32).max(60));
    }
    if token.char_len < 2 {
        return None;
    }
    fuzzy_subsequence(hay, token)
}

fn fuzzy_score(hay: &str, tokens: &[QueryToken]) -> Option<i32> {
    let mut total = 0i32;
    for token in tokens {
        total += match_token(hay, token)?;
    }
    Some(total)
}

fn hash_file(path: &Path, algo: &str) -> io::Result<String> {
    let mut file = File::open(path)?;
    let mut buf = vec![0u8; 256 * 1024];
    if algo == "blake3" {
        let mut hasher = blake3::Hasher::new();
        loop {
            let n = file.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        Ok(hasher.finalize().to_hex().to_string())
    } else {
        let mut hasher = Sha256::new();
        loop {
            let n = file.read(&mut buf)?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        Ok(format!("{:x}", hasher.finalize()))
    }
}

fn main() {
    let (cmd, args) = args_map();
    let root_raw = args.get("root").unwrap_or_else(|| fail("--root wajib diisi."));
    let root = canon_root(root_raw);

    if cmd == "counts" {
        let mut input = String::new();
        if io::stdin().read_to_string(&mut input).is_err() {
            fail("Input counts tidak valid.");
        }
        let paths: Vec<String> = serde_json::from_str(&input).unwrap_or_else(|_| fail("Input counts tidak valid."));
        let mut out = Map::new();
        for (index, rel) in paths.iter().enumerate() {
            if index >= MAX_COUNTS {
                break;
            }
            let count = resolve_rel_checked(&root, rel)
                .filter(|p| p.is_dir())
                .and_then(|p| child_count(&p));
            out.insert(rel.clone(), json!(count));
        }
        println!("{}", json!({ "counts": out }));
        return;
    }

    let rel = args.get("path").map(String::as_str).unwrap_or("");
    let target = resolve_rel(&root, rel);
    let base_rel = base_rel_string(&target, &root);

    match cmd.as_str() {
        "list" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let with_counts = truthy(&args, "counts");
            let entries: Vec<Value> = direct_entries(&target)
                .into_iter()
                .filter_map(|entry| {
                    let file_type = entry.file_type().ok()?;
                    if file_type.is_symlink() {
                        return None;
                    }
                    let is_dir = file_type.is_dir();
                    let count = if is_dir && with_counts {
                        child_count(&entry.path())
                    } else {
                        None
                    };
                    entry_from_dirent(&entry, &root, count)
                })
                .collect();
            println!("{}", json!({ "entries": entries }));
        }
        "search" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let query = args.get("query").map(|q| q.trim().to_lowercase()).unwrap_or_default();
            let tokens: Vec<QueryToken> = query
                .split_whitespace()
                .map(|t| QueryToken {
                    text: t.to_string(),
                    chars: t.chars().collect(),
                    char_len: t.chars().count(),
                })
                .collect();
            if tokens.is_empty() {
                fail("Kata kunci pencarian kosong.");
            }
            let use_path = query.contains('/') || tokens.len() > 1;
            let limit = args.get("limit").and_then(|v| v.parse::<usize>().ok()).unwrap_or(300).clamp(1, 500);
            let max_collect = limit.saturating_mul(4).clamp(400, 2000);
            let timeout_ms = args
                .get("timeout-ms")
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(SEARCH_TIMEOUT_MS)
                .clamp(100, 30000);
            let started = Instant::now();
            let mut matches: Vec<(i32, String, Value)> = Vec::new();
            let mut truncated = false;
            let mut scanned = 0usize;
            let mut stack = vec![target.clone()];
            'walk: while let Some(dir) = stack.pop() {
                if started.elapsed() >= Duration::from_millis(timeout_ms) {
                    truncated = true;
                    break;
                }
                let rd = match fs::read_dir(&dir) {
                    Ok(rd) => rd,
                    Err(_) => continue,
                };
                let mut dirs: Vec<PathBuf> = Vec::new();
                for entry in rd.flatten() {
                    scanned += 1;
                    if scanned % 128 == 0 && started.elapsed() >= Duration::from_millis(timeout_ms) {
                        truncated = true;
                        break 'walk;
                    }
                    let file_type = match entry.file_type() {
                        Ok(ft) => ft,
                        Err(_) => continue,
                    };
                    if file_type.is_symlink() {
                        continue;
                    }
                    let p = entry.path();
                    let name = entry.file_name().to_string_lossy().to_string();
                    let is_dir = file_type.is_dir();
                    let rel_path = rel_string(&root, &p);
                    let haystack = if use_path {
                        rel_path.to_lowercase()
                    } else {
                        name.to_lowercase()
                    };
                    if let Some(score) = fuzzy_score(&haystack, &tokens) {
                        if matches.len() >= max_collect {
                            truncated = true;
                            break 'walk;
                        }
                        if let Some(value) = entry_from_dirent(&entry, &root, None) {
                            matches.push((score, rel_path.to_lowercase(), value));
                        }
                    }
                    if is_dir {
                        if !is_restricted_dir(&name, &rel_path, &base_rel) {
                            dirs.push(p);
                        }
                    }
                }
                dirs.sort_by_key(|p| p.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default());
                for d in dirs.into_iter().rev() {
                    stack.push(d);
                }
            }
            matches.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
            if matches.len() > limit {
                truncated = true;
            }
            let values: Vec<Value> = matches.into_iter().take(limit).map(|(_, _, v)| v).collect();
            println!("{}", json!({ "entries": values, "truncated": truncated, "scanned": scanned }));
        }
        "duplicates" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let mut by_size: BTreeMap<u64, Vec<PathBuf>> = BTreeMap::new();
            for file in walk_files(&target, &root) {
                if let Ok(meta) = fs::metadata(&file) {
                    if meta.is_file() && meta.len() > 0 {
                        by_size.entry(meta.len()).or_default().push(file);
                    }
                }
            }
            let mut groups: Vec<Value> = Vec::new();
            for (size, files) in by_size.into_iter().rev() {
                if files.len() < 2 {
                    continue;
                }
                let mut by_hash: HashMap<String, Vec<String>> = HashMap::new();
                for file in files {
                    if let Ok(hash) = hash_file(&file, "blake3") {
                        by_hash.entry(hash).or_default().push(rel_string(&root, &file));
                    }
                }
                let mut hashes: Vec<(String, Vec<String>)> = by_hash.into_iter().collect();
                hashes.sort_by(|a, b| a.0.cmp(&b.0));
                for (hash, mut paths) in hashes {
                    if paths.len() < 2 {
                        continue;
                    }
                    paths.sort();
                    groups.push(json!({ "size": size, "hash": hash, "files": paths }));
                    if groups.len() >= MAX_GROUPS {
                        break;
                    }
                }
                if groups.len() >= MAX_GROUPS {
                    break;
                }
            }
            println!("{}", json!({ "groups": groups }));
        }
        "large" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let min_bytes = args.get("min-bytes").and_then(|v| v.parse::<u64>().ok()).unwrap_or(0);
            let limit = args.get("limit").and_then(|v| v.parse::<usize>().ok()).unwrap_or(200).clamp(1, 500);
            let mut entries: Vec<(u64, String, Value)> = Vec::new();
            for file in walk_files(&target, &root) {
                if let Ok(meta) = fs::metadata(&file) {
                    if meta.is_file() && meta.len() >= min_bytes {
                        if let Some(value) = entry_json(&file, &root, None) {
                            entries.push((meta.len(), rel_string(&root, &file).to_lowercase(), value));
                        }
                    }
                }
            }
            entries.sort_by(|a, b| b.0.cmp(&a.0).then(a.1.cmp(&b.1)));
            let values: Vec<Value> = entries.into_iter().take(limit).map(|(_, _, v)| v).collect();
            println!("{}", json!({ "entries": values }));
        }
        "info" => {
            if rel.trim_matches('/').is_empty() {
                fail("Pilih file atau folder.");
            }
            let meta = fs::metadata(&target).unwrap_or_else(|_| fail("File atau folder tidak ditemukan."));
            let is_dir = meta.is_dir();
            let name = target.file_name().map(|n| n.to_string_lossy().to_string()).unwrap_or_default();
            let sha: Option<String> = if !is_dir && truthy(&args, "hash") {
                hash_file(&target, "sha256").ok()
            } else {
                None
            };
            println!("{}", json!({
                "name": name,
                "path": rel_string(&root, &target),
                "is_dir": is_dir,
                "size": if is_dir { 0 } else { meta.len() },
                "mtime_ms": mtime_ms(&meta),
                "ext": if is_dir { String::new() } else { ext_of(&target) },
                "sha256": sha,
                "child_count": if is_dir { child_count(&target) } else { None::<usize> },
            }));
        }
        "hash" => {
            let meta = fs::metadata(&target).unwrap_or_else(|_| fail("File atau folder tidak ditemukan."));
            if !meta.is_file() {
                fail("Bukan sebuah file.");
            }
            let sha = hash_file(&target, "sha256").unwrap_or_else(|_| fail("Gagal membaca file."));
            println!("{}", json!({
                "sha256": sha,
                "size": meta.len(),
                "mtime_ms": mtime_ms(&meta),
            }));
        }
        "stats" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let timeout_ms = args
                .get("timeout-ms")
                .and_then(|v| v.parse::<u64>().ok())
                .unwrap_or(STATS_TIMEOUT_MS)
                .clamp(100, 120000);
            let started = Instant::now();
            let mut files = 0u64;
            let mut dirs = 0u64;
            let mut bytes = 0u64;
            let mut truncated = false;
            let mut scanned = 0usize;
            let mut stack = vec![target.clone()];
            'stats: while let Some(dir) = stack.pop() {
                if started.elapsed() >= Duration::from_millis(timeout_ms) {
                    truncated = true;
                    break;
                }
                let rd = match fs::read_dir(&dir) {
                    Ok(rd) => rd,
                    Err(_) => continue,
                };
                for entry in rd.flatten() {
                    scanned += 1;
                    if scanned % 128 == 0 && started.elapsed() >= Duration::from_millis(timeout_ms) {
                        truncated = true;
                        break 'stats;
                    }
                    let file_type = match entry.file_type() {
                        Ok(ft) => ft,
                        Err(_) => continue,
                    };
                    if file_type.is_symlink() {
                        continue;
                    }
                    let p = entry.path();
                    if file_type.is_dir() {
                        let rel_dir = rel_string(&root, &p);
                        let name = entry.file_name().to_string_lossy().to_string();
                        if is_restricted_dir(&name, &rel_dir, &base_rel) {
                            continue;
                        }
                        dirs += 1;
                        stack.push(p);
                    } else if file_type.is_file() {
                        files += 1;
                        bytes += entry.metadata().map(|m| m.len()).unwrap_or(0);
                    }
                }
            }
            println!("{}", json!({
                "files": files,
                "dirs": dirs,
                "bytes": bytes,
                "truncated": truncated,
            }));
        }
        _ => fail("Perintah tidak dikenal."),
    }
}
