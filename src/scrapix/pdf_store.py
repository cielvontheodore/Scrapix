from __future__ import annotations

import base64
import io
import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

MAX_PDF_BYTES = 200 * 1024 * 1024
MAX_THUMB_BYTES = 512 * 1024
_ID_RE = re.compile(r"^[0-9a-f]{32}$")


class PdfStoreError(Exception):
    """User-facing error for the local PDF library."""


def _public(entry: dict) -> dict:
    return {
        "id": str(entry.get("id", "")),
        "name": str(entry.get("name", "document.pdf")),
        "size": int(entry.get("size", 0) or 0),
        "pages": int(entry.get("pages", 0) or 0),
        "added_at": int(entry.get("added_at", 0) or 0),
        "has_thumb": bool(entry.get("thumb_at")),
        "thumb_at": int(entry.get("thumb_at", 0) or 0),
        "last_viewed_at": int(entry.get("last_viewed_at", 0) or 0),
        "last_page": int(entry.get("last_page", 1) or 1),
        "has_edits": bool(entry.get("has_edits", False)),
    }


def _clean_name(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", str(name or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "document.pdf"
    if not cleaned.lower().endswith(".pdf"):
        cleaned += ".pdf"
    if len(cleaned) > 160:
        cleaned = cleaned[:155].rstrip(" .") + ".pdf"
    return cleaned


def _page_count(data: bytes) -> int:
    try:
        from pypdf import PdfReader

        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        return 0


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


class PdfStore:
    """Local PDF library stored as files + a JSON index (no external uploads)."""

    def __init__(self, root: Path, inbox: Path):
        self.root = Path(root)
        self.inbox = Path(inbox)
        self.files_dir = self.root / "files"
        self.thumbs_dir = self.root / "thumbs"
        self.annotations_dir = self.root / "annotations"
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

    def _sidecar_has_edits(self, entry_id: str) -> bool:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return False
        path = self.annotations_dir / f"{entry_id}.json"
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(data, dict):
            return False
        if data.get("annotations") or data.get("page_rotations"):
            return True
        order = data.get("page_order")
        if isinstance(order, list) and order and order != list(range(1, len(order) + 1)):
            return True
        return False

    def list(self) -> list[dict]:
        with self._lock:
            entries = self._read_index()
        items = []
        for entry in entries:
            item = _public(entry)
            item["has_edits"] = self._sidecar_has_edits(entry.get("id", ""))
            items.append(item)
        return items

    def get(self, entry_id: str) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return None
        with self._lock:
            entry = next((e for e in self._read_index() if e.get("id") == entry_id), None)
        if not entry:
            return None
        item = _public(entry)
        item["has_edits"] = self._sidecar_has_edits(entry_id)
        return item

    def import_bytes(self, name: str, data: bytes) -> dict:
        if not isinstance(data, (bytes, bytearray)):
            raise PdfStoreError("Data PDF tidak valid")
        data = bytes(data)
        if not data:
            raise PdfStoreError("File kosong")
        if len(data) > MAX_PDF_BYTES:
            raise PdfStoreError("File terlalu besar (maks 200 MB)")
        if b"%PDF-" not in data[:1024]:
            raise PdfStoreError("Bukan file PDF yang valid")
        with self._lock:
            entries = self._read_index()
            entry_id = uuid.uuid4().hex
            target = self.files_dir / f"{entry_id}.pdf"
            _write_bytes(target, data)
            entry = {
                "id": entry_id,
                "name": _clean_name(name),
                "size": len(data),
                "pages": _page_count(data),
                "added_at": int(time.time()),
                "thumb_at": 0,
                "last_viewed_at": 0,
                "last_page": 1,
            }
            entries.insert(0, entry)
            try:
                self._write_index(entries)
            except OSError:
                try:
                    target.unlink()
                except OSError:
                    pass
                raise PdfStoreError("Gagal menyimpan daftar PDF")
            return _public(entry)

    def file_path(self, entry_id: str) -> Path | None:
        entry = self.get(entry_id)
        if entry is None:
            return None
        path = self.files_dir / f"{entry['id']}.pdf"
        return path if path.is_file() else None

    def thumb_path(self, entry_id: str) -> Path | None:
        entry = self.get(entry_id)
        if entry is None or not entry["has_thumb"]:
            return None
        path = self.thumbs_dir / f"{entry['id']}.jpg"
        return path if path.is_file() else None

    def save_thumb(self, entry_id: str, data_url: str) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return None
        match = re.fullmatch(
            r"data:image/jpeg;base64,([A-Za-z0-9+/=\s]+)", str(data_url or "")
        )
        if not match:
            raise PdfStoreError("Preview tidak valid")
        try:
            raw = base64.b64decode(match.group(1), validate=True)
        except (ValueError, TypeError):
            raise PdfStoreError("Preview tidak valid")
        if not raw.startswith(b"\xff\xd8\xff") or len(raw) > MAX_THUMB_BYTES:
            raise PdfStoreError("Preview tidak valid")
        with self._lock:
            entries = self._read_index()
            entry = next((e for e in entries if e.get("id") == entry_id), None)
            if entry is None:
                return None
            _write_bytes(self.thumbs_dir / f"{entry_id}.jpg", raw)
            entry["thumb_at"] = int(time.time() * 1000)
            self._write_index(entries)
            return _public(entry)

    def mark_viewed(self, entry_id: str, page=None) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return None
        try:
            page_number = int(page) if page is not None else None
        except (ValueError, TypeError):
            page_number = None
        with self._lock:
            entries = self._read_index()
            entry = next((e for e in entries if e.get("id") == entry_id), None)
            if entry is None:
                return None
            entry["last_viewed_at"] = int(time.time())
            if page_number is not None and page_number > 0:
                total = int(entry.get("pages", 0) or 0)
                if total > 0:
                    page_number = min(page_number, total)
                entry["last_page"] = page_number
            try:
                self._write_index(entries)
            except OSError:
                raise PdfStoreError("Gagal menyimpan progres PDF")
            return _public(entry)

    def history(self) -> list[dict]:
        with self._lock:
            entries = self._read_index()
        viewed = [
            entry for entry in entries
            if int(entry.get("last_viewed_at", 0) or 0) > 0
        ]
        viewed.sort(
            key=lambda entry: int(entry.get("last_viewed_at", 0) or 0),
            reverse=True,
        )
        return [_public(entry) for entry in viewed[:100]]

    def sidecar_path(self, entry_id: str) -> Path | None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return None
        if self.get(entry_id) is None:
            return None
        return self.annotations_dir / f"{entry_id}.json"

    def load_sidecar(self, entry_id: str) -> dict:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return {"version": 1, "annotations": {}, "page_order": None, "page_rotations": {}}
        path = self.annotations_dir / f"{entry_id}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return {"version": 1, "annotations": {}, "page_order": None, "page_rotations": {}}
        return data

    def save_sidecar(self, entry_id: str, data: dict) -> dict:
        if self.get(entry_id) is None:
            raise PdfStoreError("PDF tidak ditemukan")
        if not isinstance(data, dict):
            raise PdfStoreError("Data edit PDF tidak valid")
        path = self.annotations_dir / f"{entry_id}.json"
        try:
            payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise PdfStoreError("Data edit PDF tidak valid") from exc
        if len(payload) > 2 * 1024 * 1024:
            raise PdfStoreError("Data edit PDF terlalu besar")
        try:
            _write_bytes(path, payload)
        except OSError as exc:
            raise PdfStoreError("Gagal menyimpan data edit PDF") from exc
        return data

    def clear_sidecar(self, entry_id: str) -> None:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return
        try:
            (self.annotations_dir / f"{entry_id}.json").unlink()
        except OSError:
            pass

    def replace_bytes(self, entry_id: str, data: bytes, name: str | None = None) -> dict | None:
        if not _ID_RE.fullmatch(str(entry_id or "")) or not isinstance(data, (bytes, bytearray)):
            return None
        data = bytes(data)
        if not data or len(data) > MAX_PDF_BYTES:
            raise PdfStoreError("File PDF hasil edit terlalu besar (maks 200 MB)")
        if b"%PDF-" not in data[:1024]:
            raise PdfStoreError("Hasil edit bukan PDF yang valid")
        with self._lock:
            entries = self._read_index()
            entry = next((e for e in entries if e.get("id") == entry_id), None)
            if entry is None:
                return None
            target = self.files_dir / f"{entry_id}.pdf"
            try:
                _write_bytes(target, data)
            except OSError:
                raise PdfStoreError("Gagal menyimpan PDF hasil edit") from None
            entry["size"] = len(data)
            entry["pages"] = _page_count(data)
            if name:
                entry["name"] = _clean_name(name)
            entry["thumb_at"] = 0
            try:
                self._write_index(entries)
            except OSError:
                raise PdfStoreError("Gagal menyimpan daftar PDF") from None
        try:
            (self.thumbs_dir / f"{entry_id}.jpg").unlink()
        except OSError:
            pass
        self.clear_sidecar(entry_id)
        item = _public(entry)
        item["has_edits"] = False
        return item

    def delete(self, entry_id: str) -> bool:
        if not _ID_RE.fullmatch(str(entry_id or "")):
            return False
        with self._lock:
            entries = self._read_index()
            kept = [e for e in entries if e.get("id") != entry_id]
            if len(kept) == len(entries):
                return False
            self._write_index(kept)
        for path in (
            self.files_dir / f"{entry_id}.pdf",
            self.thumbs_dir / f"{entry_id}.jpg",
            self.annotations_dir / f"{entry_id}.json",
        ):
            try:
                path.unlink()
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
                for path in (
                    self.files_dir / f"{entry_id}.pdf",
                    self.thumbs_dir / f"{entry_id}.jpg",
                    self.annotations_dir / f"{entry_id}.json",
                ):
                    try:
                        path.unlink()
                    except OSError:
                        pass
            self._write_index([])
        left = 0
        if self.inbox.is_dir():
            try:
                for path in list(self.inbox.iterdir()):
                    if path.is_file():
                        try:
                            path.unlink()
                            left += 1
                        except OSError:
                            pass
            except OSError:
                pass
        return len(entries)

    def sync_inbox(self) -> tuple[list[dict], list[str]]:
        imported: list[dict] = []
        errors: list[str] = []
        if not self.inbox.is_dir():
            return imported, errors
        try:
            files = sorted(
                (
                    p
                    for p in self.inbox.iterdir()
                    if p.is_file() and p.suffix.lower() == ".pdf"
                ),
                key=lambda p: p.stat().st_mtime,
            )
        except OSError:
            return imported, errors
        for path in files:
            name_path = path.with_suffix(".name")
            try:
                size = path.stat().st_size
                if size > MAX_PDF_BYTES:
                    raise PdfStoreError("File terlalu besar (maks 200 MB)")
                display = (
                    name_path.read_text(encoding="utf-8").strip()
                    if name_path.is_file()
                    else path.name
                )
                imported.append(self.import_bytes(display, path.read_bytes()))
            except (OSError, PdfStoreError) as exc:
                errors.append(f"{path.name}: {exc}")
            finally:
                for leftover in (path, name_path):
                    try:
                        leftover.unlink()
                    except OSError:
                        pass
        return imported, errors
