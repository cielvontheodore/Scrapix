from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import ssl
import stat
import subprocess
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, urlparse

from . import converter as _converter
from .cancel import JobCancelled, check_cancel, run_process
from .downloader import audio_output_codec, ffmpeg_path


class ToolkitError(Exception):
    """Kesalahan yang aman ditampilkan ke pengguna."""


AUDIO_EXTS = (".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".opus")
IMAGE_EXTS = (
    ".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff",
)
VIDEO_EXTS = (".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".3gp", ".ts")

_MEDIA_AUDIO_EXTS = {"." + e for e in _converter.AUDIO_EXTS}
_MEDIA_VIDEO_EXTS = {"." + e for e in _converter.VIDEO_EXTS}

MAX_TEXT_BYTES = 2_000_000
MAX_ARCHIVE_BYTES = 500 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 5000
MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_LYRICS_BYTES = 100 * 1024
MAX_HTTP_PREVIEW = 200 * 1024
MAX_DUPLICATE_SCAN = 20_000
MAX_MUSIC_FILES = 2000
MAX_ART_BYTES = 5 * 1024 * 1024

MEDIA_OPS = [
    "image_compress",
    "pdf_compress",
    "strip_metadata",
    "extract_audio",
    "video_gif",
    "trim_media",
    "video_compress",
]


# ---------------------------------------------------------------------------
# Path safety helpers


def _resolve_root(root: Path | str) -> Path:
    base = Path(root)
    if not base.exists():
        raise ToolkitError("Folder kerja tidak ditemukan.")
    if not base.is_dir():
        raise ToolkitError("Folder kerja bukan direktori.")
    try:
        resolved = base.resolve(strict=True)
    except OSError as exc:
        raise ToolkitError(f"Folder kerja tidak bisa dibuka: {exc}") from exc
    return resolved


def _is_within(base: Path, candidate: Path) -> bool:
    try:
        candidate.resolve(strict=False).relative_to(base)
        return True
    except (OSError, ValueError):
        return False


def _rel(root: Path, path: Path) -> str:
    try:
        rel = path.relative_to(root)
    except ValueError as exc:
        raise ToolkitError("Path di luar folder kerja.") from exc
    return "" if not rel.parts else rel.as_posix()


def _safe_path(
    root: Path,
    rel_path: str,
    *,
    allow_root: bool = True,
    must_exist: bool = False,
) -> Path:
    if not isinstance(rel_path, str):
        raise ToolkitError("Path tidak valid.")
    raw = rel_path.replace("\\", "/")
    if "\x00" in raw:
        raise ToolkitError("Path mengandung karakter tidak valid.")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ToolkitError("Path harus relatif terhadap folder kerja.")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ToolkitError("Path tidak boleh keluar dari folder kerja.")
        parts.append(part)
    if not parts and not allow_root:
        raise ToolkitError("Path tidak boleh menunjuk folder kerja.")
    candidate = root.joinpath(*parts) if parts else root
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as exc:
        raise ToolkitError(f"Path tidak valid: {exc}") from exc
    try:
        resolved.relative_to(root)
    except ValueError as exc:
        raise ToolkitError("Path keluar dari folder kerja (symlink tidak aman).") from exc
    if must_exist and not candidate.exists():
        raise ToolkitError(f"'{rel_path}' tidak ditemukan.")
    return candidate


def _validate_name(name: str) -> str:
    if not isinstance(name, str):
        raise ToolkitError("Nama tidak valid.")
    if "\x00" in name:
        raise ToolkitError("Nama mengandung karakter tidak valid.")
    stripped = name.strip()
    if not stripped or stripped in (".", "..") or "/" in name or "\\" in name:
        raise ToolkitError("Nama file/folder tidak valid.")
    return stripped


def _entry(root: Path, path: Path) -> dict:
    try:
        st = path.stat()
    except OSError as exc:
        raise ToolkitError(f"Gagal membaca '{path.name}': {exc}") from exc
    is_dir = path.is_dir()
    return {
        "name": path.name,
        "path": _rel(root, path),
        "is_dir": is_dir,
        "size": int(st.st_size),
        "mtime": float(st.st_mtime),
        "ext": "" if is_dir else path.suffix.lower().lstrip("."),
    }


def _unique_path(directory: Path, filename: str) -> Path:
    target = directory / filename
    if not target.exists():
        return target
    suffix = target.suffix
    stem = target.name[:-len(suffix)] if suffix else target.name
    n = 1
    while True:
        candidate = directory / f"{stem} ({n}){suffix}"
        if not candidate.exists():
            return candidate
        n += 1


# ---------------------------------------------------------------------------
# File manager


def list_dir(root: Path | str, rel_path: str = "") -> dict:
    base = _resolve_root(root)
    target = _safe_path(base, rel_path, allow_root=True, must_exist=True)
    if not target.is_dir():
        raise ToolkitError("Path bukan direktori.")
    entries: list[dict] = []
    try:
        children = list(target.iterdir())
    except OSError as exc:
        raise ToolkitError(f"Gagal membuka folder: {exc}") from exc
    for child in children:
        if not _is_within(base, child):
            continue
        try:
            if child.is_symlink() and not child.exists():
                continue
            st = child.stat()
            is_dir = child.is_dir()
        except OSError:
            continue
        display_path = _rel(base, child)
        entries.append({
            "name": child.name,
            "path": display_path,
            "is_dir": is_dir,
            "size": int(st.st_size),
            "mtime": float(st.st_mtime),
            "ext": "" if is_dir else child.suffix.lower().lstrip("."),
        })
    entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))
    return {"path": _rel(base, target), "entries": entries}


def mkdir(root: Path | str, rel_path: str, name: str) -> dict:
    base = _resolve_root(root)
    parent = _safe_path(base, rel_path, allow_root=True, must_exist=True)
    if not parent.is_dir():
        raise ToolkitError("Path induk bukan direktori.")
    clean = _validate_name(name)
    target = parent / clean
    if not _is_within(base, target):
        raise ToolkitError("Path keluar dari folder kerja.")
    if target.exists():
        raise ToolkitError(f"'{clean}' sudah ada.")
    try:
        target.mkdir()
    except OSError as exc:
        raise ToolkitError(f"Gagal membuat folder: {exc}") from exc
    return _entry(base, target)


def rename(root: Path | str, rel_path: str, new_name: str) -> dict:
    base = _resolve_root(root)
    src = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    clean = _validate_name(new_name)
    target = src.parent / clean
    if not _is_within(base, target):
        raise ToolkitError("Path keluar dari folder kerja.")
    if target == src:
        return _entry(base, src)
    if target.exists() or target.is_symlink():
        raise ToolkitError(f"'{clean}' sudah ada.")
    try:
        src.rename(target)
    except OSError as exc:
        raise ToolkitError(f"Gagal mengganti nama: {exc}") from exc
    return _entry(base, target)


def delete_paths(root: Path | str, paths: list[str]) -> int:
    base = _resolve_root(root)
    if not isinstance(paths, list) or not paths:
        raise ToolkitError("Tidak ada path yang dipilih.")
    targets: list[Path] = []
    seen: set[Path] = set()
    for rel in paths:
        target = _safe_path(base, rel, allow_root=False, must_exist=True)
        if target not in seen:
            seen.add(target)
            targets.append(target)
    count = 0
    for target in targets:
        try:
            if target.is_symlink() or not target.is_dir():
                target.unlink()
            else:
                shutil.rmtree(target)
            count += 1
        except OSError as exc:
            raise ToolkitError(f"Gagal menghapus '{_rel(base, target)}': {exc}") from exc
    return count


def write_text_file(root: Path | str, rel_path: str, content: str) -> dict:
    base = _resolve_root(root)
    target = _safe_path(base, rel_path, allow_root=False)
    if not isinstance(content, str):
        raise ToolkitError("Isi file harus berupa teks.")
    data = content.encode("utf-8")
    if len(data) > MAX_TEXT_BYTES:
        raise ToolkitError("Ukuran teks terlalu besar (maksimal 2 MB).")
    if target.exists() and target.is_dir():
        raise ToolkitError("Path adalah sebuah folder.")
    if target.exists() and target.is_symlink() and not _is_within(base, target):
        raise ToolkitError("Path keluar dari folder kerja.")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    except OSError as exc:
        raise ToolkitError(f"Gagal menulis file: {exc}") from exc
    return _entry(base, target)


