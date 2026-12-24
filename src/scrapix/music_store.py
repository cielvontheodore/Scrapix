from __future__ import annotations

import copy
import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path

MAX_FAVORITES = 2000
MAX_PLAYLISTS = 200
MAX_PLAYLIST_TRACKS = 500
MAX_PATH_LEN = 500
MAX_PLAYLIST_NAME_LEN = 120
MAX_PLAYLIST_DESCRIPTION_LEN = 500
MAX_PAYLOAD_BYTES = 2 * 1024 * 1024

DEFAULT_PLAYLIST_NAME = "Playlist Baru"


class MusicStoreError(ValueError):
    """Invalid music library payload."""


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
        raise MusicStoreError("Data tidak valid.")
    return data


def _clean_str(value, label: str, max_len: int) -> str:
    if not isinstance(value, str):
        raise MusicStoreError(f"{label} harus berupa teks.")
    if len(value) > max_len:
        raise MusicStoreError(f"{label} maksimal {max_len} karakter.")
    return value


def _clean_path(value, label: str) -> str:
    if not isinstance(value, str):
        raise MusicStoreError(f"{label} harus berupa teks.")
    cleaned = value.strip()
    if not cleaned:
        raise MusicStoreError(f"{label} tidak boleh kosong.")
    if len(cleaned) > MAX_PATH_LEN:
        raise MusicStoreError(f"{label} maksimal {MAX_PATH_LEN} karakter.")
    return cleaned


def _clean_path_list(value, label: str, max_items: int | None = None) -> list[str]:
    if not isinstance(value, list):
        raise MusicStoreError(f"{label} harus berupa daftar.")
    if max_items is not None and len(value) > max_items:
        raise MusicStoreError(f"{label} maksimal {max_items} item.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        path = _clean_path(item, label)
        if path not in seen:
            seen.add(path)
            cleaned.append(path)
    if len(cleaned) > MAX_FAVORITES and max_items == MAX_FAVORITES:
        raise MusicStoreError(f"{label} maksimal {MAX_FAVORITES} item.")
    return cleaned


def _normalize_playlist(raw: dict, existing: dict | None, now: int) -> dict:
    source = existing or {}
    name = raw.get("name", source.get("name", DEFAULT_PLAYLIST_NAME))
    name = _clean_str(name, "Nama playlist", MAX_PLAYLIST_NAME_LEN).strip()
    if not name:
        name = DEFAULT_PLAYLIST_NAME
    description = raw.get("description", source.get("description", ""))
    description = _clean_str(
        description, "Deskripsi playlist", MAX_PLAYLIST_DESCRIPTION_LEN
    )
    tracks = raw.get("tracks", source.get("tracks", []))
    tracks = _clean_path_list(tracks, "Track", MAX_PLAYLIST_TRACKS)
    return {
        "id": existing["id"] if existing else uuid.uuid4().hex,
        "name": name,
        "description": description,
        "tracks": tracks,
        "created_at": existing["created_at"] if existing else now,
        "updated_at": now,
    }


class MusicStore:
    """Thread-safe JSON file store for favorites and playlists."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _default(self) -> dict:
        return {"favorites": [], "playlists": []}

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._default()
        if not isinstance(raw, dict):
            return self._default()
        data = self._default()
        favorites = raw.get("favorites")
        if isinstance(favorites, list):
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in favorites:
                if isinstance(item, str) and item and item not in seen:
                    seen.add(item)
                    cleaned.append(item)
                if len(cleaned) >= MAX_FAVORITES:
                    break
            data["favorites"] = cleaned
        playlists = raw.get("playlists")
        if isinstance(playlists, list):
            data["playlists"] = [
                copy.deepcopy(item)
                for item in playlists
                if isinstance(item, dict)
            ][:MAX_PLAYLISTS]
        return data

    def _write(self, data: dict) -> None:
        try:
            encoded = json.dumps(data, ensure_ascii=False, indent=2)
        except (TypeError, ValueError) as exc:
            raise MusicStoreError("Data tidak bisa disimpan.") from exc
        if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
            raise MusicStoreError("Data musik terlalu besar.")
        _write_private(self.path, encoded)

    def favorites(self) -> list[str]:
        with self._lock:
            return copy.deepcopy(self._read()["favorites"])

    def set_favorites(self, paths: list[str]) -> list[str]:
        cleaned = _clean_path_list(paths, "Favorit", MAX_FAVORITES)
        with self._lock:
            data = self._read()
            data["favorites"] = cleaned
            self._write(data)
            return copy.deepcopy(cleaned)

    def playlists(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._read()["playlists"])

    def save_playlist(self, data: dict) -> dict:
        payload = _require_dict(data)
        with self._lock:
            store = self._read()
            existing = None
            if "id" in payload and payload.get("id") is not None:
                if not isinstance(payload["id"], str):
                    raise MusicStoreError("ID playlist tidak valid.")
                playlist_id = payload["id"].strip()
                if playlist_id:
                    existing = next(
                        (
                            item
                            for item in store["playlists"]
                            if item.get("id") == playlist_id
                        ),
                        None,
                    )
            now = _now_ms()
            playlist = _normalize_playlist(payload, existing, now)
            if existing is None:
                if len(store["playlists"]) >= MAX_PLAYLISTS:
                    raise MusicStoreError(f"Playlist maksimal {MAX_PLAYLISTS}.")
                store["playlists"].append(playlist)
            else:
                store["playlists"] = [
                    playlist if item.get("id") == existing["id"] else item
                    for item in store["playlists"]
                ]
            self._write(store)
            return copy.deepcopy(playlist)

    def delete_playlist(self, playlist_id: str) -> bool:
        if not isinstance(playlist_id, str) or not playlist_id.strip():
            return False
        playlist_id = playlist_id.strip()
        with self._lock:
            store = self._read()
            remaining = [
                item for item in store["playlists"] if item.get("id") != playlist_id
            ]
            if len(remaining) == len(store["playlists"]):
                return False
            store["playlists"] = remaining
            self._write(store)
            return True
