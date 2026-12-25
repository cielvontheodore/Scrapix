from __future__ import annotations

import copy
import json
import math
import os
import re
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

from . import anime

DEFAULT_FOLLOWS_STORE = Path.home() / ".config" / "scrapix" / "anime_follows.json"
MAX_FOLLOWS = 200
MAX_TITLE = 300
MAX_COVER = 4096
MAX_FALLBACK = 8
FALLBACK_INTERVAL_MS = 30 * 60 * 1000
_SHOW_ID_RE = re.compile(r"[A-Za-z0-9_-]{4,80}")
_EPISODE_RE = re.compile(r"[0-9]+(?:\.[0-9]+)?")


class AnimeAlertsError(ValueError):
    """Invalid anime follow payload or missing follow."""


def is_valid_show_id(value) -> bool:
    return isinstance(value, str) and bool(_SHOW_ID_RE.fullmatch(value))


def _now_ms() -> int:
    return int(time.time() * 1000)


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


def _normalize_episode(value) -> str:
    if isinstance(value, bool) or value is None:
        raise AnimeAlertsError("Nomor episode tidak valid.")
    if isinstance(value, int):
        if value < 0:
            raise AnimeAlertsError("Nomor episode tidak valid.")
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value) or value < 0:
            raise AnimeAlertsError("Nomor episode tidak valid.")
        if value.is_integer():
            return str(int(value))
        text = repr(float(value))
        if not _EPISODE_RE.fullmatch(text):
            raise AnimeAlertsError("Nomor episode tidak valid.")
        return _normalize_episode(text)
    if isinstance(value, str):
        text = value.strip()
        if not _EPISODE_RE.fullmatch(text):
            raise AnimeAlertsError("Nomor episode tidak valid.")
        if "." in text:
            whole, frac = text.split(".", 1)
            frac = frac.rstrip("0")
            whole = str(int(whole))
            return f"{whole}.{frac}" if frac else whole
        return str(int(text))
    raise AnimeAlertsError("Nomor episode tidak valid.")


def _try_episode(value) -> str | None:
    try:
        return _normalize_episode(value)
    except AnimeAlertsError:
        return None


def _episode_value(value) -> float | None:
    text = _try_episode(value)
    if text is None:
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def _is_newer(new_value: float, old_value: float | None) -> bool:
    if old_value is None:
        return True
    return new_value > old_value


def _clean_timestamp(value) -> int:
    if isinstance(value, bool):
        return 0
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return max(0, number)