def read_text_file(
    root: Path | str, rel_path: str, max_bytes: int = MAX_TEXT_BYTES
) -> dict:
    base = _resolve_root(root)
    target = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    if not target.is_file():
        raise ToolkitError("Path bukan file.")
    try:
        limit = int(max_bytes)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Batas ukuran tidak valid.") from exc
    if limit < 0:
        raise ToolkitError("Batas ukuran tidak valid.")
    try:
        size = target.stat().st_size
        if size > limit:
            raise ToolkitError("File terlalu besar untuk dibuka di editor.")
        data = target.read_bytes()
    except ToolkitError:
        raise
    except OSError as exc:
        raise ToolkitError(f"Gagal membaca file: {exc}") from exc
    return {
        "path": _rel(base, target),
        "content": data.decode("utf-8", errors="replace"),
    }


# ---------------------------------------------------------------------------
# Archives


def _archive_parts(name: str) -> list[str]:
    if not isinstance(name, str):
        raise ToolkitError("Nama entri arsip tidak valid.")
    raw = name.replace("\\", "/")
    if "\x00" in raw:
        raise ToolkitError("Nama entri arsip tidak valid.")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ToolkitError("Arsip berisi path absolut yang tidak aman.")
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise ToolkitError("Arsip berisi path tidak aman (zip-slip).")
        parts.append(part)
    return parts


def _unique_extract_dir(src: Path) -> Path:
    name = src.name
    lower = name.lower()
    if lower.endswith(".tar.gz"):
        stem = name[:-7]
    elif lower.endswith(".tgz"):
        stem = name[:-4]
    elif lower.endswith((".zip", ".tar", ".gz")):
        stem = name[:-len(src.suffix)]
    else:
        raise ToolkitError(
            "Format arsip tidak didukung (.zip, .tar, .tar.gz, .tgz, .gz)."
        )
    stem = stem.strip() or "extracted"
    candidate = src.parent / stem
    if not candidate.exists():
        return candidate
    candidate = src.parent / f"{stem}_extracted"
    n = 2
    while candidate.exists():
        candidate = src.parent / f"{stem}_extracted_{n}"
        n += 1
    return candidate


def _extract_zip(
    base: Path,
    src: Path,
    dest: Path,
    created_files: list[Path],
) -> list[Path]:
    files: list[Path] = []
    count = 0
    total = 0
    try:
        zf = zipfile.ZipFile(src, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise ToolkitError(f"Gagal membuka arsip ZIP: {exc}") from exc
    with zf:
        for info in zf.infolist():
            count += 1
            if count > MAX_ARCHIVE_ENTRIES:
                raise ToolkitError("Arsip berisi terlalu banyak entri.")
            parts = _archive_parts(info.filename)
            if not parts:
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ToolkitError("Arsip berisi symlink yang tidak diizinkan.")
            target = dest.joinpath(*parts)
            if not _is_within(dest, target):
                raise ToolkitError("Arsip berisi path tidak aman (zip-slip).")
            if info.is_dir() or info.filename.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > MAX_ARCHIVE_BYTES or total + info.file_size > MAX_ARCHIVE_BYTES:
                raise ToolkitError("Ukuran hasil ekstrak melebihi batas 500 MB.")
            if target.exists() and target.is_symlink():
                raise ToolkitError("Target ekstrak berupa symlink yang tidak aman.")
            target.parent.mkdir(parents=True, exist_ok=True)
            created_files.append(target)
            try:
                with zf.open(info, "r") as src_fh, target.open("wb") as out_fh:
                    while True:
                        chunk = src_fh.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_ARCHIVE_BYTES:
                            raise ToolkitError("Ukuran hasil ekstrak melebihi batas 500 MB.")
                        out_fh.write(chunk)
            except ToolkitError:
                raise
            except Exception as exc:
                raise ToolkitError(f"Gagal mengekstrak '{info.filename}': {exc}") from exc
            files.append(target)
    return files


def _extract_tar(
    base: Path,
    src: Path,
    dest: Path,
    created_files: list[Path],
) -> list[Path]:
    files: list[Path] = []
    count = 0
    total = 0
    try:
        tf = tarfile.open(src, "r:*")
    except (tarfile.TarError, OSError) as exc:
        raise ToolkitError(f"Gagal membuka arsip TAR: {exc}") from exc
    with tf:
        for member in tf:
            count += 1
            if count > MAX_ARCHIVE_ENTRIES:
                raise ToolkitError("Arsip berisi terlalu banyak entri.")
            if member.issym() or member.islnk():
                raise ToolkitError("Arsip berisi symlink yang tidak diizinkan.")
            if not (member.isfile() or member.isdir()):
                raise ToolkitError("Jenis entri arsip tidak didukung.")
            parts = _archive_parts(member.name)
            if not parts:
                continue
            target = dest.joinpath(*parts)
            if not _is_within(dest, target):
                raise ToolkitError("Arsip berisi path tidak aman (zip-slip).")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if member.size < 0 or member.size > MAX_ARCHIVE_BYTES or total + member.size > MAX_ARCHIVE_BYTES:
                raise ToolkitError("Ukuran hasil ekstrak melebihi batas 500 MB.")
            if target.exists() and target.is_symlink():
                raise ToolkitError("Target ekstrak berupa symlink yang tidak aman.")
            target.parent.mkdir(parents=True, exist_ok=True)
            created_files.append(target)
            try:
                src_fh = tf.extractfile(member)
                if src_fh is None:
                    raise ToolkitError(f"Gagal membaca entri '{member.name}'.")
                with src_fh, target.open("wb") as out_fh:
                    while True:
                        chunk = src_fh.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_ARCHIVE_BYTES:
                            raise ToolkitError("Ukuran hasil ekstrak melebihi batas 500 MB.")
                        out_fh.write(chunk)
            except ToolkitError:
                raise
            except Exception as exc:
                raise ToolkitError(f"Gagal mengekstrak '{member.name}': {exc}") from exc
            files.append(target)
    return files


def _extract_gz(base: Path, src: Path, dest: Path, created_files: list[Path]) -> list[Path]:
    out_name = src.name[:-3] if src.name.lower().endswith(".gz") else src.stem + ".out"
    if not out_name:
        out_name = "extracted"
    target = dest / out_name
    if not _is_within(dest, target):
        raise ToolkitError("Path hasil ekstrak tidak aman.")
    if target.exists() and target.is_symlink():
        raise ToolkitError("Target ekstrak berupa symlink yang tidak aman.")
    created_files.append(target)
    total = 0
    try:
        with gzip.open(src, "rb") as src_fh, target.open("wb") as out_fh:
            while True:
                chunk = src_fh.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_ARCHIVE_BYTES:
                    raise ToolkitError("Ukuran hasil ekstrak melebihi batas 500 MB.")
                out_fh.write(chunk)
    except ToolkitError:
        raise
    except (OSError, EOFError) as exc:
        raise ToolkitError(f"Gagal mengekstrak GZIP: {exc}") from exc
    return [target]


def extract_archive(
    root: Path | str, rel_path: str, dest_rel: str | None = None
) -> dict:
    base = _resolve_root(root)
    src = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    if not src.is_file():
        raise ToolkitError("Arsip bukan file.")
    lower = src.name.lower()
    if lower.endswith((".tar.gz", ".tgz", ".tar")):
        kind = "tar"
    elif lower.endswith(".zip"):
        kind = "zip"
    elif lower.endswith(".gz"):
        kind = "gz"
    else:
        raise ToolkitError(
            "Format arsip tidak didukung (.zip, .tar, .tar.gz, .tgz, .gz)."
        )

    created_dest = False
    if dest_rel is None:
        dest = _unique_extract_dir(src)
        _safe_path(base, _rel(base, dest), allow_root=False)
        try:
            dest.mkdir(parents=False, exist_ok=False)
            created_dest = True
        except OSError as exc:
            raise ToolkitError(f"Gagal membuat folder tujuan: {exc}") from exc
    else:
        dest = _safe_path(base, dest_rel, allow_root=False)
        if dest.exists() and not dest.is_dir():
            raise ToolkitError("Tujuan ekstrak bukan direktori.")
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolkitError(f"Gagal membuat folder tujuan: {exc}") from exc

    created_files: list[Path] = []
    try:
        if kind == "zip":
            extracted = _extract_zip(base, src, dest, created_files)
        elif kind == "tar":
            extracted = _extract_tar(base, src, dest, created_files)
        else:
            extracted = _extract_gz(base, src, dest, created_files)
    except Exception:
        for path in created_files:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        if created_dest:
            shutil.rmtree(dest, ignore_errors=True)
        raise

    rel_files = sorted({_rel(base, path) for path in extracted})
    return {"dest": _rel(base, dest), "files": rel_files}


def compress_archive(
    root: Path | str,
    paths: list[str],
    archive_name: str,
    fmt: str = "zip",
) -> dict:
    base = _resolve_root(root)
    if str(fmt).lower() != "zip":
        raise ToolkitError("Format arsip saat ini hanya mendukung zip.")
    if not isinstance(paths, list) or not paths:
        raise ToolkitError("Tidak ada path yang dipilih untuk dikompres.")
    if not isinstance(archive_name, str) or not archive_name.strip():
        raise ToolkitError("Nama arsip tidak valid.")
    raw_name = archive_name.strip()
    if "\x00" in raw_name or not raw_name.lower().endswith(".zip"):
        raise ToolkitError("Nama arsip harus berakhiran .zip.")

    targets = [
        _safe_path(base, rel, allow_root=False, must_exist=True) for rel in paths
    ]
    entries: list[tuple[Path, str]] = []
    seen: set[str] = set()

    for target in targets:
        if target.is_symlink() and target.is_dir():
            raise ToolkitError("Symlink direktori tidak didukung untuk kompresi.")
        if target.is_dir():
            for dirpath, dirnames, filenames in os.walk(target, followlinks=False):
                dirnames[:] = sorted(d for d in dirnames if not (Path(dirpath) / d).is_symlink())
                filenames.sort()
                for filename in filenames:
                    fp = Path(dirpath) / filename
                    if not _is_within(base, fp) or not fp.is_file():
                        continue
                    arc_parts = _archive_parts(_rel(base, fp))
                    if not arc_parts:
                        continue
                    arc = "/".join(arc_parts)
                    if arc not in seen:
                        seen.add(arc)
                        entries.append((fp, arc))
        elif target.is_file():
            arc_parts = _archive_parts(_rel(base, target))
            if not arc_parts:
                continue
            arc = "/".join(arc_parts)
            if arc not in seen:
                seen.add(arc)
                entries.append((target, arc))
        else:
            raise ToolkitError(f"'{_rel(base, target)}' bukan file atau folder.")

    if "/" in raw_name or "\\" in raw_name:
        archive_path = _safe_path(base, raw_name, allow_root=False)
        if archive_path.suffix.lower() != ".zip":
            raise ToolkitError("Nama arsip harus berakhiran .zip.")
        dest_dir = archive_path.parent
        filename = archive_path.name
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ToolkitError(f"Gagal membuat folder arsip: {exc}") from exc
    else:
        filename = _validate_name(raw_name)
        if Path(filename).suffix.lower() != ".zip":
            raise ToolkitError("Nama arsip harus berakhiran .zip.")
        dest_dir = targets[0].parent if targets else base
        if not _is_within(base, dest_dir):
            raise ToolkitError("Path arsip keluar dari folder kerja.")

    target_archive = _unique_path(dest_dir, filename)
    entries.sort(key=lambda item: item[1])
    try:
        with zipfile.ZipFile(
            target_archive, "w", zipfile.ZIP_DEFLATED, compresslevel=6
        ) as zf:
            for fp, arc in entries:
                zf.write(fp, arc)
    except (OSError, zipfile.BadZipFile) as exc:
        try:
            target_archive.unlink(missing_ok=True)
        except OSError:
            pass
        raise ToolkitError(f"Gagal membuat arsip ZIP: {exc}") from exc
    return {
        "path": _rel(base, target_archive),
        "size": int(target_archive.stat().st_size),
    }


# ---------------------------------------------------------------------------
# Search / duplicate / storage helpers


def search_files(root: Path | str, query: str, limit: int = 200) -> list[dict]:
    base = _resolve_root(root)
    if not isinstance(query, str) or not query.strip():
        raise ToolkitError("Kata kunci pencarian kosong.")
    needle = query.strip().casefold()
    try:
        cap = int(limit)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Limit pencarian tidak valid.") from exc
    cap = max(1, min(cap, 2000))
    results: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if _is_within(base, Path(dirpath) / d)
            and not (Path(dirpath) / d).is_symlink()
        )
        filenames.sort()
        current = Path(dirpath)
        for name in dirnames + filenames:
            path = current / name
            if not _is_within(base, path):
                continue
            try:
                st = path.stat()
                is_dir = path.is_dir()
            except OSError:
                continue
            if needle in name.casefold():
                results.append({
                    "path": _rel(base, path),
                    "name": name,
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                    "is_dir": is_dir,
                })
                if len(results) >= cap:
                    return results
    return results


