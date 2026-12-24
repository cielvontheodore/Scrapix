use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File};
use std::io::{self, Read};
use std::path::{Path, PathBuf};
use std::process::exit;
use std::time::UNIX_EPOCH;

const MAX_ENTRIES: usize = 10000;
const MAX_GROUPS: usize = 500;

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

fn direct_children(path: &Path) -> Vec<PathBuf> {
    let rd = match fs::read_dir(path) {
        Ok(rd) => rd,
        Err(_) => fail("Tidak bisa membaca folder."),
    };
    let mut out: Vec<PathBuf> = Vec::new();
    for entry in rd.flatten() {
        let p = entry.path();
        match fs::symlink_metadata(&p) {
            Ok(meta) if meta.file_type().is_symlink() => continue,
            Ok(_) => out.push(p),
            Err(_) => continue,
        }
        if out.len() >= MAX_ENTRIES {
            break;
        }
    }
    out.sort_by_key(|p| p.file_name().map(|n| n.to_string_lossy().to_lowercase()).unwrap_or_default());
    out
}

fn walk_files(base: &Path) -> Vec<PathBuf> {
    let mut files = Vec::new();
    let mut stack = vec![base.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let rd = match fs::read_dir(&dir) {
            Ok(rd) => rd,
            Err(_) => continue,
        };
        let mut dirs = Vec::new();
        for entry in rd.flatten() {
            let p = entry.path();
            let file_type = match fs::symlink_metadata(&p) {
                Ok(meta) => meta.file_type(),
                Err(_) => continue,
            };
            if file_type.is_symlink() {
                continue;
            }
            if file_type.is_dir() {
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
    let rel = args.get("path").map(String::as_str).unwrap_or("");
    let target = resolve_rel(&root, rel);

    match cmd.as_str() {
        "list" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let entries: Vec<Value> = direct_children(&target)
                .into_iter()
                .filter_map(|p| {
                    let is_dir = p.is_dir();
                    entry_json(&p, &root, if is_dir { child_count(&p) } else { None })
                })
                .collect();
            println!("{}", json!({ "entries": entries }));
        }
        "search" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let query = args.get("query").map(|q| q.trim().to_lowercase()).unwrap_or_default();
            if query.is_empty() {
                fail("Kata kunci pencarian kosong.");
            }
            let limit = args.get("limit").and_then(|v| v.parse::<usize>().ok()).unwrap_or(300).clamp(1, 500);
            let mut entries: Vec<(String, Value)> = Vec::new();
            for file in walk_files(&target) {
                let Some(name) = file.file_name() else { continue };
                if !name.to_string_lossy().to_lowercase().contains(&query) {
                    continue;
                }
                if let Some(value) = entry_json(&file, &root, None) {
                    entries.push((rel_string(&root, &file).to_lowercase(), value));
                }
            }
            entries.sort_by(|a, b| a.0.cmp(&b.0));
            let values: Vec<Value> = entries.into_iter().take(limit).map(|(_, v)| v).collect();
            println!("{}", json!({ "entries": values }));
        }
        "duplicates" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let mut by_size: BTreeMap<u64, Vec<PathBuf>> = BTreeMap::new();
            for file in walk_files(&target) {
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
            for file in walk_files(&target) {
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
            let sha: Option<String> = if is_dir { None } else { hash_file(&target, "sha256").ok() };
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
        "stats" => {
            if !target.is_dir() {
                fail("Bukan sebuah folder.");
            }
            let mut files = 0u64;
            let mut dirs = 0u64;
            let mut bytes = 0u64;
            let mut stack = vec![target.clone()];
            while let Some(dir) = stack.pop() {
                let rd = match fs::read_dir(&dir) {
                    Ok(rd) => rd,
                    Err(_) => continue,
                };
                for entry in rd.flatten() {
                    let p = entry.path();
                    let file_type = match fs::symlink_metadata(&p) {
                        Ok(meta) => meta.file_type(),
                        Err(_) => continue,
                    };
                    if file_type.is_symlink() {
                        continue;
                    }
                    if file_type.is_dir() {
                        dirs += 1;
                        stack.push(p);
                    } else if file_type.is_file() {
                        files += 1;
                        bytes += entry.metadata().map(|m| m.len()).unwrap_or(0);
                    }
                }
            }
            println!("{}", json!({ "files": files, "dirs": dirs, "bytes": bytes }));
        }
        _ => fail("Perintah tidak dikenal."),
    }
}
