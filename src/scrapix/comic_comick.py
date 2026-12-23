from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests

from .comic import ComicError

PROVIDER_LABEL = "Comick"
BASE = "https://api.comick.dev"
IMAGE_BASE = "https://meo.comick.pictures"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
COVER_HEADERS = {
    "Referer": "https://comick.dev/",
    "Origin": "https://comick.dev",
    "User-Agent": UA,
}
KINDS = {"manga": "jp", "manhwa": "kr", "manhua": "cn"}
KIND_LABELS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
LANG_LABELS = {"id": "Indonesia", "en": "English"}
STATUS_MAP = {1: "ongoing", 2: "completed", 3: "cancelled", 4: "hiatus"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{2,160}$")

_genre_lock = threading.Lock()
_genre_cache: dict = {"at": 0.0, "map": {}}


def _require_id(value: str) -> str:
    text = str(value or "").strip()
    if not _ID_RE.fullmatch(text):
        raise ComicError("ID komik tidak valid.")
    return text


def _request_headers() -> dict:
    return {
        "User-Agent": UA,
        "Accept": "application/json",
        "Referer": "https://comick.dev/",
        "Origin": "https://comick.dev",
    }


def _api_get(path: str, params=None):
    try:
        resp = requests.get(
            BASE + path,
            params=params,
            headers=_request_headers(),
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ComicError(f"Koneksi ke Comick gagal: {exc}") from exc
    if resp.status_code == 429:
        retry = resp.headers.get("Retry-After") or "sebentar"
        raise ComicError(f"Comick kena rate limit. Coba lagi dalam {retry} detik.")
    if resp.status_code == 404:
        raise ComicError("Komik atau chapter tidak ditemukan di Comick.")
    if resp.status_code >= 400:
        raise ComicError(f"Comick error HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise ComicError("Respons Comick tidak valid.") from exc
    if isinstance(data, dict) and data.get("message"):
        message = str(data.get("message"))
        if "must be equal" in message.lower() or "invalid" in message.lower():
            raise ComicError(f"Parameter Comick tidak valid: {message[:120]}")
    return data


def _genre_map() -> dict[int, str]:
    now = time.time()
    with _genre_lock:
        if now - _genre_cache["at"] < 24 * 3600 and _genre_cache["map"]:
            return dict(_genre_cache["map"])
    try:
        data = _api_get("/genre/")
        mapping = {}
        if isinstance(data, list):
            for genre in data:
                if isinstance(genre, dict) and isinstance(genre.get("id"), int):
                    mapping[genre["id"]] = str(genre.get("name") or genre.get("slug") or "")
        if mapping:
            with _genre_lock:
                _genre_cache["at"] = now
                _genre_cache["map"] = mapping
            return dict(mapping)
    except ComicError:
        pass
    return {}


def _cover_url(comic: dict) -> str:
    covers = comic.get("md_covers") or []
    if not isinstance(covers, list) or not covers:
        return ""
    chosen = next(
        (
            cover for cover in covers
            if isinstance(cover, dict) and cover.get("is_primary") and cover.get("b2key")
        ),
        None,
    )
    if chosen is None:
        chosen = next(
            (cover for cover in covers if isinstance(cover, dict) and cover.get("b2key")),
            None,
        )
    if chosen is None:
        return ""
    key = str(chosen.get("b2key") or "")
    if not key:
        return ""
    if key.startswith(("http://", "https://")):
        return key
    return f"{IMAGE_BASE}/{key}"


def _format_last_chapter(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _normalize_item(data: dict, *, detail: bool = False, extra: dict | None = None) -> dict:
    extra = extra or {}
    country = str(data.get("country") or "").lower()
    kind = "manhwa" if country == "kr" else "manhua" if country == "cn" else "manga"
    status_raw = data.get("status")
    status = STATUS_MAP.get(status_raw, str(status_raw or "")) if status_raw is not None else ""
    score_raw = data.get("bayesian_rating") or data.get("rating")
    try:
        score = float(score_raw) if score_raw is not None else None
    except (ValueError, TypeError):
        score = None
    tags: list[str] = []
    genre_entries = data.get("md_comic_md_genres")
    if isinstance(genre_entries, list):
        for entry in genre_entries:
            if not isinstance(entry, dict):
                continue
            name = (entry.get("md_genres") or {}).get("name")
            if isinstance(name, str) and name.strip() and name.strip() not in tags:
                tags.append(name.strip())
    if not tags:
        genre_ids = data.get("genres")
        if isinstance(genre_ids, list):
            mapping = _genre_map()
            for gid in genre_ids:
                name = mapping.get(gid)
                if name and name not in tags:
                    tags.append(name)
    languages: list[str] = []
    lang_list = extra.get("langList") if detail else data.get("langList")
    if isinstance(lang_list, list):
        for value in lang_list:
            code = value.get("lang") if isinstance(value, dict) else value
            if code in LANG_LABELS and code not in languages:
                languages.append(code)
        languages.sort(key=lambda code: 0 if code == "id" else 1)
    authors = []
    for author in extra.get("authors") or []:
        name = author.get("name") if isinstance(author, dict) else author
        if isinstance(name, str) and name.strip() and name.strip() not in authors:
            authors.append(name.strip())
    title = str(data.get("title") or "").strip()
    if detail:
        for alias in data.get("md_titles") or []:
            if isinstance(alias, dict) and alias.get("is_default") and alias.get("title"):
                title = str(alias["title"]).strip()
                break
    if not title:
        title = "Untitled"
    cover = _cover_url(data)
    description = re.sub(r"\s+", " ", str(data.get("desc") or "")).strip()[:1600]
    return {
        "id": str(data.get("hid") or data.get("slug") or data.get("id") or ""),
        "title": title,
        "cover": cover,
        "cover_small": cover,
        "description": description,
        "year": data.get("year") if isinstance(data.get("year"), int) else None,
        "status": status,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": country,
        "tags": tags[:10],
        "authors": authors[:3],
        "languages": languages,
        "last_chapter": _format_last_chapter(data.get("last_chapter")),
        "last_volume": "",
        "content_rating": str(data.get("content_rating") or ""),
        "score": score,
    }


def _search_raw(query: str, kind: str, sort: str, limit: int) -> list[dict]:
    params: list[tuple[str, str]] = [
        ("media_type", "manga"),
        ("page", "1"),
        ("limit", str(limit)),
        ("tachiyomi", "true"),
        ("content_rating", "safe"),
        ("content_rating", "suggestive"),
    ]
    if query:
        params.append(("q", query))
    elif sort:
        params.append(("sort", sort))
    if kind:
        if kind not in KINDS:
            raise ComicError("Kategori komik tidak valid.")
        params.append(("country", KINDS[kind]))
    data = _api_get("/v1.0/search/", params)
    if not isinstance(data, list):
        raise ComicError("Respons pencarian Comick tidak valid.")
    items = []
    for item in data:
        if not isinstance(item, dict) or not (item.get("hid") or item.get("slug")):
            continue
        if str(item.get("content_rating") or "").lower() in ("erotica", "pornographic"):
            continue
        items.append(_normalize_item(item))
    return items[:limit]


def search(query: str = "", kind: str = "") -> list[dict]:
    query = (query or "").strip()[:100]
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise ComicError("Kategori komik tidak valid.")
    return _search_raw(query, kind, "" if query else "view", 24)


def home() -> dict:
    jobs = [
        ("trending", "Lagi Ramai", "", "view"),
        ("latest", "Update Terbaru", "", "uploaded"),
        ("manhwa", "Manhwa", "manhwa", "view"),
        ("manga", "Manga", "manga", "view"),
    ]
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            key: pool.submit(_search_raw, "", kind, sort, 12)
            for key, _title, kind, sort in jobs
        }
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except ComicError:
                results[key] = []
    if not any(results.values()):
        raise ComicError("Tidak ada data komik dari Comick saat ini.")
    sections = []
    for key, title, _kind, _sort in jobs:
        items = results.get(key) or []
        if items:
            sections.append({"id": key, "title": title, "items": items})
    return {
        "provider": PROVIDER_LABEL,
        "spotlight": (results.get("trending") or [])[:5],
        "sections": sections,
    }


def detail(manga_id: str) -> dict:
    key = _require_id(manga_id)
    data = _api_get(f"/v1.0/comic/{quote(key, safe='')}/")
    if not isinstance(data, dict) or not isinstance(data.get("comic"), dict):
        raise ComicError("Komik tidak ditemukan.")
    result = _normalize_item(data["comic"], detail=True, extra=data)
    if result.get("content_rating") in ("erotica", "pornographic"):
        raise ComicError("Konten tidak didukung.")
    return result


def _normalize_chapter(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    chapter_id = str(item.get("hid") or "")
    if not chapter_id:
        return None
    groups = item.get("group_name") or []
    if isinstance(groups, str):
        groups = [groups]
    group_text = ", ".join(str(g) for g in groups if g)[:120]
    return {
        "id": chapter_id,
        "volume": str(item.get("vol") or ""),
        "chapter": str(item.get("chap") or ""),
        "title": str(item.get("title") or "").strip(),
        "language": str(item.get("lang") or ""),
        "pages": 0,
        "published_at": str(item.get("publish_at") or item.get("created_at") or ""),
        "external": bool(item.get("external")),
        "group": group_text,
        "_up_count": int(item.get("up_count") or 0),
        "_updated": str(item.get("updated_at") or ""),
    }


def _fetch_chapters(manga_id: str, language: str) -> list[dict]:
    raw: list[dict] = []
    total = 0
    for page in range(1, 6):
        data = _api_get(
            f"/v1.0/comic/{quote(manga_id, safe='')}/chapters",
            [
                ("lang", language),
                ("limit", "300"),
                ("page", str(page)),
                ("chap-order", "1"),
            ],
        )
        items = data.get("chapters") if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            break
        raw.extend(items)
        total = int(data.get("total") or 0)
        if total and len(raw) >= total:
            break
        if not total and len(items) < 300:
            break
    best: dict[tuple[str, str], dict] = {}
    for item in raw:
        chapter = _normalize_chapter(item)
        if not chapter:
            continue
        key = (chapter["volume"], chapter["chapter"])
        if not chapter["chapter"] and not chapter["title"]:
            key = (chapter["volume"], chapter["id"])
        existing = best.get(key)
        if existing is None or (
            chapter["_up_count"], chapter["_updated"], chapter["id"]
        ) > (
            existing["_up_count"], existing["_updated"], existing["id"]
        ):
            best[key] = chapter

    def sort_key(chapter: dict):
        match = re.match(r"\d+(?:\.\d+)?", chapter["chapter"])
        return (
            float(match.group(0)) if match else float("inf"),
            chapter["chapter"],
            chapter["id"],
        )

    cleaned = []
    for chapter in sorted(best.values(), key=sort_key):
        chapter.pop("_up_count", None)
        chapter.pop("_updated", None)
        cleaned.append(chapter)
    return cleaned


def chapters(manga_id: str, lang: str = "") -> dict:
    manga_id = _require_id(manga_id)
    requested_lang = (lang or "").strip().lower()
    if requested_lang and requested_lang not in LANG_LABELS:
        raise ComicError("Bahasa tidak didukung.")
    info = detail(manga_id)
    available = info.get("languages") or []
    if not available:
        raise ComicError("Belum ada chapter bahasa Indonesia/English untuk komik ini.")
    if requested_lang in available:
        target = requested_lang
    elif requested_lang in LANG_LABELS:
        target = requested_lang
    elif "id" in available:
        target = "id"
    elif "en" in available:
        target = "en"
    else:
        target = available[0]
    found = _fetch_chapters(info["id"], target)
    actual = target
    if not found and target != "en":
        found = _fetch_chapters(info["id"], "en")
        if found:
            actual = "en"
    return {
        "manga_id": manga_id,
        "language": actual,
        "requested_language": target,
        "languages": available,
        "chapters": found,
    }


def chapter_pages(chapter_id: str) -> dict:
    chapter_id = _require_id(chapter_id)
    data = _api_get(f"/chapter/{quote(chapter_id, safe='')}/get_images")
    if not isinstance(data, list) or not data:
        raise ComicError(
            "Comick tidak punya gambar untuk chapter ini. Coba chapter lain atau ganti ke MangaDex."
        )
    urls = []
    for image in data:
        if not isinstance(image, dict):
            continue
        key = str(image.get("b2key") or "")
        if not key:
            continue
        urls.append(key if key.startswith(("http://", "https://")) else f"{IMAGE_BASE}/{key}")
    if not urls:
        raise ComicError("Comick tidak punya gambar untuk chapter ini.")
    return {
        "chapter_id": chapter_id,
        "pages": urls,
        "headers": dict(COVER_HEADERS),
    }