def duplicate_files(
    root: Path | str,
    min_size: int = 1,
    limit_groups: int = 100,
) -> list[dict]:
    base = _resolve_root(root)
    try:
        min_sz = max(0, int(min_size))
        cap_groups = max(1, min(int(limit_groups), 1000))
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Parameter duplikat tidak valid.") from exc

    candidates: list[tuple[Path, int]] = []
    scanned = 0
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not (Path(dirpath) / d).is_symlink()
            and _is_within(base, Path(dirpath) / d)
        )
        for name in sorted(filenames):
            scanned += 1
            if scanned > MAX_DUPLICATE_SCAN:
                break
            path = Path(dirpath) / name
            if not _is_within(base, path):
                continue
            try:
                if not path.is_file():
                    continue
                size = path.stat().st_size
            except OSError:
                continue
            if size >= min_sz:
                candidates.append((path, size))
        if scanned > MAX_DUPLICATE_SCAN:
            break

    groups: dict[tuple[int, str], list[Path]] = {}
    for path, size in candidates:
        try:
            digest = hashlib.sha256()
            with path.open("rb") as fh:
                while True:
                    chunk = fh.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            key = (size, digest.hexdigest())
            groups.setdefault(key, []).append(path)
        except OSError:
            continue

    result: list[dict] = []
    for (size, digest), paths in sorted(
        groups.items(), key=lambda item: (-item[0][0], item[0][1])
    ):
        if len(paths) < 2:
            continue
        result.append({
            "size": int(size),
            "hash": digest,
            "files": [
                {
                    "path": _rel(base, p),
                    "name": p.name,
                    "size": int(size),
                }
                for p in sorted(paths, key=lambda x: _rel(base, x))
            ],
        })
        if len(result) >= cap_groups:
            break
    return result


def large_files(
    root: Path | str, min_mb: float = 10, limit: int = 50
) -> list[dict]:
    base = _resolve_root(root)
    try:
        threshold = max(0.0, float(min_mb)) * 1024 * 1024
        cap = max(1, min(int(limit), 1000))
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Parameter file besar tidak valid.") from exc
    found: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not (Path(dirpath) / d).is_symlink()
            and _is_within(base, Path(dirpath) / d)
        )
        for name in filenames:
            path = Path(dirpath) / name
            if not _is_within(base, path):
                continue
            try:
                if not path.is_file():
                    continue
                st = path.stat()
            except OSError:
                continue
            if st.st_size >= threshold:
                found.append({
                    "path": _rel(base, path),
                    "name": name,
                    "size": int(st.st_size),
                    "mtime": float(st.st_mtime),
                })
    found.sort(key=lambda item: item["size"], reverse=True)
    return found[:cap]


def file_path_for_download(root: Path | str, rel_path: str) -> Path:
    base = _resolve_root(root)
    target = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    if not target.is_file():
        raise ToolkitError("Path bukan file.")
    return target


def save_upload(
    root: Path | str, rel_dir: str, filename: str, data: bytes
) -> dict:
    base = _resolve_root(root)
    dest_dir = _safe_path(base, rel_dir or "", allow_root=True)
    if dest_dir.exists() and not dest_dir.is_dir():
        raise ToolkitError("Tujuan upload bukan direktori.")
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise ToolkitError("Data upload tidak valid.")
    payload = bytes(data)
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ToolkitError("Ukuran file upload melebihi 200 MB.")
    if not isinstance(filename, str):
        raise ToolkitError("Nama file tidak valid.")
    raw = filename.replace("\\", "/").split("/")[-1].strip()
    raw = re.sub(r"[\x00-\x1f\x7f]", "", raw)
    if not raw or raw in (".", ".."):
        raise ToolkitError("Nama file tidak valid.")
    raw = re.sub(r'[<>:"|?*]', "_", raw)
    if len(raw) > 180:
        suffix = Path(raw).suffix
        raw = Path(raw).stem[: 180 - len(suffix)] + suffix
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = _unique_path(dest_dir, raw)
        if not _is_within(base, target):
            raise ToolkitError("Path upload keluar dari folder kerja.")
        target.write_bytes(payload)
    except ToolkitError:
        raise
    except OSError as exc:
        raise ToolkitError(f"Gagal menyimpan file upload: {exc}") from exc
    return _entry(base, target)