def _clean_loaded_follow(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    show_id = raw.get("show_id")
    if not is_valid_show_id(show_id):
        return None
    title_raw = raw.get("title")
    if not isinstance(title_raw, str) or not title_raw.strip():
        return None
    title = title_raw.strip()[:MAX_TITLE]
    cover_raw = raw.get("cover", "")
    cover = cover_raw.strip()[:MAX_COVER] if isinstance(cover_raw, str) else ""
    try:
        last_episode = _normalize_episode(raw.get("last_episode"))
    except AnimeAlertsError:
        return None
    unseen_raw = raw.get("unseen_episode", "")
    if unseen_raw in ("", None):
        unseen_episode = ""
    else:
        unseen_episode = _try_episode(unseen_raw) or ""
    error_raw = raw.get("last_error", "")
    last_error = error_raw[:500] if isinstance(error_raw, str) else ""
    created_at = _clean_timestamp(raw.get("created_at"))
    updated_at = _clean_timestamp(raw.get("updated_at")) or created_at
    return {
        "show_id": show_id,
        "title": title,
        "cover": cover,
        "last_episode": last_episode,
        "unseen_episode": unseen_episode,
        "last_checked_at": _clean_timestamp(raw.get("last_checked_at")),
        "last_update_at": _clean_timestamp(raw.get("last_update_at")),
        "last_error": last_error,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def _latest_episode_map(home_data) -> dict[str, tuple[float, str]]:
    result: dict[str, tuple[float, str]] = {}
    if not isinstance(home_data, dict):
        return result
    sections = home_data.get("sections")
    if not isinstance(sections, list):
        return result
    latest_items = None
    for section in sections:
        if isinstance(section, dict) and section.get("id") == "latest":
            latest_items = section.get("items")
            break
    if not isinstance(latest_items, list):
        return result
    for item in latest_items:
        if not isinstance(item, dict):
            continue
        show_id = item.get("id")
        if not isinstance(show_id, str) or not show_id:
            continue
        canonical = _try_episode(item.get("episode"))
        if canonical is None:
            continue
        try:
            number = float(canonical)
        except ValueError:
            continue
        if not math.isfinite(number):
            continue
        current = result.get(show_id)
        if current is None or number > current[0]:
            result[show_id] = (number, canonical)
    return result


def _max_episode(episodes) -> tuple[float, str] | None:
    best: tuple[float, str] | None = None
    try:
        iterator = iter(episodes or [])
    except TypeError:
        return None
    for value in iterator:
        canonical = _try_episode(value)
        if canonical is None:
            continue
        number = float(canonical)
        if not math.isfinite(number):
            continue
        if best is None or number > best[0]:
            best = (number, canonical)
    return best


class AnimeAlertsStore:
    """Persistent anime follows and new-episode checking."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    def _default(self) -> dict:
        return {
            "follows": [],
            "last_check_at": 0,
            "last_auto_check_date": "",
        }

    def _read(self) -> dict:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return self._default()
        if not isinstance(raw, dict):
            return self._default()
        data = self._default()
        loaded: list[dict] = []
        seen: set[str] = set()
        raw_follows = raw.get("follows")
        if isinstance(raw_follows, list):
            for item in raw_follows:
                cleaned = _clean_loaded_follow(item)
                if cleaned is None or cleaned["show_id"] in seen:
                    continue
                seen.add(cleaned["show_id"])
                loaded.append(cleaned)
                if len(loaded) >= MAX_FOLLOWS:
                    break
        loaded.sort(key=lambda item: item.get("created_at", 0), reverse=True)
        data["follows"] = loaded
        data["last_check_at"] = _clean_timestamp(raw.get("last_check_at"))
        auto_date = raw.get("last_auto_check_date", "")
        data["last_auto_check_date"] = (
            auto_date.strip()[:20] if isinstance(auto_date, str) else ""
        )
        return data

    def _write(self, data: dict) -> None:
        _write_private(self.path, json.dumps(data, ensure_ascii=False, indent=2))

    def snapshot(self) -> dict:
        with self._lock:
            data = self._read()
            return {
                "follows": copy.deepcopy(data["follows"]),
                "last_check_at": data["last_check_at"],
                "last_auto_check_date": data["last_auto_check_date"],
            }

    def follows(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._read()["follows"])

    def add_follow(self, data: dict) -> dict:
        if not isinstance(data, dict):
            raise AnimeAlertsError("Data anime tidak valid.")
        show_id = data.get("show_id")
        if not is_valid_show_id(show_id):
            raise AnimeAlertsError("ID anime tidak valid.")
        title_raw = data.get("title")
        if not isinstance(title_raw, str) or not title_raw.strip():
            raise AnimeAlertsError("Judul anime wajib diisi.")
        title = title_raw.strip()[:MAX_TITLE]
        cover_raw = data.get("cover", "")
        if cover_raw is None:
            cover = ""
        elif isinstance(cover_raw, str):
            cover = cover_raw.strip()[:MAX_COVER]
        else:
            raise AnimeAlertsError("Cover anime tidak valid.")
        last_episode = _normalize_episode(data.get("last_episode"))
        now_ms = _now_ms()
        with self._lock:
            stored = self._read()
            follows = stored["follows"]
            for follow in follows:
                if follow["show_id"] == show_id:
                    follow["title"] = title
                    follow["cover"] = cover
                    follow["updated_at"] = now_ms
                    self._write(stored)
                    return copy.deepcopy(follow)
            if len(follows) >= MAX_FOLLOWS:
                raise AnimeAlertsError(
                    f"Maksimal {MAX_FOLLOWS} anime yang bisa diikuti."
                )
            follow = {
                "show_id": show_id,
                "title": title,
                "cover": cover,
                "last_episode": last_episode,
                "unseen_episode": "",
                "last_checked_at": 0,
                "last_update_at": 0,
                "last_error": "",
                "created_at": now_ms,
                "updated_at": now_ms,
            }
            follows.insert(0, follow)
            self._write(stored)
            return copy.deepcopy(follow)

    def remove_follow(self, show_id) -> bool:
        if not isinstance(show_id, str):
            return False
        with self._lock:
            stored = self._read()
            follows = stored["follows"]
            kept = [item for item in follows if item.get("show_id") != show_id]
            if len(kept) == len(follows):
                return False
            stored["follows"] = kept
            self._write(stored)
            return True

    def mark_seen(self, show_id) -> dict:
        if not isinstance(show_id, str):
            raise AnimeAlertsError("Anime tidak diikuti")
        with self._lock:
            stored = self._read()
            for follow in stored["follows"]:
                if follow.get("show_id") == show_id:
                    follow["unseen_episode"] = ""
                    follow["updated_at"] = _now_ms()
                    self._write(stored)
                    return copy.deepcopy(follow)
        raise AnimeAlertsError("Anime tidak diikuti")

    def check(self, force: bool = False) -> dict:
        today = date.today().isoformat()
        with self._lock:
            stored = self._read()
            follows = stored["follows"]
            last_check_at = stored["last_check_at"]
            last_auto_date = stored["last_auto_check_date"]
            if not follows:
                return {
                    "ok": True,
                    "updates": [],
                    "follows": [],
                    "checked_at": last_check_at,
                    "last_auto_check_date": last_auto_date,
                    "skipped": False,
                    "error": "",
                }
            if not force and last_auto_date == today:
                return {
                    "ok": True,
                    "updates": [],
                    "follows": copy.deepcopy(follows),
                    "checked_at": last_check_at,
                    "last_auto_check_date": last_auto_date,
                    "skipped": True,
                    "reason": "checked_today",
                    "error": "",
                }
            try:
                home_data = anime.home()
            except Exception as exc:
                message = str(exc).strip() or "Gagal cek provider."
                return {
                    "ok": False,
                    "updates": [],
                    "follows": copy.deepcopy(follows),
                    "checked_at": last_check_at,
                    "last_auto_check_date": last_auto_date,
                    "skipped": False,
                    "error": message,
                }

            now_ms = _now_ms()
            latest = _latest_episode_map(home_data)
            updates: list[dict] = []
            fallback: list[dict] = []

            def record_update(follow: dict, new_canonical: str) -> None:
                previous = str(follow.get("last_episode", ""))
                follow["last_episode"] = new_canonical
                follow["unseen_episode"] = new_canonical
                follow["last_update_at"] = now_ms
                follow["last_checked_at"] = now_ms
                follow["last_error"] = ""
                follow["updated_at"] = now_ms
                updates.append({
                    "id": f"{follow['show_id']}:{new_canonical}",
                    "show_id": follow["show_id"],
                    "title": follow["title"],
                    "cover": follow["cover"],
                    "episode": new_canonical,
                    "previous_episode": previous,
                    "detected_at": now_ms,
                })

            for follow in follows:
                show_id = follow["show_id"]
                old_number = _episode_value(follow.get("last_episode"))
                if show_id in latest:
                    new_number, new_canonical = latest[show_id]
                    if _is_newer(new_number, old_number):
                        record_update(follow, new_canonical)
                    continue
                last_checked = int(follow.get("last_checked_at", 0) or 0)
                if (
                    not force
                    and last_checked > 0
                    and now_ms - last_checked < FALLBACK_INTERVAL_MS
                ):
                    continue
                fallback.append(follow)

            fallback.sort(key=lambda item: int(item.get("last_checked_at", 0) or 0))
            for follow in fallback[:MAX_FALLBACK]:
                show_id = follow["show_id"]
                try:
                    episodes = anime.episodes(show_id)
                except Exception as exc:
                    follow["last_error"] = (
                        str(exc).strip() or "Gagal cek episode."
                    )[:500]
                    continue
                max_info = _max_episode(episodes)
                follow["last_checked_at"] = now_ms
                follow["last_error"] = ""
                if max_info is None:
                    continue
                new_number, new_canonical = max_info
                old_number = _episode_value(follow.get("last_episode"))
                if _is_newer(new_number, old_number):
                    record_update(follow, new_canonical)

            stored["last_check_at"] = now_ms
            if not force:
                stored["last_auto_check_date"] = today
            self._write(stored)
            return {
                "ok": True,
                "updates": updates,
                "follows": copy.deepcopy(follows),
                "checked_at": now_ms,
                "last_auto_check_date": stored["last_auto_check_date"],
                "skipped": False,
                "error": "",
            }


def store_default() -> AnimeAlertsStore:
    return AnimeAlertsStore(DEFAULT_FOLLOWS_STORE)


def check_default_json(force: bool = False) -> str:
    return json.dumps(store_default().check(force), ensure_ascii=False)
