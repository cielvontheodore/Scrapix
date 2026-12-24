from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import fm_media

MAX_ENTRIES = 10000
MAX_SEARCH_RESULTS = 500
MAX_DUPLICATE_GROUPS = 500
MAX_LARGE_RESULTS = 500
MAX_DELETE_ITEMS = 500
MAX_COUNT_PATHS = 200
MAX_TEXT_BYTES = 2_000_000
_MAX_NAME_LEN = 200
LIST_CACHE_TTL = 3.0
STATS_CACHE_TTL = 30.0
COUNTS_CACHE_TTL = 20.0
SEARCH_TIMEOUT_MS = 5000
STATS_TIMEOUT_MS = 8000


class FmError(ValueError):
    """Invalid or unsafe file manager operation."""


def _safe_name(value) -> str:
    if not isinstance(value, str):
        raise FmError("Nama file tidak valid.")
    name = value.strip()
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise FmError("Nama file tidak valid.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in name):
        raise FmError("Nama file tidak valid.")
    if len(name) > _MAX_NAME_LEN:
        raise FmError(f"Nama file maksimal {_MAX_NAME_LEN} karakter.")
    return name


def _norm_rel(value) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise FmError("Path tidak valid.")
    text = value.replace("\\", "/").strip()
    if text in ("", "."):
        return ""
    if text.startswith("/"):
        raise FmError("Path harus relatif.")
    parts = []
    for part in text.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise FmError("Path tidak valid.")
        if "\x00" in part:
            raise FmError("Path tidak valid.")
        parts.append(part)
    return "/".join(parts)


def _ext(name: str) -> str:
    return Path(name).suffix.lstrip(".").lower()


def _entry_from_stat(root: Path, path: Path, *, child_count=None) -> dict:
    try:
        st = path.stat()
    except OSError as exc:
        raise FmError(f"Tidak bisa membaca file: {path.name}") from exc
    is_dir = path.is_dir()
    rel = path.relative_to(root).as_posix()
    return {
        "name": path.name,
        "path": rel,
        "is_dir": is_dir,
        "size": 0 if is_dir else int(st.st_size),
        "mtime_ms": int(st.st_mtime * 1000),
        "ext": "" if is_dir else _ext(path.name),
        "child_count": child_count if is_dir else None,
    }


def _iter_children(path: Path, *, counts: bool = False) -> list[dict]:
    """Fallback directory iteration. Never scans child directories unless counts=True."""
    out = []
    try:
        with os.scandir(path) as it:
            raw = list(it)
    except OSError as exc:
        raise FmError("Tidak bisa membaca folder.") from exc
    raw.sort(key=lambda e: e.name.casefold())
    for entry in raw[:MAX_ENTRIES]:
        try:
            if entry.is_symlink():
                continue
            is_dir = entry.is_dir(follow_symlinks=False)
            if not is_dir and not entry.is_file(follow_symlinks=False):
                continue
            st = entry.stat(follow_symlinks=False)
            count = None
            if is_dir and counts:
                try:
                    count = sum(1 for e in os.scandir(entry.path) if not e.is_symlink())
                except OSError:
                    count = None
            out.append({
                "name": entry.name,
                "path": entry.path.replace("\\", "/"),
                "is_dir": is_dir,
                "size": 0 if is_dir else int(st.st_size),
                "mtime_ms": int(st.st_mtime * 1000),
                "ext": "" if is_dir else _ext(entry.name),
                "child_count": count,
            })
        except OSError:
            continue
    return out


def _fallback_list(root: Path, base: Path, *, counts: bool = False) -> list[dict]:
    out = _iter_children(base, counts=counts)
    root_str = root.as_posix().rstrip("/")
    for item in out:
        raw = item["path"]
        if root_str and raw.startswith(root_str + "/"):
            item["path"] = raw[len(root_str) + 1:]
        else:
            try:
                item["path"] = Path(raw).relative_to(root).as_posix()
            except ValueError:
                item["path"] = item["name"]
    return out


def _is_restricted_dir(root: Path, path: Path, base_rel: str) -> bool:
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        return False
    if base_rel == rel or base_rel.startswith(rel + "/"):
        return False
    name = path.name
    if name == ".thumbnails":
        return True
    return rel in ("Android/data", "Android/obb")


def _walk_files(base: Path, root: Path | None = None, *, skip_restricted: bool = True):
    stack = [base]
    base_rel = ""
    if root is not None:
        try:
            base_rel = base.relative_to(root).as_posix()
        except ValueError:
            base_rel = ""
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        entries.sort(key=lambda e: e.name.casefold())
        dirs = []
        for entry in entries:
            try:
                if entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    path = Path(entry.path)
                    if skip_restricted and root is not None and _is_restricted_dir(root, path, base_rel):
                        continue
                    dirs.append(path)
                elif entry.is_file(follow_symlinks=False):
                    yield Path(entry.path)
            except OSError:
                continue
        for directory in reversed(dirs):
            stack.append(directory)


def _hash_file(path: Path, algo: str = "sha256") -> str:
    h = hashlib.new(algo)
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(256 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _fuzzy_subsequence(hay: str, token: str) -> int | None:
    hi = 0
    prev = None
    score = 0
    consecutive = 0
    length = len(hay)
    for ch in token:
        found = None
        while hi < length:
            if hay[hi] == ch:
                found = hi
                hi += 1
                break
            hi += 1
        if found is None:
            return None
        if prev is not None:
            gap = max(0, found - prev - 1)
            if gap == 0:
                consecutive += 1
                score += 14 + min(consecutive, 6) * 6
            else:
                consecutive = 0
                score += 4 - min(gap, 40)
        else:
            score += 20 - min(found, 30)
        prev = found
    return max(1, score)


def _fuzzy_match_token(hay: str, token: str) -> int | None:
    if hay == token:
        return 1200
    if hay.startswith(token):
        diff = max(0, len(hay) - len(token))
        return max(120, 800 - min(diff, 200))
    pos = hay.find(token)
    if pos >= 0:
        diff = max(0, len(hay) - len(token))
        return max(60, 520 - min(pos, 200) - min(diff, 80))
    if len(token) < 2:
        return None
    return _fuzzy_subsequence(hay, token)


def _fuzzy_score(hay: str, tokens: list[str]) -> int | None:
    total = 0
    for token in tokens:
        score = _fuzzy_match_token(hay, token)
        if score is None:
            return None
        total += score
    return total


def _fallback_search(root: Path, target: Path, base_rel: str, query: str, limit: int, timeout_ms: int) -> dict:
    raw_query = str(query or "").strip().casefold()
    tokens = raw_query.split()
    if not tokens:
        return {"entries": [], "truncated": False, "scanned": 0}
    use_path = "/" in raw_query or len(tokens) > 1
    max_collect = max(400, min(2000, limit * 4))
    started = time.monotonic()
    deadline = started + max(0.1, timeout_ms / 1000.0)
    matches: list[tuple[int, str, dict]] = []
    truncated = False
    scanned = 0
    stack = [target]
    stop = False
    while stack and not stop:
        if time.monotonic() >= deadline:
            truncated = True
            break
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                entries = list(it)
        except OSError:
            continue
        entries.sort(key=lambda e: e.name.casefold())
        dirs = []
        for entry in entries:
            scanned += 1
            if scanned % 128 == 0 and time.monotonic() >= deadline:
                truncated = True
                stop = True
                break
            try:
                if entry.is_symlink():
                    continue
                name = entry.name
                path = Path(entry.path)
                is_dir = entry.is_dir(follow_symlinks=False)
                try:
                    rel = path.relative_to(root).as_posix()
                except ValueError:
                    continue
                haystack = (rel if use_path else name).casefold()
                score = _fuzzy_score(haystack, tokens)
                if score is not None:
                    if len(matches) >= max_collect:
                        truncated = True
                        stop = True
                        break
                    try:
                        value = _entry_from_stat(root, path)
                    except FmError:
                        value = None
                    if value is not None:
                        matches.append((score, rel.casefold(), value))
                if is_dir and not _is_restricted_dir(root, path, base_rel):
                    dirs.append(path)
            except OSError:
                continue
        if stop:
            break
        for directory in reversed(dirs):
            stack.append(directory)
    matches.sort(key=lambda item: (-item[0], item[1]))
    if len(matches) > limit:
        truncated = True
    return {
        "entries": [value for _, _, value in matches[:limit]],
        "truncated": truncated,
        "scanned": scanned,
    }


class FileManagerService:
    def __init__(self, app_root: Path, extra_roots: list[str] | None = None, cache_dir: Path | None = None):
        self.roots: list[dict] = []
        self._add_root("app", "Folder Scrapix", Path(app_root))
        storage_env = os.environ.get("SCRAPIX_STORAGE_ROOT", "").strip()
        if storage_env:
            self._add_root("storage", "Penyimpanan internal", Path(storage_env))
        for index, raw in enumerate(extra_roots or []):
            if not raw:
                continue
            path = Path(raw).expanduser()
            try:
                label = "Home" if path.resolve() == Path.home().resolve() else (path.name or str(path))
            except OSError:
                label = path.name or str(path)
            self._add_root(f"root-{index + 1}", label, path)
        if cache_dir is None:
            env_cache = os.environ.get("SCRAPIX_FM_CACHE", "").strip()
            if env_cache:
                cache_dir = Path(env_cache)
            else:
                cache_dir = Path(tempfile.gettempdir()) / "scrapix-fm-cache"
        self.cache_dir = Path(cache_dir)
        self._cache_lock = threading.Lock()
        self._list_cache: dict[tuple[str, str], tuple[float, int | None, list[dict]]] = {}
        self._counts_cache: dict[tuple[str, str], tuple[float, int | None, int | None]] = {}
        self._stats_cache: dict[tuple[str, str], tuple[float, dict]] = {}

    def _add_root(self, root_id: str, label: str, path: Path) -> None:
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return
        if not resolved.is_dir():
            return
        if any(r["path"] == str(resolved) for r in self.roots):
            return
        self.roots.append({
            "id": root_id,
            "label": label,
            "path": str(resolved),
        })

    def roots_info(self) -> dict:
        return {"roots": [dict(root) for root in self.roots]}

    def _root(self, root_id) -> dict:
        for root in self.roots:
            if root["id"] == root_id:
                return root
        raise FmError("Penyimpanan tidak dikenal.")

    def _resolve(self, root_id, rel_path, *, must_exist: bool = True) -> tuple[Path, Path, str]:
        root_spec = self._root(root_id)
        root = Path(root_spec["path"]).resolve()
        rel = _norm_rel(rel_path)
        target = root.joinpath(*rel.split("/")) if rel else root
        if target.is_symlink():
            raise FmError("Symlink tidak didukung.")
        if must_exist:
            try:
                resolved = target.resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise FmError("File atau folder tidak ditemukan.") from exc
            if resolved != root and root not in resolved.parents:
                raise FmError("Path berada di luar root.")
            return root, resolved, rel
        parent = target.parent
        try:
            parent_resolved = parent.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise FmError("Folder tujuan tidak ditemukan.") from exc
        if parent_resolved != root and root not in parent_resolved.parents:
            raise FmError("Path berada di luar root.")
        resolved = parent_resolved / target.name
        if resolved.is_symlink():
            raise FmError("Symlink tidak didukung.")
        if resolved.exists():
            raise FmError("Nama sudah dipakai.")
        return root, resolved, rel

    # ---- cache ----

    def _invalidate(self) -> None:
        with self._cache_lock:
            self._list_cache.clear()
            self._counts_cache.clear()
            self._stats_cache.clear()

    @staticmethod
    def _dir_sig(path: Path) -> int | None:
        try:
            return path.stat().st_mtime_ns
        except OSError:
            return None

    # ---- rust bridge ----

    @staticmethod
    def rust_binary() -> str | None:
        configured = os.environ.get("SCRAPIX_RUST_FM", "").strip()
        if configured and Path(configured).is_file():
            return configured
        found = shutil.which("scrapix-fm")
        return found or None

    def _run_rust(
        self,
        command: str,
        root: Path,
        rel: str,
        extra: list[str] | None = None,
        *,
        stdin_text: str | None = None,
        timeout: float = 45,
    ) -> dict | None:
        binary = self.rust_binary()
        if not binary:
            return None
        cmd = [binary, command, "--root", str(root)]
        if command != "counts":
            cmd.extend(["--path", rel])
        if extra:
            cmd.extend(extra)
        try:
            proc = subprocess.run(
                cmd,
                input=stdin_text,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if proc.returncode != 0:
            return None
        try:
            data = json.loads(proc.stdout or "{}")
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def _rust(self, command: str, root: Path, rel: str, extra: list[str] | None = None) -> dict | None:
        timeout = 45.0
        if command == "list":
            timeout = 20.0
        elif command == "search":
            timeout = 12.0
        elif command == "counts":
            timeout = 20.0
        elif command == "stats":
            timeout = 15.0
        elif command in ("duplicates", "large"):
            timeout = 90.0
        elif command == "hash" or (command == "info" and extra and "--hash" in extra):
            timeout = 300.0
        return self._run_rust(command, root, rel, extra, timeout=timeout)

    # ---- read operations ----

    def list_dir(self, root_id, rel_path="", *, counts: bool = False) -> dict:
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        entries: list[dict] | None = None
        if not counts:
            key = (root_id, rel)
            sig = self._dir_sig(target)
            now = time.monotonic()
            with self._cache_lock:
                cached = self._list_cache.get(key)
            if cached and now - cached[0] < LIST_CACHE_TTL and cached[1] == sig:
                entries = cached[2]
        if entries is None:
            extra = ["--counts", "1"] if counts else None
            data = self._rust("list", root, rel, extra)
            raw_entries = data.get("entries") if isinstance(data, dict) else None
            if not isinstance(raw_entries, list):
                raw_entries = _fallback_list(root, target, counts=counts)
            entries = [
                e for e in raw_entries
                if isinstance(e, dict) and e.get("name") not in (".", "..")
            ][:MAX_ENTRIES]
            if not counts:
                sig = self._dir_sig(target)
                with self._cache_lock:
                    self._list_cache[key] = (time.monotonic(), sig, entries)
        return {"root": root_id, "path": rel, "entries": entries}

    def counts(self, root_id, raw_paths) -> dict:
        if not isinstance(raw_paths, list):
            raise FmError("Daftar path tidak valid.")
        if len(raw_paths) > MAX_COUNT_PATHS:
            raise FmError("Terlalu banyak path untuk dihitung.")
        root_spec = self._root(root_id)
        root = Path(root_spec["path"]).resolve()
        normalized: list[str] = []
        targets: dict[str, Path] = {}
        for raw in raw_paths:
            try:
                rel = _norm_rel(raw)
            except FmError:
                continue
            if not rel or rel in targets:
                if rel and rel not in normalized:
                    normalized.append(rel)
                continue
            try:
                _r, target, norm = self._resolve(root_id, rel)
            except FmError:
                normalized.append(rel)
                targets[rel] = None  # type: ignore[assignment]
                continue
            normalized.append(rel)
            targets[rel] = target
        result: dict[str, int | None] = {rel: None for rel in normalized}
        now = time.monotonic()
        missing: list[str] = []
        sigs: dict[str, int | None] = {}
        for rel in normalized:
            target = targets.get(rel)
            if target is None:
                continue
            if not target.is_dir():
                continue
            sig = self._dir_sig(target)
            sigs[rel] = sig
            key = (root_id, rel)
            with self._cache_lock:
                cached = self._counts_cache.get(key)
            if cached and now - cached[0] < COUNTS_CACHE_TTL and cached[1] == sig:
                result[rel] = cached[2]
            else:
                missing.append(rel)
        if missing:
            rust_counts = None
            data = self._run_rust(
                "counts",
                root,
                "",
                stdin_text=json.dumps(missing),
                timeout=20.0,
            )
            if isinstance(data, dict) and isinstance(data.get("counts"), dict):
                rust_counts = data["counts"]
            for rel in missing:
                value = None
                if isinstance(rust_counts, dict) and rel in rust_counts:
                    raw_value = rust_counts.get(rel)
                    if isinstance(raw_value, int) or raw_value is None:
                        value = raw_value
                if value is None:
                    target = targets.get(rel)
                    if target is not None and target.is_dir():
                        try:
                            value = sum(1 for e in os.scandir(target) if not e.is_symlink())
                        except OSError:
                            value = None
                result[rel] = value
                with self._cache_lock:
                    self._counts_cache[(root_id, rel)] = (time.monotonic(), sigs.get(rel), value)
        return {"root": root_id, "counts": result}

    def search(self, root_id, rel_path, query, limit: int = 100) -> dict:
        q = str(query or "").strip()
        if not q:
            raise FmError("Kata kunci pencarian kosong.")
        if len(q) > 120:
            raise FmError("Kata kunci pencarian terlalu panjang.")
        limit = max(1, min(int(limit or 100), MAX_SEARCH_RESULTS))
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        data = self._rust(
            "search",
            root,
            rel,
            ["--query", q, "--limit", str(limit), "--timeout-ms", str(SEARCH_TIMEOUT_MS)],
        )
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            fallback = _fallback_search(root, target, rel, q, limit, SEARCH_TIMEOUT_MS)
            entries = fallback["entries"]
            truncated = fallback["truncated"]
            scanned = fallback["scanned"]
        else:
            truncated = bool(data.get("truncated")) if isinstance(data, dict) else False
            scanned = int(data.get("scanned") or 0) if isinstance(data, dict) else 0
        return {
            "root": root_id,
            "path": rel,
            "entries": entries[:limit],
            "truncated": truncated,
            "scanned": scanned,
        }

    def duplicates(self, root_id, rel_path="") -> dict:
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        data = self._rust("duplicates", root, rel)
        groups = data.get("groups") if isinstance(data, dict) else None
        if not isinstance(groups, list):
            by_size: dict[int, list[Path]] = {}
            for file_path in _walk_files(target, root):
                try:
                    size = file_path.stat().st_size
                except OSError:
                    continue
                if size <= 0:
                    continue
                by_size.setdefault(size, []).append(file_path)
            groups = []
            for size, files in sorted(by_size.items(), reverse=True):
                if len(files) < 2:
                    continue
                by_hash: dict[str, list[str]] = {}
                for file_path in files:
                    try:
                        digest = _hash_file(file_path, "sha256")
                    except OSError:
                        continue
                    by_hash.setdefault(digest, []).append(file_path.relative_to(root).as_posix())
                for digest, paths in by_hash.items():
                    if len(paths) >= 2:
                        groups.append({"size": size, "hash": digest, "files": sorted(paths)})
                        if len(groups) >= MAX_DUPLICATE_GROUPS:
                            break
                if len(groups) >= MAX_DUPLICATE_GROUPS:
                    break
        return {"root": root_id, "path": rel, "groups": groups[:MAX_DUPLICATE_GROUPS]}

    def large_files(self, root_id, rel_path, min_bytes: int, limit: int = 100) -> dict:
        minimum = max(0, int(min_bytes))
        limit = max(1, min(int(limit or 100), MAX_LARGE_RESULTS))
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        data = self._rust("large", root, rel, ["--min-bytes", str(minimum), "--limit", str(limit)])
        entries = data.get("entries") if isinstance(data, dict) else None
        if not isinstance(entries, list):
            entries = []
            for file_path in _walk_files(target, root):
                try:
                    if file_path.stat().st_size >= minimum:
                        entries.append(_entry_from_stat(root, file_path))
                except (OSError, FmError):
                    continue
            entries.sort(key=lambda e: (-int(e.get("size") or 0), e.get("path", "").casefold()))
        return {"root": root_id, "path": rel, "entries": entries[:limit]}

    def info(self, root_id, rel_path, *, include_hash: bool = False) -> dict:
        root, target, rel = self._resolve(root_id, rel_path)
        if not rel:
            raise FmError("Pilih file atau folder.")
        extra = ["--hash", "1"] if include_hash else None
        data = self._rust("info", root, rel, extra)
        if isinstance(data, dict) and "name" in data:
            entry = dict(data)
        else:
            child_count = None
            if target.is_dir():
                try:
                    child_count = sum(
                        1 for e in os.scandir(target) if not Path(e.path).is_symlink()
                    )
                except OSError:
                    child_count = None
            entry = _entry_from_stat(root, target, child_count=child_count)
            if target.is_file():
                try:
                    entry["sha256"] = _hash_file(target, "sha256") if include_hash else None
                except OSError:
                    entry["sha256"] = None
            else:
                entry["sha256"] = None
        entry["root"] = root_id
        entry["abs_path"] = str(target)
        return entry

    def hash_file(self, root_id, rel_path) -> dict:
        root, target, rel = self._resolve(root_id, rel_path)
        if not rel or not target.is_file():
            raise FmError("Bukan sebuah file.")
        data = self._rust("hash", root, rel)
        sha = data.get("sha256") if isinstance(data, dict) else None
        if not isinstance(sha, str) or not sha:
            try:
                sha = _hash_file(target, "sha256")
            except OSError as exc:
                raise FmError("Gagal membaca file.") from exc
        try:
            st = target.stat()
            size = int(st.st_size)
            mtime_ms = int(st.st_mtime * 1000)
        except OSError:
            size = 0
            mtime_ms = 0
        return {
            "root": root_id,
            "path": rel,
            "name": target.name,
            "sha256": sha,
            "size": size,
            "mtime_ms": mtime_ms,
        }

    def locate(self, root_id, rel_path) -> dict:
        _root, target, rel = self._resolve(root_id, rel_path)
        return {
            "root": root_id,
            "path": rel,
            "name": target.name,
            "abs_path": str(target),
            "is_dir": target.is_dir(),
            "is_file": target.is_file(),
        }

    def disk_stats(self, root_id, rel_path="") -> dict:
        _root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        disk_total = disk_free = 0
        try:
            usage = os.statvfs(target)
            disk_total = usage.f_blocks * usage.f_frsize
            disk_free = usage.f_bavail * usage.f_frsize
        except (OSError, AttributeError):
            pass
        return {
            "root": root_id,
            "path": rel,
            "disk_total": disk_total,
            "disk_used": max(0, disk_total - disk_free),
            "disk_free": disk_free,
        }

    def stats(self, root_id, rel_path="") -> dict:
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        key = (root_id, rel)
        now = time.monotonic()
        with self._cache_lock:
            cached = self._stats_cache.get(key)
        if cached and now - cached[0] < STATS_CACHE_TTL:
            return dict(cached[1])
        data = self._rust("stats", root, rel, ["--timeout-ms", str(STATS_TIMEOUT_MS)])
        files = dirs = total = 0
        truncated = False
        if isinstance(data, dict) and "files" in data:
            files = int(data.get("files") or 0)
            dirs = int(data.get("dirs") or 0)
            total = int(data.get("bytes") or 0)
            truncated = bool(data.get("truncated"))
        else:
            start = time.monotonic()
            deadline = start + STATS_TIMEOUT_MS / 1000.0
            base_rel = rel
            scanned = 0
            stack = [target]
            while stack:
                if time.monotonic() >= deadline:
                    truncated = True
                    break
                current = stack.pop()
                try:
                    with os.scandir(current) as it:
                        entries = list(it)
                except OSError:
                    continue
                for entry in entries:
                    scanned += 1
                    if scanned % 128 == 0 and time.monotonic() >= deadline:
                        truncated = True
                        stack.clear()
                        break
                    try:
                        if entry.is_symlink():
                            continue
                        path = Path(entry.path)
                        if entry.is_dir(follow_symlinks=False):
                            if _is_restricted_dir(root, path, base_rel):
                                continue
                            dirs += 1
                            stack.append(path)
                        elif entry.is_file(follow_symlinks=False):
                            files += 1
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        disk = self.disk_stats(root_id, rel)
        result = {
            "root": root_id,
            "path": rel,
            "files": files,
            "dirs": dirs,
            "bytes": total,
            "truncated": truncated,
            "disk_total": disk["disk_total"],
            "disk_used": disk["disk_used"],
            "disk_free": disk["disk_free"],
        }
        with self._cache_lock:
            self._stats_cache[key] = (time.monotonic(), dict(result))
        return result

    def thumbnail(self, root_id, rel_path, width: int = 1600) -> Path:
        _root, target, _rel = self._resolve(root_id, rel_path)
        if not target.is_file():
            raise FmError("Bukan sebuah file.")
        try:
            return fm_media.get_thumbnail(target, self.cache_dir, width=width)
        except fm_media.MediaError as exc:
            raise FmError(str(exc)) from exc

    # ---- mutations ----

    def mkdir(self, root_id, rel_path, raw_name) -> dict:
        name = _safe_name(raw_name)
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Bukan sebuah folder.")
        new_path = target / name
        if new_path.is_symlink():
            raise FmError("Symlink tidak didukung.")
        try:
            new_path.mkdir()
        except FileExistsError as exc:
            raise FmError("Folder dengan nama itu sudah ada.") from exc
        except OSError as exc:
            raise FmError("Gagal membuat folder.") from exc
        self._invalidate()
        return _entry_from_stat(root, new_path, child_count=0)

    def rename(self, root_id, rel_path, raw_new_name) -> dict:
        new_name = _safe_name(raw_new_name)
        root, target, rel = self._resolve(root_id, rel_path)
        if not rel:
            raise FmError("Root tidak bisa di-rename.")
        if target.name == new_name:
            return _entry_from_stat(root, target)
        new_path = target.parent / new_name
        if new_path.is_symlink() or new_path.exists():
            raise FmError("Nama sudah dipakai.")
        try:
            os.rename(target, new_path)
        except OSError as exc:
            raise FmError("Gagal mengganti nama.") from exc
        self._invalidate()
        return _entry_from_stat(root, new_path)

    def delete(self, root_id, raw_paths) -> dict:
        if not isinstance(raw_paths, list) or not raw_paths:
            raise FmError("Tidak ada file yang dipilih.")
        if len(raw_paths) > MAX_DELETE_ITEMS:
            raise FmError("Terlalu banyak item untuk dihapus.")
        deleted = []
        for item in raw_paths:
            root, target, rel = self._resolve(root_id, item)
            if not rel or target == root:
                raise FmError("Root tidak bisa dihapus.")
            try:
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            except OSError as exc:
                raise FmError(f"Gagal menghapus {target.name}.") from exc
            deleted.append(rel)
        self._invalidate()
        return {"deleted": deleted}

    def _dest_dir(self, dest_root_id, dest_rel) -> tuple[Path, Path, str]:
        root, target, rel = self._resolve(dest_root_id, dest_rel)
        if not target.is_dir():
            raise FmError("Tujuan bukan folder.")
        return root, target, rel

    def copy_or_move(self, root_id, raw_paths, dest_root_id, dest_rel, *, move: bool) -> dict:
        if not isinstance(raw_paths, list) or not raw_paths:
            raise FmError("Tidak ada file yang dipilih.")
        if len(raw_paths) > MAX_DELETE_ITEMS:
            raise FmError("Terlalu banyak item.")
        dest_root, dest_dir, _ = self._dest_dir(dest_root_id or root_id, dest_rel)
        results = []
        for item in raw_paths:
            _src_root, src, rel = self._resolve(root_id, item)
            if not rel:
                raise FmError("Root tidak bisa dipindahkan.")
            if src == dest_dir or dest_dir in src.parents:
                raise FmError("Folder tidak bisa dipindahkan ke dalam dirinya sendiri.")
            target = dest_dir / src.name
            if target.exists() or target.is_symlink():
                stem, suffix = Path(src.name).stem, Path(src.name).suffix
                counter = 1
                while True:
                    candidate = dest_dir / f"{stem} ({counter}){suffix}"
                    if not candidate.exists() and not candidate.is_symlink():
                        target = candidate
                        break
                    counter += 1
            try:
                if move:
                    shutil.move(str(src), str(target))
                elif src.is_dir():
                    shutil.copytree(src, target, symlinks=False)
                else:
                    shutil.copy2(src, target)
            except OSError as exc:
                raise FmError(f"Gagal {'memindahkan' if move else 'menyalin'} {src.name}.") from exc
            results.append(target.relative_to(dest_root).as_posix())
        self._invalidate()
        return {"root": dest_root_id or root_id, "paths": results}

    def compress(self, root_id, rel_path, raw_paths, raw_name="") -> dict:
        if not isinstance(raw_paths, list) or not raw_paths:
            raise FmError("Tidak ada file yang dipilih.")
        root, target_dir, rel = self._resolve(root_id, rel_path)
        if not target_dir.is_dir():
            raise FmError("Bukan sebuah folder.")
        base_name = _safe_name(raw_name) if raw_name else "arsip.zip"
        if not base_name.lower().endswith(".zip"):
            base_name += ".zip"
        stem, suffix = Path(base_name).stem, ".zip"
        dest = target_dir / f"{stem}{suffix}"
        counter = 1
        while dest.exists():
            dest = target_dir / f"{stem} ({counter}){suffix}"
            counter += 1
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".fmzip-", suffix=".tmp", dir=target_dir)
            os.close(fd)
            with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for item in raw_paths:
                    _r, src, src_rel = self._resolve(root_id, item)
                    if not src_rel:
                        continue
                    if src.is_dir():
                        for file_path in _walk_files(src, skip_restricted=False):
                            arcname = f"{src.name}/{file_path.relative_to(src).as_posix()}"
                            zf.write(file_path, arcname)
                    elif src.is_file():
                        zf.write(src, src.name)
            os.replace(tmp_path, dest)
            tmp_path = None
        except (OSError, zipfile.BadZipFile) as exc:
            raise FmError("Gagal membuat arsip zip.") from exc
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        self._invalidate()
        return _entry_from_stat(root, dest)

    def upload(self, root_id, rel_path, files) -> list[dict]:
        root, target, rel = self._resolve(root_id, rel_path)
        if not target.is_dir():
            raise FmError("Tujuan bukan folder.")
        saved = []
        for storage in files:
            raw_name = getattr(storage, "filename", "") or ""
            name = Path(str(raw_name).replace("\\", "/")).name.strip()
            if not name or name in (".", ".."):
                continue
            try:
                name = _safe_name(name)
            except FmError:
                continue
            dest = target / name
            if dest.exists() or dest.is_symlink():
                stem, suffix = Path(name).stem, Path(name).suffix
                counter = 1
                while True:
                    candidate = target / f"{stem} ({counter}){suffix}"
                    if not candidate.exists() and not candidate.is_symlink():
                        dest = candidate
                        break
                    counter += 1
            fd, tmp_path = tempfile.mkstemp(prefix=".fmupload-", suffix=".tmp", dir=target)
            try:
                with os.fdopen(fd, "wb") as out_handle:
                    storage.save(out_handle)
                os.replace(tmp_path, dest)
                tmp_path = None
            except OSError as exc:
                raise FmError(f"Gagal menyimpan {name}.") from exc
            finally:
                if tmp_path is not None:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
            saved.append(_entry_from_stat(root, dest))
        if not saved:
            raise FmError("Tidak ada file yang diunggah.")
        self._invalidate()
        return saved

    def read_text(self, root_id, rel_path, max_bytes: int = MAX_TEXT_BYTES) -> dict:
        _root, target, rel = self._resolve(root_id, rel_path)
        if not rel or not target.is_file():
            raise FmError("Bukan sebuah file.")
        try:
            limit = int(max_bytes)
        except (TypeError, ValueError) as exc:
            raise FmError("Batas ukuran tidak valid.") from exc
        if limit < 0:
            raise FmError("Batas ukuran tidak valid.")
        try:
            st = target.stat()
            if int(st.st_size) > limit:
                raise FmError("File terlalu besar (maks 2 MB).")
            data = target.read_bytes()
        except FmError:
            raise
        except OSError as exc:
            raise FmError(f"Gagal membaca file: {target.name}") from exc
        if b"\x00" in data:
            raise FmError("File biner tidak bisa dibuka sebagai teks.")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise FmError("File biner tidak bisa dibuka sebagai teks.") from exc
        try:
            st = target.stat()
        except OSError:
            st = None
        mtime_ms = int(st.st_mtime * 1000) if st is not None else 0
        return {
            "root": root_id,
            "path": rel,
            "name": target.name,
            "size": len(data),
            "mtime_ms": mtime_ms,
            "content": text,
            "abs_path": str(target),
        }

    def write_text(self, root_id, rel_path, content) -> dict:
        if not isinstance(content, str):
            raise FmError("Isi file harus berupa teks.")
        root_spec = self._root(root_id)
        root = Path(root_spec["path"]).resolve()
        rel = _norm_rel(rel_path)
        if not rel:
            raise FmError("Path file tidak valid.")
        raw_target = root.joinpath(*rel.split("/"))
        if raw_target.is_symlink():
            raise FmError("Symlink tidak didukung.")
        try:
            parent_resolved = raw_target.parent.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise FmError("Folder tujuan tidak ditemukan.") from exc
        if parent_resolved != root and root not in parent_resolved.parents:
            raise FmError("Path berada di luar root.")
        target = parent_resolved / raw_target.name
        if target.is_symlink():
            raise FmError("Symlink tidak didukung.")
        if target.exists() and not target.is_file():
            raise FmError("Path adalah sebuah folder.")
        data = content.encode("utf-8")
        if len(data) > MAX_TEXT_BYTES:
            raise FmError("Ukuran teks terlalu besar (maks 2 MB).")
        mode = None
        if target.exists():
            try:
                mode = os.stat(target).st_mode & 0o7777
            except OSError:
                mode = None
        tmp_path = None
        try:
            fd, tmp_path = tempfile.mkstemp(prefix=".fmwrite-", suffix=".tmp", dir=parent_resolved)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
            except Exception:
                try:
                    os.close(fd)
                except OSError:
                    pass
                raise
            if mode is not None:
                try:
                    os.chmod(tmp_path, mode)
                except OSError:
                    pass
            os.replace(tmp_path, target)
            tmp_path = None
            st = os.stat(target)
        except OSError as exc:
            raise FmError(f"Gagal menulis file: {target.name}") from exc
        finally:
            if tmp_path is not None:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
        self._invalidate()
        return {
            "root": root_id,
            "path": rel,
            "name": target.name,
            "size": len(data),
            "mtime_ms": int(st.st_mtime * 1000),
            "abs_path": str(target),
        }

    def file_for_send(self, root_id, rel_path) -> Path:
        _root, target, rel = self._resolve(root_id, rel_path)
        if not rel or not target.is_file():
            raise FmError("File tidak ditemukan.")
        return target