# ---------------------------------------------------------------------------
# Media tools


def media_ops() -> list[str]:
    return list(MEDIA_OPS)


def _require_ffmpeg() -> str:
    binary = ffmpeg_path()
    if not binary:
        raise ToolkitError(
            "FFmpeg tidak tersedia. Pasang ffmpeg atau atur SCRAPIX_FFMPEG."
        )
    return binary


def _ffmpeg_run(args: list[str], cancel=None, timeout: float = 300) -> subprocess.CompletedProcess:
    binary = _require_ffmpeg()
    check_cancel(cancel)
    try:
        proc = run_process(
            [binary, "-y", "-hide_banner", "-loglevel", "error", *args],
            cancel=cancel,
            timeout=timeout,
        )
    except JobCancelled:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise ToolkitError(f"FFmpeg gagal dijalankan: {exc}") from exc
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines()
        message = lines[-1] if lines else f"kode {proc.returncode}"
        raise ToolkitError(f"FFmpeg gagal: {message[:260]}")
    return proc


def _ffmpeg_fallback(
    attempts: list[list[str]],
    target: Path,
    cancel=None,
) -> None:
    _require_ffmpeg()
    last_error: ToolkitError | None = None
    for args in attempts:
        check_cancel(cancel)
        try:
            _ffmpeg_run([*args, str(target)], cancel=cancel)
            if target.is_file() and target.stat().st_size > 0:
                return
            last_error = ToolkitError("FFmpeg tidak menghasilkan file output.")
        except JobCancelled:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except ToolkitError as exc:
            last_error = exc
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
    if last_error is not None:
        raise last_error
    raise ToolkitError("FFmpeg gagal membuat file output.")


def _flatten_rgb(im):
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _source_path(src: Path) -> Path:
    source = Path(src)
    if not source.exists():
        raise ToolkitError("File sumber tidak ditemukan.")
    if not source.is_file():
        raise ToolkitError("File sumber bukan file.")
    return source


def _image_compress(src: Path, outdir: Path, options: dict, cancel=None) -> list[Path]:
    from PIL import Image, ImageOps

    fmt = str(options.get("format", "jpg") or "jpg").lower()
    if fmt == "jpeg":
        fmt = "jpg"
    if fmt not in ("jpg", "png", "webp"):
        raise ToolkitError("Format gambar harus jpg, png, atau webp.")
    quality_raw = options.get("quality", 75)
    try:
        quality = int(quality_raw)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Kualitas gambar harus angka 1-100.") from exc
    if quality < 1 or quality > 100:
        raise ToolkitError("Kualitas gambar harus 1-100.")
    max_side: int | None = None
    if options.get("max_side") is not None:
        try:
            parsed = int(options["max_side"])
        except (TypeError, ValueError) as exc:
            raise ToolkitError("max_side harus berupa angka.") from exc
        if parsed > 0:
            max_side = parsed

    target = _unique_path(outdir, f"{src.stem}_compressed.{fmt}")
    check_cancel(cancel)
    try:
        with Image.open(src) as raw:
            raw.load()
            im = ImageOps.exif_transpose(raw)
            if max_side and max(im.size) > max_side:
                im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
            out = _flatten_rgb(im)
            if fmt == "jpg":
                out.save(target, format="JPEG", quality=quality, optimize=True)
            elif fmt == "png":
                out.save(target, format="PNG", optimize=True)
            else:
                try:
                    out.save(target, format="WEBP", quality=quality, optimize=True, method=4)
                except TypeError:
                    out.save(target, format="WEBP", quality=quality, method=4)
    except JobCancelled:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ToolkitError(f"Gagal mengompres gambar: {exc}") from exc
    check_cancel(cancel)
    return [target]


def _pdf_compress(src: Path, outdir: Path, cancel=None) -> list[Path]:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:
        raise ToolkitError("Library pypdf belum terpasang.") from exc

    try:
        reader = PdfReader(str(src))
    except Exception as exc:
        raise ToolkitError(f"Gagal membaca PDF: {exc}") from exc
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception as exc:
            raise ToolkitError("PDF terenkripsi tidak didukung.") from exc
        if not ok:
            raise ToolkitError("PDF terenkripsi tidak didukung.")

    target = _unique_path(outdir, f"{src.stem}_compressed.pdf")
    writer = PdfWriter()
    try:
        for page in reader.pages:
            check_cancel(cancel)
            try:
                page.compress_content_streams()
            except Exception:
                pass
            writer.add_page(page)
        check_cancel(cancel)
        with target.open("wb") as fh:
            writer.write(fh)
    except JobCancelled:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ToolkitError(f"Gagal mengompres PDF: {exc}") from exc
    finally:
        try:
            writer.close()
        except Exception:
            pass
    return [target]


def _strip_metadata_image(src: Path, outdir: Path, ext: str, cancel=None) -> list[Path]:
    from PIL import Image, ImageOps

    fmt_map = {
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".png": "PNG",
        ".webp": "WEBP",
        ".bmp": "BMP",
        ".gif": "GIF",
        ".tif": "TIFF",
        ".tiff": "TIFF",
    }
    fmt = fmt_map[ext]
    suffix = src.suffix.lower()
    target = _unique_path(outdir, f"{src.stem}_clean{suffix}")
    try:
        with Image.open(src) as raw:
            raw.load()
            im = ImageOps.exif_transpose(raw)
            if fmt == "JPEG":
                out = _flatten_rgb(im)
                out.save(target, format="JPEG", quality=90, optimize=True)
            elif fmt == "PNG":
                out = im.convert("RGBA") if im.mode == "P" else im.copy()
                out.save(target, format="PNG", optimize=True)
            elif fmt == "WEBP":
                out = im.convert("RGBA") if im.mode == "P" else im.copy()
                out.save(target, format="WEBP", quality=90, method=4)
            else:
                out = _flatten_rgb(im) if fmt == "BMP" else im.copy()
                out.save(target, format=fmt)
    except JobCancelled:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ToolkitError(f"Gagal menghapus metadata gambar: {exc}") from exc
    check_cancel(cancel)
    return [target]


def _strip_metadata_pdf(src: Path, outdir: Path, cancel=None) -> list[Path]:
    try:
        from pypdf import PdfReader, PdfWriter
    except ImportError as exc:
        raise ToolkitError("Library pypdf belum terpasang.") from exc
    try:
        reader = PdfReader(str(src))
    except Exception as exc:
        raise ToolkitError(f"Gagal membaca PDF: {exc}") from exc
    if reader.is_encrypted:
        try:
            ok = reader.decrypt("")
        except Exception as exc:
            raise ToolkitError("PDF terenkripsi tidak didukung.") from exc
        if not ok:
            raise ToolkitError("PDF terenkripsi tidak didukung.")
    target = _unique_path(outdir, f"{src.stem}_clean.pdf")
    writer = PdfWriter()
    try:
        writer.add_metadata({})
        for page in reader.pages:
            check_cancel(cancel)
            writer.add_page(page)
        with target.open("wb") as fh:
            writer.write(fh)
    except JobCancelled:
        target.unlink(missing_ok=True)
        raise
    except Exception as exc:
        target.unlink(missing_ok=True)
        raise ToolkitError(f"Gagal menghapus metadata PDF: {exc}") from exc
    finally:
        try:
            writer.close()
        except Exception:
            pass
    return [target]


def _strip_metadata_media(src: Path, outdir: Path, ext: str, cancel=None) -> list[Path]:
    if src.suffix.lower() not in (_MEDIA_AUDIO_EXTS | _MEDIA_VIDEO_EXTS):
        raise ToolkitError("Tipe file tidak didukung untuk menghapus metadata.")
    suffix = src.suffix.lower()
    target = _unique_path(outdir, f"{src.stem}_clean{suffix}")
    try:
        _ffmpeg_run(
            ["-i", str(src), "-map_metadata", "-1", "-c", "copy", str(target)],
            cancel=cancel,
        )
        if not target.is_file():
            raise ToolkitError("FFmpeg tidak menghasilkan file output.")
    except JobCancelled:
        target.unlink(missing_ok=True)
        raise
    except ToolkitError:
        target.unlink(missing_ok=True)
        raise
    return [target]


def _extract_audio(src: Path, outdir: Path, cancel=None) -> list[Path]:
    ext = src.suffix.lower()
    if ext not in (_MEDIA_AUDIO_EXTS | _MEDIA_VIDEO_EXTS):
        raise ToolkitError("Tipe file tidak didukung untuk ekstrak audio.")
    try:
        return _converter.convert("audio_mp3", [src], outdir, cancel=cancel)
    except JobCancelled:
        raise
    except _converter.ConversionError as exc:
        raise ToolkitError(str(exc)) from exc


