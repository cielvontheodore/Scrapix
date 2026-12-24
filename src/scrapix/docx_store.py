from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .docx_edit import DocxEditError, MAX_DOCX_BYTES, docx_stats

MAX_DOCX_ENTRIES = 500
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class DocxStoreError(Exception):
    """User-facing error for the local DOCX library."""


def _public(entry: dict) -> dict:
    return {
        "id": str(entry.get("id", "")),
        "name": str(entry.get("name", "document.docx")),
        "size": int(entry.get("size", 0) or 0),
        "paragraphs": int(entry.get("paragraphs", 0) or 0),
        "tables": int(entry.get("tables", 0) or 0),
        "added_at": int(entry.get("added_at", 0) or 0),
        "updated_at": int(entry.get("updated_at", 0) or 0),
    }


def _clean_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "document.docx"
    if not cleaned.lower().endswith(".docx"):
        cleaned += ".docx"
    if len(cleaned) > 160:
        cleaned = cleaned[:155].rstrip(" .") + ".docx"
    return cleaned


def _write_bytes(path: Path, data: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        os.chmod(path, mode)
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


class DocxStore:
    """Local DOCX library stored as files + a JSON index (no external uploads)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.files_dir = self.root / "files"
        self.index_path = self.root / "index.json"
        self._lock = threading.RLock()

    def _read_index(self) -> list[dict]:
        try:
            data = json.loads(self.index_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        return [entry for entry in data if isinstance(entry, dict) and entry.get("id")]

    def _write_index(self, entries: list[dict]) -> None:
        payload = json.dumps(entries, ensure_ascii=False, indent=2).encode("utf-8")
        _write_bytes(self.index_path, payload)

    def list(self) -> list[dict]:
        with self._lock:
            entries = self._read_index()
        return [_public(entry) for entry in entries]

    def get(self, entry_id: str) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return None
        with self._lock:
            entry = next((e for e in self._read_index() if e.get("id") == entry_id), None)
        return _public(entry) if entry else None

    def import_bytes(self, name: str, data: bytes) -> dict:
        if not isinstance(data, (bytes, bytearray)):
            raise DocxStoreError("Data DOCX tidak valid")
        data = bytes(data)
        if not data:
            raise DocxStoreError("File kosong")
        if len(data) > MAX_DOCX_BYTES:
            raise DocxStoreError("File terlalu besar (maks 200 MB)")
        try:
            paragraphs, tables = docx_stats(data)
        except DocxEditError as exc:
            raise DocxStoreError(str(exc)) from exc
        with self._lock:
            entries = self._read_index()
            entry_id = uuid.uuid4().hex
            target = self.files_dir / f"{entry_id}.docx"
            _write_bytes(target, data)
            now = int(time.time())
            entry = {
                "id": entry_id,
                "name": _clean_name(name),
                "size": len(data),
                "paragraphs": paragraphs,
                "tables": tables,
                "added_at": now,
                "updated_at": now,
            }
            entries.insert(0, entry)
            if len(entries) > MAX_DOCX_ENTRIES:
                for old in entries[MAX_DOCX_ENTRIES:]:
                    try:
                        (self.files_dir / f"{old.get('id')}.docx").unlink()
                    except OSError:
                        pass
                entries = entries[:MAX_DOCX_ENTRIES]
            try:
                self._write_index(entries)
            except OSError:
                try:
                    target.unlink()
                except OSError:
                    pass
                raise DocxStoreError("Gagal menyimpan daftar DOCX")
            return _public(entry)

    def file_path(self, entry_id: str) -> Path | None:
        entry = self.get(entry_id)
        if entry is None:
            return None
        path = self.files_dir / f"{entry['id']}.docx"
        return path if path.is_file() else None

    def replace_bytes(self, entry_id: str, data: bytes, name: str | None = None) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")) or not isinstance(data, (bytes, bytearray)):
            return None
        data = bytes(data)
        if not data or len(data) > MAX_DOCX_BYTES:
            raise DocxStoreError("File DOCX hasil edit terlalu besar (maks 200 MB)")
        try:
            paragraphs, tables = docx_stats(data)
        except DocxEditError as exc:
            raise DocxStoreError(str(exc)) from exc
        with self._lock:
            entries = self._read_index()
            entry = next((e for e in entries if e.get("id") == entry_id), None)
            if entry is None:
                return None
            target = self.files_dir / f"{entry_id}.docx"
            _write_bytes(target, data)
            entry["size"] = len(data)
            entry["paragraphs"] = paragraphs
            entry["tables"] = tables
            entry["updated_at"] = int(time.time())
            if name:
                entry["name"] = _clean_name(name)
            try:
                self._write_index(entries)
            except OSError:
                raise DocxStoreError("Gagal menyimpan daftar DOCX") from None
            return _public(entry)

    def delete(self, entry_id: str) -> bool:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return False
        with self._lock:
            entries = self._read_index()
            kept = [e for e in entries if e.get("id") != entry_id]
            if len(kept) == len(entries):
                return False
            self._write_index(kept)
        try:
            (self.files_dir / f"{entry_id}.docx").unlink()
        except OSError:
            pass
        return True

    def clear_all(self) -> int:
        with self._lock:
            entries = self._read_index()
            for entry in entries:
                entry_id = entry.get("id")
                if not isinstance(entry_id, str) or not _ID_RE.fullmatch(entry_id):
                    continue
                try:
                    (self.files_dir / f"{entry_id}.docx").unlink()
                except OSError:
                    pass
            self._write_index([])
        return len(entries)
