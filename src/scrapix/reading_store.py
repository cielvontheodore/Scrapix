from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
from pathlib import Path

MAX_ANIME_ENTRIES = 200
MAX_COMIC_ENTRIES = 300
MAX_SECTION_BYTES = 512 * 1024
COMIC_SOURCES = ("shinigami", "komikindo", "komikcast")
COMIC_READER_MODES = ("auto", "vertical", "paged")
DEFAULT_PREFS = {
    "comic_source": "shinigami",
    "comic_reader_mode": "auto",
    "anime_skip_seconds": 10,
    "anime_controls_timeout": 3,
    "anime_subtitle_x": 50,
    "anime_subtitle_y": 88,
    "anime_subtitle_size": 100,
}
ANIME_SKIP_MIN = 2
ANIME_SKIP_MAX = 60
ANIME_TIMEOUT_MIN = 1
ANIME_TIMEOUT_MAX = 30
SUBTITLE_POS_MIN = 0
SUBTITLE_POS_MAX = 100
SUBTITLE_SIZE_MIN = 70
SUBTITLE_SIZE_MAX = 180


def _pref_int(value, lo: int, hi: int, label: str) -> int:
    if isinstance(value, bool):
        raise ReadingStoreError(f"{label} tidak valid.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ReadingStoreError(f"{label} tidak valid.") from None
    if not lo <= number <= hi:
        raise ReadingStoreError(f"{label} harus {lo}–{hi}.")
    return number


class ReadingStoreError(ValueError):
    """Invalid reading-state payload."""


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


def _clean_history(value, limit: int) -> list[dict]:
    if not isinstance(value, list):
        raise ReadingStoreError("Riwayat harus berupa daftar.")
    cleaned: list[dict] = []
    for item in value:
        if isinstance(item, dict):
            cleaned.append(copy.deepcopy(item))
        if len(cleaned) >= limit:
            break
    try:
        encoded = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ReadingStoreError("Riwayat tidak bisa disimpan.") from exc
    if len(encoded) > MAX_SECTION_BYTES:
        raise ReadingStoreError("Riwayat terlalu besar.")
    return cleaned


class ReadingStore:
    """Server-side reading history/preferences (independent of WebView origin)."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _default(self) -> dict:
        return {
            "anime_history": [],
            "comic_history": [],
            "prefs": dict(DEFAULT_PREFS),
        }

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._default()
        if not isinstance(raw, dict):
            return self._default()
        data = self._default()
        for key, limit in (("anime_history", MAX_ANIME_ENTRIES), ("comic_history", MAX_COMIC_ENTRIES)):
            value = raw.get(key)
            if isinstance(value, list):
                items = [item for item in value if isinstance(item, dict)]
                if key == "comic_history":
                    items = [
                        item for item in items
                        if str(item.get("source") or "").lower() in COMIC_SOURCES
                    ]
                data[key] = items[:limit]
        prefs = raw.get("prefs")
        if isinstance(prefs, dict):
            source = str(prefs.get("comic_source", "")).lower()
            mode = str(prefs.get("comic_reader_mode", "")).lower()
            if source in COMIC_SOURCES:
                data["prefs"]["comic_source"] = source
            if mode in COMIC_READER_MODES:
                data["prefs"]["comic_reader_mode"] = mode
            try:
                data["prefs"]["anime_skip_seconds"] = _pref_int(
                    prefs.get("anime_skip_seconds", DEFAULT_PREFS["anime_skip_seconds"]),
                    ANIME_SKIP_MIN, ANIME_SKIP_MAX, "Skip anime",
                )
            except ReadingStoreError:
                pass
            try:
                data["prefs"]["anime_controls_timeout"] = _pref_int(
                    prefs.get(
                        "anime_controls_timeout",
                        DEFAULT_PREFS["anime_controls_timeout"],
                    ),
                    ANIME_TIMEOUT_MIN, ANIME_TIMEOUT_MAX, "Auto-hide kontrol",
                )
            except ReadingStoreError:
                pass
            for key, lo, hi, label in (
                ("anime_subtitle_x", SUBTITLE_POS_MIN, SUBTITLE_POS_MAX, "Posisi X subtitle"),
                ("anime_subtitle_y", SUBTITLE_POS_MIN, SUBTITLE_POS_MAX, "Posisi Y subtitle"),
                ("anime_subtitle_size", SUBTITLE_SIZE_MIN, SUBTITLE_SIZE_MAX, "Ukuran subtitle"),
            ):
                try:
                    data["prefs"][key] = _pref_int(
                        prefs.get(key, DEFAULT_PREFS[key]), lo, hi, label
                    )
                except ReadingStoreError:
                    pass
        return data

    def _write(self, data: dict) -> None:
        _write_private(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def snapshot(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._read())

    def anime_history(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._read()["anime_history"])

    def comic_history(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._read()["comic_history"])

    def set_anime_history(self, value) -> list[dict]:
        cleaned = _clean_history(value, MAX_ANIME_ENTRIES)
        with self._lock:
            data = self._read()
            data["anime_history"] = cleaned
            self._write(data)
        return copy.deepcopy(cleaned)

    def set_comic_history(self, value) -> list[dict]:
        cleaned = _clean_history(value, MAX_COMIC_ENTRIES)
        with self._lock:
            data = self._read()
            data["comic_history"] = cleaned
            self._write(data)
        return copy.deepcopy(cleaned)

    def update_prefs(self, updates) -> dict:
        if not isinstance(updates, dict):
            raise ReadingStoreError("Preferensi tidak valid.")
        with self._lock:
            data = self._read()
            prefs = data["prefs"]
            if "comic_source" in updates:
                source = str(updates.get("comic_source") or "").strip().lower()
                if source not in COMIC_SOURCES:
                    raise ReadingStoreError("Sumber komik tidak valid.")
                prefs["comic_source"] = source
            if "comic_reader_mode" in updates:
                mode = str(updates.get("comic_reader_mode") or "").strip().lower()
                if mode not in COMIC_READER_MODES:
                    raise ReadingStoreError("Mode baca komik tidak valid.")
                prefs["comic_reader_mode"] = mode
            if "anime_skip_seconds" in updates:
                prefs["anime_skip_seconds"] = _pref_int(
                    updates.get("anime_skip_seconds"),
                    ANIME_SKIP_MIN, ANIME_SKIP_MAX, "Skip anime",
                )
            if "anime_controls_timeout" in updates:
                prefs["anime_controls_timeout"] = _pref_int(
                    updates.get("anime_controls_timeout"),
                    ANIME_TIMEOUT_MIN, ANIME_TIMEOUT_MAX, "Auto-hide kontrol",
                )
            if "anime_subtitle_x" in updates:
                prefs["anime_subtitle_x"] = _pref_int(
                    updates.get("anime_subtitle_x"),
                    SUBTITLE_POS_MIN, SUBTITLE_POS_MAX, "Posisi X subtitle",
                )
            if "anime_subtitle_y" in updates:
                prefs["anime_subtitle_y"] = _pref_int(
                    updates.get("anime_subtitle_y"),
                    SUBTITLE_POS_MIN, SUBTITLE_POS_MAX, "Posisi Y subtitle",
                )
            if "anime_subtitle_size" in updates:
                prefs["anime_subtitle_size"] = _pref_int(
                    updates.get("anime_subtitle_size"),
                    SUBTITLE_SIZE_MIN, SUBTITLE_SIZE_MAX, "Ukuran subtitle",
                )
            data["prefs"] = prefs
            self._write(data)
            return copy.deepcopy(prefs)

    def clear_anime_history(self) -> int:
        with self._lock:
            data = self._read()
            removed = len(data["anime_history"])
            if removed or self.path.exists():
                data["anime_history"] = []
                self._write(data)
            return removed

    def clear_comic_history(self) -> int:
        with self._lock:
            data = self._read()
            removed = len(data["comic_history"])
            if removed or self.path.exists():
                data["comic_history"] = []
                self._write(data)
            return removed