def _video_gif(src: Path, outdir: Path, cancel=None) -> list[Path]:
    ext = src.suffix.lower()
    if ext not in _MEDIA_VIDEO_EXTS:
        raise ToolkitError("File video tidak didukung untuk konversi GIF.")
    try:
        return _converter.convert("video_gif", [src], outdir, cancel=cancel)
    except JobCancelled:
        raise
    except _converter.ConversionError as exc:
        raise ToolkitError(str(exc)) from exc


def _parse_seconds(value: Any, label: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ToolkitError(f"{label} harus berupa angka detik.") from exc
    if not math.isfinite(number) or number < 0:
        raise ToolkitError(f"{label} harus angka >= 0.")
    return number


def _trim_media(src: Path, outdir: Path, options: dict, cancel=None) -> list[Path]:
    start = _parse_seconds(options.get("start", 0), "Waktu mulai")
    if options.get("end") is None:
        raise ToolkitError("Waktu akhir wajib diisi.")
    end = _parse_seconds(options.get("end"), "Waktu akhir")
    if end <= start:
        raise ToolkitError("Waktu akhir harus lebih besar dari waktu mulai.")
    duration = end - start
    ext = src.suffix.lower()

    if ext in (_MEDIA_AUDIO_EXTS | _MEDIA_VIDEO_EXTS):
        pass
    else:
        raise ToolkitError("Tipe file tidak didukung untuk pemotongan.")

    if ext in _MEDIA_VIDEO_EXTS:
        target = _unique_path(outdir, f"{src.stem}_trim.mp4")
        base = ["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}"]
        attempts = [
            base + [
                "-c:v", "libx264", "-preset", "veryfast",
                "-c:a", "aac", "-movflags", "+faststart",
            ],
            base + [
                "-c:v", "mpeg4", "-q:v", "5",
                "-c:a", "aac", "-movflags", "+faststart",
            ],
        ]
    else:
        base = ["-ss", f"{start:.3f}", "-i", str(src), "-t", f"{duration:.3f}", "-vn"]
        if audio_output_codec() == "m4a":
            target = _unique_path(outdir, f"{src.stem}_trim.m4a")
            attempts = [
                base + ["-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"],
            ]
        else:
            target = _unique_path(outdir, f"{src.stem}_trim.mp3")
            attempts = [
                base + ["-c:a", "libmp3lame", "-q:a", "2"],
                base + ["-c:a", "mp3", "-q:a", "2"],
            ]
    _ffmpeg_fallback(attempts, target, cancel=cancel)
    check_cancel(cancel)
    return [target]


def _probe_duration(ffmpeg_bin: str, src: Path) -> float:
    try:
        proc = run_process(
            [ffmpeg_bin, "-hide_banner", "-i", str(src)],
            timeout=15,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    text = (proc.stderr or "") + "\n" + (proc.stdout or "")
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    if not match:
        return 0.0
    try:
        return (
            int(match.group(1)) * 3600
            + int(match.group(2)) * 60
            + float(match.group(3))
        )
    except ValueError:
        return 0.0


def _video_compress(src: Path, outdir: Path, options: dict, cancel=None) -> list[Path]:
    if src.suffix.lower() not in _MEDIA_VIDEO_EXTS:
        raise ToolkitError("Tipe file bukan video yang didukung.")
    binary = _require_ffmpeg()

    quality = options.get("quality")
    crf_value = options.get("crf")
    if crf_value is None and quality is not None:
        if isinstance(quality, str):
            crf_value = {
                "high": 23, "tinggi": 23,
                "medium": 28, "sedang": 28,
                "low": 32, "rendah": 32,
            }.get(quality.strip().lower())
            if crf_value is None:
                try:
                    crf_value = int(quality)
                except ValueError as exc:
                    raise ToolkitError("Nilai kualitas video tidak valid.") from exc
        else:
            crf_value = quality
    if crf_value is not None:
        try:
            crf = int(crf_value)
        except (TypeError, ValueError) as exc:
            raise ToolkitError("CRF video harus angka 0-51.") from exc
        if crf < 0 or crf > 51:
            raise ToolkitError("CRF video harus angka 0-51.")
    else:
        crf = 28

    target_mb = options.get("target_mb")
    video_bitrate_kbps: int | None = None
    if target_mb is not None:
        try:
            target_mb_value = float(target_mb)
        except (TypeError, ValueError) as exc:
            raise ToolkitError("target_mb harus berupa angka.") from exc
        if not math.isfinite(target_mb_value) or target_mb_value <= 0:
            raise ToolkitError("target_mb harus lebih besar dari 0.")
        duration = _probe_duration(binary, src)
        if duration > 0:
            total_kbps = target_mb_value * 8 * 1024 * 1024 / duration / 1000
            video_bitrate_kbps = max(100, int(total_kbps * 0.9))

    target = _unique_path(outdir, f"{src.stem}_compressed.mp4")
    scale = "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease"
    base = ["-i", str(src), "-vf", scale]
    audio = ["-c:a", "aac", "-b:a", "128k"]
    if video_bitrate_kbps is not None:
        vbr = video_bitrate_kbps
        video_attempts = [
            base + [
                "-c:v", "libx264", "-preset", "veryfast",
                "-b:v", f"{vbr}k", "-maxrate", f"{vbr}k",
                "-bufsize", f"{max(vbr * 2, 200)}k",
                *audio, "-movflags", "+faststart",
            ],
            base + [
                "-c:v", "mpeg4", "-q:v", "6", "-b:v", f"{vbr}k",
                *audio, "-movflags", "+faststart",
            ],
        ]
    else:
        video_attempts = [
            base + [
                "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf),
                *audio, "-movflags", "+faststart",
            ],
            base + [
                "-c:v", "mpeg4", "-q:v", "6",
                *audio, "-movflags", "+faststart",
            ],
        ]
    _ffmpeg_fallback(video_attempts, target, cancel=cancel)
    check_cancel(cancel)
    return [target]


def process_media(
    op: str,
    src: Path,
    outdir: Path,
    options: dict | None = None,
    cancel: Callable[[], bool] | None = None,
) -> list[Path]:
    if not isinstance(op, str) or op not in MEDIA_OPS:
        raise ToolkitError("Operasi media tidak dikenal.")
    source = _source_path(Path(src))
    target_dir = Path(outdir)
    opts = dict(options or {})
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolkitError(f"Gagal membuat folder output: {exc}") from exc
    check_cancel(cancel)

    if op == "image_compress":
        return _image_compress(source, target_dir, opts, cancel=cancel)
    if op == "pdf_compress":
        return _pdf_compress(source, target_dir, cancel=cancel)
    if op == "strip_metadata":
        ext = source.suffix.lower()
        if ext in IMAGE_EXTS:
            return _strip_metadata_image(source, target_dir, ext, cancel=cancel)
        if ext == ".pdf":
            return _strip_metadata_pdf(source, target_dir, cancel=cancel)
        return _strip_metadata_media(source, target_dir, ext, cancel=cancel)
    if op == "extract_audio":
        return _extract_audio(source, target_dir, cancel=cancel)
    if op == "video_gif":
        return _video_gif(source, target_dir, cancel=cancel)
    if op == "trim_media":
        return _trim_media(source, target_dir, opts, cancel=cancel)
    if op == "video_compress":
        return _video_compress(source, target_dir, opts, cancel=cancel)
    raise ToolkitError("Operasi media tidak dikenal.")


# ---------------------------------------------------------------------------
# Music / lyrics


def _find_lyrics_path(audio_path: Path) -> Path | None:
    wanted = f"{audio_path.stem}.lrc".casefold()
    parent = audio_path.parent
    try:
        siblings = sorted(parent.iterdir(), key=lambda p: p.name.casefold())
    except OSError:
        return None
    for sibling in siblings:
        if sibling.name.casefold() == wanted:
            try:
                if sibling.is_file() and sibling.resolve().parent == parent.resolve():
                    return sibling
            except OSError:
                continue
    return None


def _first_tag_value(tags: Any, key: str) -> str:
    if not tags:
        return ""
    try:
        value = tags.get(key)
    except Exception:
        return ""
    if isinstance(value, (list, tuple)):
        value = value[0] if value else ""
    if value is None:
        return ""
    try:
        return str(value).strip()
    except Exception:
        return ""


def _read_music_metadata(path: Path) -> dict:
    meta: dict[str, Any] = {"title": "", "artist": "", "album": "", "duration": 0.0}
    try:
        import mutagen
    except Exception:
        return meta
    try:
        audio = mutagen.File(str(path), easy=True)
    except Exception:
        return meta
    if audio is None:
        return meta
    tags = getattr(audio, "tags", None)
    meta["title"] = _first_tag_value(tags, "title")
    meta["artist"] = _first_tag_value(tags, "artist")
    meta["album"] = _first_tag_value(tags, "album")
    info = getattr(audio, "info", None)
    try:
        duration = float(getattr(info, "length", 0) or 0)
    except (TypeError, ValueError):
        duration = 0.0
    if math.isfinite(duration) and duration > 0:
        meta["duration"] = duration
    return meta


def _bounded_cover(data: Any, mime: Any) -> tuple[bytes | None, str | None]:
    if data is None:
        return None, None
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return None, None
    payload = bytes(data)
    if not payload or len(payload) > MAX_ART_BYTES:
        return None, None
    mime_text = str(mime).strip() if mime is not None else ""
    return payload, mime_text or "image/jpeg"


def _cover_id3(path: Path) -> tuple[bytes | None, str | None]:
    from mutagen.id3 import ID3

    tags = ID3(str(path))
    for frame in tags.values():
        if not getattr(frame, "FrameID", "").startswith("APIC"):
            continue
        cover = _bounded_cover(
            getattr(frame, "data", None), getattr(frame, "mime", None)
        )
        if cover[0] is not None:
            return cover
    return None, None


def _cover_flac(path: Path) -> tuple[bytes | None, str | None]:
    from mutagen.flac import FLAC

    audio = FLAC(str(path))
    for picture in getattr(audio, "pictures", None) or []:
        cover = _bounded_cover(
            getattr(picture, "data", None), getattr(picture, "mime", None)
        )
        if cover[0] is not None:
            return cover
    return None, None


def _cover_mp4(path: Path) -> tuple[bytes | None, str | None]:
    from mutagen.mp4 import MP4, MP4Cover

    audio = MP4(str(path))
    tags = getattr(audio, "tags", None) or {}
    try:
        covers = tags.get("covr") or []
    except Exception:
        covers = []
    for cover_item in covers:
        if isinstance(cover_item, (bytes, bytearray, memoryview)):
            data: Any = bytes(cover_item)
        else:
            data = getattr(cover_item, "value", None)
        image_format = getattr(cover_item, "imageformat", None)
        mime = "image/png" if image_format == MP4Cover.FORMAT_PNG else "image/jpeg"
        cover = _bounded_cover(data, mime)
        if cover[0] is not None:
            return cover
    return None, None


def _cover_ogg(path: Path, suffix: str) -> tuple[bytes | None, str | None]:
    from mutagen.flac import Picture

    if suffix == ".opus":
        from mutagen.oggopus import OggOpus

        audio = OggOpus(str(path))
    else:
        from mutagen.oggvorbis import OggVorbis

        audio = OggVorbis(str(path))
    tags = getattr(audio, "tags", None)
    if not tags:
        return None, None
    try:
        raw_values = tags.get("metadata_block_picture") or []
    except Exception:
        return None, None
    if isinstance(raw_values, (str, bytes)):
        raw_values = [raw_values]
    for raw in raw_values:
        try:
            payload = raw.encode("ascii") if isinstance(raw, str) else raw
            if not isinstance(payload, (bytes, bytearray)):
                continue
            blob = base64.b64decode(payload)
            picture = Picture(blob)
            cover = _bounded_cover(
                getattr(picture, "data", None), getattr(picture, "mime", None)
            )
            if cover[0] is not None:
                return cover
        except Exception:
            continue
    return None, None


def _read_cover_bytes(file: Path | str) -> tuple[bytes | None, str | None]:
    path = Path(file)
    suffix = path.suffix.lower()
    try:
        if suffix == ".mp3":
            return _cover_id3(path)
        if suffix == ".flac":
            return _cover_flac(path)
        if suffix == ".m4a":
            return _cover_mp4(path)
        if suffix in (".ogg", ".opus"):
            return _cover_ogg(path, suffix)
    except Exception:
        return None, None
    return None, None


def music_list(root: Path | str) -> list[dict]:
    base = _resolve_root(root)
    tracks: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        dirnames[:] = sorted(
            d for d in dirnames
            if not (Path(dirpath) / d).is_symlink()
            and _is_within(base, Path(dirpath) / d)
        )
        current = Path(dirpath)
        for name in sorted(filenames):
            if len(tracks) >= MAX_MUSIC_FILES:
                break
            path = current / name
            if path.suffix.lower() not in AUDIO_EXTS:
                continue
            if not _is_within(base, path):
                continue
            try:
                if not path.is_file():
                    continue
                st = path.stat()
            except OSError:
                continue
            stem = path.stem
            if " - " in stem:
                stem_artist, stem_title = stem.split(" - ", 1)
                stem_artist = stem_artist.strip()
                stem_title = stem_title.strip() or stem.strip()
            else:
                stem_artist = ""
                stem_title = stem.strip() or stem
            meta = _read_music_metadata(path)
            art_data, _ = _read_cover_bytes(path)
            title = meta["title"] or stem_title
            artist = meta["artist"] or stem_artist
            rel = _rel(base, path)
            tracks.append({
                "path": rel,
                "name": path.name,
                "title": title,
                "artist": artist,
                "album": meta["album"],
                "duration": meta["duration"],
                "has_art": art_data is not None,
                "size": int(st.st_size),
                "url_path": quote(rel, safe="/"),
                "ext": path.suffix.lower().lstrip("."),
                "has_lyrics": _find_lyrics_path(path) is not None,
            })
        if len(tracks) >= MAX_MUSIC_FILES:
            break
    tracks.sort(key=lambda item: item["path"].casefold())
    return tracks


def music_art(root: Path | str, rel_path: str) -> tuple[bytes, str]:
    base = _resolve_root(root)
    media = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    if not media.is_file():
        raise ToolkitError("File musik bukan file.")
    if media.suffix.lower() not in AUDIO_EXTS:
        raise ToolkitError("File bukan file audio.")
    art_bytes, mime = _read_cover_bytes(media)
    if not art_bytes:
        raise ToolkitError("Cover tidak ditemukan.")
    return art_bytes, mime or "image/jpeg"


def music_lyrics(root: Path | str, rel_path: str) -> str:
    base = _resolve_root(root)
    media = _safe_path(base, rel_path, allow_root=False, must_exist=True)
    if not media.is_file():
        raise ToolkitError("File musik bukan file.")
    lyrics = _find_lyrics_path(media)
    if lyrics is None:
        raise ToolkitError("Lirik (.lrc) tidak ditemukan.")
    if not _is_within(base, lyrics):
        raise ToolkitError("Path lirik di luar folder kerja.")
    try:
        with lyrics.open("rb") as fh:
            data = fh.read(MAX_LYRICS_BYTES)
    except OSError as exc:
        raise ToolkitError(f"Gagal membaca lirik: {exc}") from exc
    return data.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Network tools


def _validate_host(host: str) -> str:
    if not isinstance(host, str):
        raise ToolkitError("Host tidak valid.")
    value = host.strip()
    if not value:
        raise ToolkitError("Host tidak boleh kosong.")
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    if len(value) > 253 or value.startswith("-"):
        raise ToolkitError("Host tidak valid.")
    if not re.fullmatch(r"[A-Za-z0-9_.:\-]+", value):
        raise ToolkitError("Host mengandung karakter tidak valid.")
    return value


def ping_host(host: str, count: int = 3) -> dict:
    target = _validate_host(host)
    try:
        count_value = int(count)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Jumlah ping harus angka 1-10.") from exc
    if count_value < 1 or count_value > 10:
        raise ToolkitError("Jumlah ping harus angka 1-10.")

    ping_bin: str | None = None
    android_ping = "/system/bin/ping"
    if os.path.isfile(android_ping) and os.access(android_ping, os.X_OK):
        ping_bin = android_ping
    else:
        ping_bin = shutil.which("ping")

    if ping_bin:
        try:
            proc = subprocess.run(
                [ping_bin, "-c", str(count_value), "-W", "2", target],
                capture_output=True,
                text=True,
                timeout=15,
            )
            output = ((proc.stdout or "") + (proc.stderr or "")).strip()
            return {
                "host": target,
                "reachable": proc.returncode == 0,
                "output": output[:4000],
            }
        except subprocess.TimeoutExpired:
            return {"host": target, "reachable": False, "output": "timeout"}
        except OSError:
            pass

    last_error = "ping tidak tersedia"
    for port in (80, 443):
        try:
            with socket.create_connection((target, port), timeout=2):
                return {
                    "host": target,
                    "reachable": True,
                    "output": f"socket fallback: terhubung ke port {port}",
                }
        except OSError as exc:
            last_error = str(exc)
    return {
        "host": target,
        "reachable": False,
        "output": f"socket fallback gagal: {last_error}",
    }


def check_port(host: str, port: int, timeout: float = 3.0) -> dict:
    target = _validate_host(host)
    try:
        port_value = int(port)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Port harus angka 1-65535.") from exc
    if port_value < 1 or port_value > 65535:
        raise ToolkitError("Port harus angka 1-65535.")
    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Timeout tidak valid.") from exc
    if not math.isfinite(timeout_value) or timeout_value <= 0:
        raise ToolkitError("Timeout tidak valid.")
    timeout_value = min(timeout_value, 60.0)
    started = time.monotonic()
    try:
        with socket.create_connection((target, port_value), timeout=timeout_value):
            elapsed = (time.monotonic() - started) * 1000
            return {
                "host": target,
                "port": port_value,
                "open": True,
                "latency_ms": round(elapsed, 2),
            }
    except OSError as exc:
        return {
            "host": target,
            "port": port_value,
            "open": False,
            "error": str(exc),
        }


def wake_on_lan(mac: str) -> dict:
    if not isinstance(mac, str):
        raise ToolkitError("Alamat MAC tidak valid.")
    raw = mac.strip()
    parts = re.split(r"[:.\- ]+", raw)
    if len(parts) == 6 and all(re.fullmatch(r"[0-9A-Fa-f]{2}", p) for p in parts):
        hex_mac = "".join(parts)
    elif len(parts) == 3 and all(re.fullmatch(r"[0-9A-Fa-f]{4}", p) for p in parts):
        hex_mac = "".join(parts)
    elif re.fullmatch(r"[0-9A-Fa-f]{12}", raw):
        hex_mac = raw
    else:
        raise ToolkitError("Alamat MAC tidak valid (contoh AA:BB:CC:DD:EE:FF).")
    mac_bytes = bytes.fromhex(hex_mac)
    normalized = ":".join(f"{b:02X}" for b in mac_bytes)
    packet = b"\xff" * 6 + mac_bytes * 16
    sent = False
    errors: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for port in (9, 7):
                try:
                    sock.sendto(packet, ("255.255.255.255", port))
                    sent = True
                except OSError as exc:
                    errors.append(str(exc))
    except OSError as exc:
        raise ToolkitError(f"Gagal mengirim Wake-on-LAN: {exc}") from exc
    if not sent:
        detail = errors[-1] if errors else "tidak diketahui"
        raise ToolkitError(f"Gagal mengirim Wake-on-LAN: {detail}")
    return {"mac": normalized, "sent": True}


def http_test(
    url: str,
    method: str = "GET",
    headers: dict | None = None,
    body: Any = None,
) -> dict:
    if not isinstance(url, str):
        raise ToolkitError("URL tidak valid.")
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        raise ToolkitError("URL harus menggunakan http atau https yang valid.")
    verb = str(method or "GET").upper()
    if verb not in ("GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"):
        raise ToolkitError("Method HTTP tidak didukung.")
    if headers is None:
        header_dict: dict[str, str] = {}
    elif isinstance(headers, dict):
        header_dict = {str(k): str(v) for k, v in headers.items()}
    else:
        raise ToolkitError("Header harus berupa objek JSON.")

    try:
        import requests
    except ImportError as exc:
        raise ToolkitError("Library requests belum terpasang.") from exc

    started = time.monotonic()
    try:
        response = requests.request(
            verb,
            clean_url,
            headers=header_dict or None,
            data=body if body is not None else None,
            timeout=15,
            stream=True,
        )
        try:
            chunks: list[bytes] = []
            total = 0
            if verb != "HEAD":
                for chunk in response.iter_content(chunk_size=8192):
                    if not chunk:
                        continue
                    remaining = MAX_HTTP_PREVIEW - total
                    if remaining <= 0:
                        break
                    piece = chunk[:remaining]
                    chunks.append(piece)
                    total += len(piece)
                    if len(chunk) > remaining or total >= MAX_HTTP_PREVIEW:
                        break
            raw = b"".join(chunks)
            encoding = getattr(response, "encoding", None) or "utf-8"
            try:
                text = raw.decode(encoding, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
            elapsed = int(round((time.monotonic() - started) * 1000))
            return {
                "status": int(response.status_code),
                "headers": dict(response.headers),
                "body": text,
                "elapsed_ms": elapsed,
                "url": getattr(response, "url", None) or clean_url,
            }
        finally:
            close = getattr(response, "close", None)
            if close is not None:
                close()
    except requests.RequestException as exc:
        raise ToolkitError(f"Permintaan HTTP gagal: {exc}") from exc
    except ToolkitError:
        raise
    except Exception as exc:
        raise ToolkitError(f"Permintaan HTTP gagal: {exc}") from exc


def _validate_dns_host(host: str, record_type: str) -> str:
    if not isinstance(host, str):
        raise ToolkitError("Host tidak valid.")
    value = host.strip()
    if not value:
        raise ToolkitError("Host tidak boleh kosong.")
    if len(value) > 253:
        raise ToolkitError("Host terlalu panjang (maksimal 253 karakter).")
    if any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ToolkitError("Host mengandung spasi atau karakter kontrol.")
    ip_text = value[:-1] if value.endswith(".") else value
    try:
        ipaddress.ip_address(ip_text)
    except ValueError:
        pattern = (
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*\.?"
        )
        if not re.fullmatch(pattern, value):
            raise ToolkitError(
                "Host tidak valid (gunakan nama domain atau alamat IP)."
            )
    else:
        if record_type not in ("A", "AAAA"):
            raise ToolkitError("Alamat IP hanya didukung untuk record A/AAAA.")
    return value


def _dns_socket_fallback(host: str, record_type: str, reason: Exception) -> dict:
    family = socket.AF_INET if record_type == "A" else socket.AF_INET6
    try:
        infos = socket.getaddrinfo(host, None, family)
    except OSError as exc:
        raise ToolkitError(f"DNS lookup gagal: {exc}") from exc
    addresses = sorted({
        str(info[4][0])
        for info in infos
        if isinstance(info, (tuple, list))
        and len(info) > 4
        and isinstance(info[4], (tuple, list))
        and info[4]
    })
    if not addresses:
        raise ToolkitError(f"DNS lookup gagal: {reason}")
    return {
        "host": host,
        "type": record_type,
        "records": addresses,
        "source": "socket",
    }


def dns_lookup(host: str, record_type: str = "A") -> dict:
    rtype = str(record_type or "A").strip().upper()
    if rtype not in ("A", "AAAA", "MX", "TXT", "NS", "CNAME"):
        raise ToolkitError("Tipe record DNS harus A, AAAA, MX, TXT, NS, atau CNAME.")
    target = _validate_dns_host(host, rtype)
    try:
        import requests
    except ImportError as exc:
        raise ToolkitError("Library requests belum terpasang.") from exc

    try:
        response = requests.get(
            "https://cloudflare-dns.com/dns-query",
            params={"name": target, "type": rtype},
            headers={"Accept": "application/dns-json"},
            timeout=8,
        )
        status_code = int(getattr(response, "status_code", 200))
        if status_code >= 400:
            raise OSError(f"HTTP {status_code}")
        raise_for_status = getattr(response, "raise_for_status", None)
        if callable(raise_for_status):
            raise_for_status()
        payload = response.json()
    except (requests.RequestException, OSError, ValueError) as exc:
        if rtype in ("A", "AAAA"):
            return _dns_socket_fallback(target, rtype, exc)
        raise ToolkitError(f"DNS lookup gagal: {exc}") from exc

    if not isinstance(payload, dict):
        raise ToolkitError("Respon DNS tidak valid.")
    dns_status = payload.get("Status", 0)
    try:
        dns_status = int(dns_status)
    except (TypeError, ValueError):
        dns_status = -1
    if dns_status != 0:
        if dns_status == 3:
            raise ToolkitError("Domain tidak ditemukan.")
        raise ToolkitError(f"DNS lookup gagal (status {dns_status}).")
    records: list[str] = []
    answers = payload.get("Answer")
    if isinstance(answers, list):
        for answer in answers:
            if not isinstance(answer, dict):
                continue
            data = answer.get("data")
            if data is None:
                continue
            text = str(data)
            if (
                rtype == "TXT"
                and len(text) >= 2
                and text.startswith('"')
                and text.endswith('"')
            ):
                text = text[1:-1]
            records.append(text)
    return {
        "host": target,
        "type": rtype,
        "records": records,
        "source": "doh",
    }


_CERT_NAME_LABELS = {
    "commonName": "CN",
    "organizationName": "O",
    "organizationalUnitName": "OU",
    "countryName": "C",
    "stateOrProvinceName": "ST",
    "localityName": "L",
    "serialNumber": "SERIALNUMBER",
    "emailAddress": "emailAddress",
    "domainComponent": "DC",
}


def _format_cert_name(name: Any) -> str:
    if not name:
        return ""
    parts: list[str] = []
    for rdn in name:
        if not isinstance(rdn, (tuple, list)):
            continue
        for attr in rdn:
            if not isinstance(attr, (tuple, list)) or len(attr) < 2:
                continue
            key = str(attr[0])
            value = str(attr[1])
            parts.append(f"{_CERT_NAME_LABELS.get(key, key)}={value}")
    return ", ".join(parts)


def tls_inspect(
    url_or_host: str,
    port: int | None = None,
    timeout: float = 6.0,
) -> dict:
    if not isinstance(url_or_host, str):
        raise ToolkitError("Host atau URL tidak valid.")
    raw = url_or_host.strip()
    if not raw:
        raise ToolkitError("Host atau URL tidak boleh kosong.")
    if "://" in raw:
        scheme = raw.split("://", 1)[0].strip().lower()
        if scheme != "https":
            raise ToolkitError("Gunakan https:// atau host saja.")
    else:
        raw = "https://" + raw

    try:
        parsed = urlparse(raw)
        parsed_host = parsed.hostname
    except ValueError as exc:
        raise ToolkitError("URL tidak valid.") from exc
    host = _validate_host(parsed_host or "")

    port_value: int
    if port is not None and port != "":
        try:
            port_value = int(port)
        except (TypeError, ValueError) as exc:
            raise ToolkitError("Port harus angka 1-65535.") from exc
        if isinstance(port, bool) or port_value < 1 or port_value > 65535:
            raise ToolkitError("Port harus angka 1-65535.")
    else:
        try:
            parsed_port = parsed.port
        except ValueError as exc:
            raise ToolkitError("Port harus angka 1-65535.") from exc
        port_value = 443 if parsed_port is None else int(parsed_port)
        if port_value < 1 or port_value > 65535:
            raise ToolkitError("Port harus angka 1-65535.")

    try:
        timeout_value = float(timeout)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Timeout tidak valid.") from exc
    if not math.isfinite(timeout_value) or timeout_value <= 0:
        raise ToolkitError("Timeout tidak valid.")
    timeout_value = min(timeout_value, 15.0)

    raw_sock = None
    tls_sock = None
    try:
        raw_sock = socket.create_connection(
            (host, port_value), timeout=timeout_value
        )
        context = ssl.create_default_context()
        tls_sock = context.wrap_socket(raw_sock, server_hostname=host)
        raw_sock = None
        cert = tls_sock.getpeercert() or {}
        if not isinstance(cert, dict):
            raise ToolkitError("Sertifikat TLS tidak valid.")
        subject = _format_cert_name(cert.get("subject"))
        issuer = _format_cert_name(cert.get("issuer"))
        try:
            not_before_ts = ssl.cert_time_to_seconds(cert["notBefore"])
            not_after_ts = ssl.cert_time_to_seconds(cert["notAfter"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ToolkitError("Tanggal sertifikat TLS tidak valid.") from exc
        valid_from = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(not_before_ts))
        valid_to = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(not_after_ts))
        days_left = int(math.floor((not_after_ts - time.time()) / 86400))
        san: list[str] = []
        for entry in cert.get("subjectAltName") or ():
            if (
                isinstance(entry, (tuple, list))
                and len(entry) >= 2
                and str(entry[0]) == "DNS"
            ):
                name = str(entry[1])
                if name and name not in san:
                    san.append(name)
        protocol = tls_sock.version() or ""
        cipher_info = tls_sock.cipher()
        cipher = str(cipher_info[0]) if cipher_info else ""
        return {
            "host": host,
            "port": port_value,
            "subject": subject,
            "issuer": issuer,
            "valid_from": valid_from,
            "valid_to": valid_to,
            "days_left": days_left,
            "san": san,
            "protocol": protocol,
            "cipher": cipher,
        }
    except ToolkitError:
        raise
    except (OSError, ssl.SSLError, ValueError) as exc:
        raise ToolkitError(f"Gagal memeriksa TLS: {exc}") from exc
    finally:
        if tls_sock is not None:
            try:
                tls_sock.close()
            except OSError:
                pass
        elif raw_sock is not None:
            try:
                raw_sock.close()
            except OSError:
                pass


# ---------------------------------------------------------------------------
# Text utilities


def hash_text(text: str, algo: str = "sha256") -> dict:
    name = str(algo or "sha256").lower()
    if name not in ("md5", "sha1", "sha256", "sha512"):
        raise ToolkitError("Algoritma hash harus md5, sha1, sha256, atau sha512.")
    if isinstance(text, str):
        data = text.encode("utf-8")
    elif isinstance(text, (bytes, bytearray)):
        data = bytes(text)
    else:
        raise ToolkitError("Teks hash tidak valid.")
    digest = hashlib.new(name, data)
    return {
        "algo": name,
        "hex": digest.hexdigest(),
        "bits": digest.digest_size * 8,
    }


def base64_transform(text: str, mode: str = "encode") -> dict:
    if not isinstance(text, str):
        raise ToolkitError("Teks Base64 tidak valid.")
    action = str(mode or "encode").lower()
    if action == "encode":
        output = base64.b64encode(text.encode("utf-8")).decode("ascii")
        return {"mode": action, "output": output}
    if action == "decode":
        compact = re.sub(r"\s+", "", text)
        try:
            raw = base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ToolkitError("Teks Base64 tidak valid.") from exc
        return {"mode": action, "output": raw.decode("utf-8", errors="replace")}
    raise ToolkitError("Mode Base64 harus encode atau decode.")


def json_tool(text: str, mode: str = "format") -> dict:
    if not isinstance(text, str):
        raise ToolkitError("Teks JSON tidak valid.")
    action = str(mode or "format").lower()
    if action not in ("format", "minify", "validate"):
        raise ToolkitError("Mode JSON harus format, minify, atau validate.")
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, ValueError, TypeError) as exc:
        return {"valid": False, "output": "", "error": str(exc)}
    if action == "format":
        output = json.dumps(data, indent=2, ensure_ascii=False)
    elif action == "minify":
        output = json.dumps(data, separators=(",", ":"), ensure_ascii=False)
    else:
        output = text
    return {"valid": True, "output": output}


def qr_data_url(text: str, size: int = 320) -> str:
    try:
        import qrcode
    except ImportError as exc:
        raise ToolkitError("Library qrcode belum terpasang.") from exc
    from PIL import Image

    if not isinstance(text, str) or not text:
        raise ToolkitError("Teks QR tidak boleh kosong.")
    try:
        size_value = int(size)
    except (TypeError, ValueError) as exc:
        raise ToolkitError("Ukuran QR tidak valid.") from exc
    if size_value < 64 or size_value > 2048:
        raise ToolkitError("Ukuran QR harus 64-2048 piksel.")
    try:
        qr = qrcode.QRCode(
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=10,
            border=2,
        )
        qr.add_data(text)
        qr.make(fit=True)
        image = qr.make_image(fill_color="black", back_color="white")
        pil_image = image.get_image() if hasattr(image, "get_image") else image
        pil_image = pil_image.convert("RGB").resize(
            (size_value, size_value), Image.Resampling.NEAREST
        )
        buffer = io.BytesIO()
        pil_image.save(buffer, format="PNG")
        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception as exc:
        raise ToolkitError(f"Gagal membuat QR: {exc}") from exc
    return f"data:image/png;base64,{encoded}"


__all__ = [
    "ToolkitError",
    "AUDIO_EXTS",
    "IMAGE_EXTS",
    "VIDEO_EXTS",
    "media_ops",
    "list_dir",
    "mkdir",
    "rename",
    "delete_paths",
    "write_text_file",
    "read_text_file",
    "extract_archive",
    "compress_archive",
    "search_files",
    "duplicate_files",
    "large_files",
    "file_path_for_download",
    "save_upload",
    "process_media",
    "music_list",
    "music_art",
    "music_lyrics",
    "ping_host",
    "check_port",
    "wake_on_lan",
    "http_test",
    "dns_lookup",
    "tls_inspect",
    "hash_text",
    "base64_transform",
    "json_tool",
    "qr_data_url",
]
