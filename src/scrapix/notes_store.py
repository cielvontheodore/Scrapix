from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

MAX_NOTES = 1000
MAX_REMINDERS = 1000
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024

NOTE_TITLE_MAX = 200
NOTE_BODY_MAX = 20000
NOTE_CHECKLIST_MAX = 100
NOTE_CHECKLIST_TEXT_MAX = 500
NOTE_TAGS_MAX = 20
NOTE_TAG_MAX = 40

REMINDER_TITLE_MAX = 200
REMINDER_NOTE_MAX = 5000
REMINDER_REPEATS = ("none", "daily", "weekly", "monthly")
DEFAULT_NOTE_TITLE = "Tanpa judul"
DEFAULT_REMINDER_TITLE = "Pengingat"

_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


class NotesStoreError(ValueError):
    """Invalid notes/reminders payload."""


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _now_ms() -> int:
    return int(time.time() * 1000)


def _require_dict(data) -> dict:
    if not isinstance(data, dict):
        raise NotesStoreError("Data tidak valid.")
    return data


def _clean_id(value, label: str = "ID") -> str:
    if not isinstance(value, str):
        raise NotesStoreError(f"{label} tidak valid.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 100:
        raise NotesStoreError(f"{label} tidak valid.")
    return cleaned


def _clean_bool(value, label: str) -> bool:
    if not isinstance(value, bool):
        raise NotesStoreError(f"{label} harus boolean.")
    return value


def _clean_str(value, label: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise NotesStoreError(f"{label} harus berupa teks.")
    if len(value) > max_len:
        raise NotesStoreError(f"{label} maksimal {max_len} karakter.")
    return value


def _clean_title(value, label: str, default: str) -> str:
    title = _clean_str(value, label, NOTE_TITLE_MAX)
    title = title.strip()
    return title or default


def _normalize_checklist(value) -> list[dict]:
    if not isinstance(value, list):
        raise NotesStoreError("Checklist harus berupa daftar.")
    if len(value) > NOTE_CHECKLIST_MAX:
        raise NotesStoreError(f"Checklist maksimal {NOTE_CHECKLIST_MAX} item.")
    cleaned: list[dict] = []
    for item in value:
        if not isinstance(item, dict):
            raise NotesStoreError("Item checklist tidak valid.")
        text = item.get("text", "")
        text = _clean_str(text, "Teks checklist", NOTE_CHECKLIST_TEXT_MAX)
        done = item.get("done", False)
        done = _clean_bool(done, "Status checklist")
        cleaned.append({"text": text, "done": done})
    return cleaned


def _normalize_tags(value) -> list[str]:
    if not isinstance(value, list):
        raise NotesStoreError("Tag harus berupa daftar.")
    if len(value) > NOTE_TAGS_MAX:
        raise NotesStoreError(f"Tag maksimal {NOTE_TAGS_MAX}.")
    cleaned: list[str] = []
    for tag in value:
        tag = _clean_str(tag, "Tag", NOTE_TAG_MAX).strip()
        if tag:
            cleaned.append(tag)
    return cleaned


def _normalize_color(value) -> str:
    color = _clean_str(value, "Warna", 16).strip()
    if color == "":
        return ""
    if not _HEX_COLOR_RE.match(color):
        raise NotesStoreError("Warna harus berupa kode hex atau kosong.")
    return color.lower()


def _normalize_note(raw: dict, existing: dict | None, now: int) -> dict:
    source = existing or {}
    title = raw.get("title", source.get("title", DEFAULT_NOTE_TITLE))
    body = raw.get("body", source.get("body", ""))
    checklist = raw.get("checklist", source.get("checklist", []))
    tags = raw.get("tags", source.get("tags", []))
    color = raw.get("color", source.get("color", ""))
    pinned = raw.get("pinned", source.get("pinned", False))
    note_id = existing["id"] if existing else (
        _clean_id(raw["id"])
        if "id" in raw and raw.get("id") is not None
        else uuid.uuid4().hex
    )
    return {
        "id": note_id,
        "title": _clean_title(title, "Judul", DEFAULT_NOTE_TITLE),
        "body": _clean_str(body, "Isi catatan", NOTE_BODY_MAX),
        "checklist": _normalize_checklist(checklist),
        "tags": _normalize_tags(tags),
        "color": _normalize_color(color),
        "pinned": _clean_bool(pinned, "Pin"),
        "created_at": existing["created_at"] if existing else now,
        "updated_at": now,
    }


def _normalize_reminder(raw: dict, existing: dict | None, now: int) -> dict:
    source = existing or {}
    title = raw.get("title", source.get("title", DEFAULT_REMINDER_TITLE))
    note = raw.get("note", source.get("note", ""))
    repeat = raw.get("repeat", source.get("repeat", "none"))
    done = raw.get("done", source.get("done", False))
    if "note_id" in raw:
        note_id_value = raw["note_id"]
        note_id = None if note_id_value is None else _clean_id(note_id_value, "ID catatan")
    else:
        note_id = source.get("note_id")
    reminder_id = existing["id"] if existing else (
        _clean_id(raw["id"], "ID pengingat")
        if "id" in raw and raw.get("id") is not None
        else uuid.uuid4().hex
    )
    due_at = raw.get("due_at", source.get("due_at"))
    if isinstance(due_at, bool) or not isinstance(due_at, int):
        raise NotesStoreError("Waktu pengingat harus berupa angka milidetik.")
    if due_at <= 0:
        raise NotesStoreError("Waktu pengingat harus lebih dari 0.")
    if not isinstance(repeat, str) or repeat not in REMINDER_REPEATS:
        raise NotesStoreError("Pengulangan pengingat tidak valid.")
    return {
        "id": reminder_id,
        "title": _clean_title(title, "Judul pengingat", DEFAULT_REMINDER_TITLE),
        "note": _clean_str(note, "Catatan pengingat", REMINDER_NOTE_MAX),
        "due_at": due_at,
        "repeat": repeat,
        "done": _clean_bool(done, "Selesai"),
        "note_id": note_id,
        "created_at": existing["created_at"] if existing else now,
        "updated_at": now,
    }


def _note_reminder_snippet(note: dict) -> str:
    body = note.get("body", "")
    if isinstance(body, str) and body.strip():
        return body.strip()[:REMINDER_NOTE_MAX].strip()
    checklist = note.get("checklist", [])
    if isinstance(checklist, list):
        for item in checklist:
            if isinstance(item, dict):
                text = item.get("text", "")
                if isinstance(text, str) and text.strip():
                    return text.strip()[:REMINDER_NOTE_MAX].strip()
    return ""


def _updated_at_value(item: dict) -> int:
    value = item.get("updated_at", 0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return int(value)


def _sort_newest(items: list[dict]) -> list[dict]:
    order = {id(item): idx for idx, item in enumerate(items)}
    return sorted(items, key=lambda item: (-_updated_at_value(item), order[id(item)]))


class NotesStore:
    """Thread-safe JSON file store for notes and reminders."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _default(self) -> dict:
        return {"notes": [], "reminders": []}

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._default()
        if not isinstance(raw, dict):
            return self._default()
        data = self._default()
        notes = raw.get("notes")
        if isinstance(notes, list):
            data["notes"] = [copy.deepcopy(item) for item in notes if isinstance(item, dict)][:MAX_NOTES]
        reminders = raw.get("reminders")
        if isinstance(reminders, list):
            data["reminders"] = [
                copy.deepcopy(item) for item in reminders if isinstance(item, dict)
            ][:MAX_REMINDERS]
        return data

    def _write(self, data: dict) -> None:
        try:
            encoded = json.dumps(data, ensure_ascii=False, indent=2)
        except (TypeError, ValueError) as exc:
            raise NotesStoreError("Data tidak bisa disimpan.") from exc
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise NotesStoreError("Data catatan terlalu besar.")
        _write_private(self.path, encoded)

    def notes(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(_sort_newest(self._read()["notes"]))

    def save_note(self, data: dict) -> dict:
        payload = _require_dict(data)
        with self._lock:
            store = self._read()
            existing = None
            if "id" in payload and payload.get("id") is not None:
                note_id = _clean_id(payload["id"])
                existing = next((item for item in store["notes"] if item.get("id") == note_id), None)
            now = _now_ms()
            note = _normalize_note(payload, existing, now)
            if existing is None:
                if len(store["notes"]) >= MAX_NOTES:
                    raise NotesStoreError(f"Catatan maksimal {MAX_NOTES}.")
                store["notes"].append(note)
            else:
                store["notes"] = [
                    note if item.get("id") == existing["id"] else item for item in store["notes"]
                ]
            reminder_title = (note.get("title") or "").strip() or DEFAULT_REMINDER_TITLE
            reminder_note = _note_reminder_snippet(note)
            for reminder in store["reminders"]:
                if reminder.get("note_id") == note["id"]:
                    reminder["title"] = reminder_title
                    reminder["note"] = reminder_note
            self._write(store)
            return copy.deepcopy(note)

    def delete_note(self, note_id: str) -> bool:
        if not isinstance(note_id, str) or not note_id:
            return False
        with self._lock:
            store = self._read()
            remaining = [item for item in store["notes"] if item.get("id") != note_id]
            if len(remaining) == len(store["notes"]):
                return False
            store["notes"] = remaining
            store["reminders"] = [
                item for item in store["reminders"] if item.get("note_id") != note_id
            ]
            self._write(store)
            return True

    def reminders(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(_sort_newest(self._read()["reminders"]))

    def save_reminder(self, data: dict) -> dict:
        payload = _require_dict(data)
        with self._lock:
            store = self._read()
            existing = None
            if "id" in payload and payload.get("id") is not None:
                reminder_id = _clean_id(payload["id"], "ID pengingat")
                existing = next(
                    (item for item in store["reminders"] if item.get("id") == reminder_id),
                    None,
                )
            now = _now_ms()
            reminder = _normalize_reminder(payload, existing, now)
            if existing is None:
                if len(store["reminders"]) >= MAX_REMINDERS:
                    raise NotesStoreError(f"Pengingat maksimal {MAX_REMINDERS}.")
                store["reminders"].append(reminder)
            else:
                store["reminders"] = [
                    reminder if item.get("id") == existing["id"] else item
                    for item in store["reminders"]
                ]
            self._write(store)
            return copy.deepcopy(reminder)

    def delete_reminder(self, reminder_id: str) -> bool:
        if not isinstance(reminder_id, str) or not reminder_id:
            return False
        with self._lock:
            store = self._read()
            remaining = [item for item in store["reminders"] if item.get("id") != reminder_id]
            if len(remaining) == len(store["reminders"]):
                return False
            store["reminders"] = remaining
            self._write(store)
            return True
