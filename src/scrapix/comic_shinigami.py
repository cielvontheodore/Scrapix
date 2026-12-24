from __future__ import annotations

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests

from .comic_base import ComicError

PROVIDER_LABEL = "Shinigami"
BASE = "https://api.shinigami.io"
CDN_FALLBACK = "https://storage.shngm.id"
UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
IMAGE_HEADERS = {
    "Referer": "https://shinigami.id/",
    "Origin": "https://shinigami.id",
    "User-Agent": UA,
}
KINDS = {"manga": "manga", "manhwa": "manhwa", "manhua": "manhua"}
KIND_LABELS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
LANG_LABELS = {"id": "Indonesia", "en": "English"}
STATUS_MAP = {1: "ongoing", 2: "completed", 3: "hiatus"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,96}$")
_CHAPTERS_CACHE_TTL = 300
_chapters_cache: dict[str, tuple[float, list[dict]]] = {}
_chapters_lock = threading.Lock()


def _request_headers() -> dict:
    return {
        "User-Agent": UA,
        "Accept": "application/json, text/plain, */*",
        "DNT": "1",
        "Sec-GPC": "1",
        "Referer": "https://shinigami.id/",
        "Origin": "https://shinigami.id",
    }


def _require_id(value: str) -> str:
    text = str(value or "").strip()
    if not _ID_RE.fullmatch(text):
        raise ComicError("ID komik tidak valid.")
    return text


def _api_get(path: str, params=None):
    try:
        resp = requests.get(
            BASE + path,
            params=params,
            headers=_request_headers(),
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ComicError(f"Koneksi ke Shinigami gagal: {exc}") from exc
    if resp.status_code == 429:
        retry = resp.headers.get("Retry-After") or "sebentar"
        raise ComicError(f"Shinigami kena rate limit. Coba lagi dalam {retry} detik.")
    if resp.status_code == 404:
        raise ComicError("Komik atau chapter tidak ditemukan di Shinigami.")
    if resp.status_code >= 400:
        raise ComicError(f"Shinigami error HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise ComicError("Respons Shinigami tidak valid.") from exc
    if isinstance(data, dict) and data.get("retcode") not in (None, 0):
        raise ComicError(f"Shinigami error: {data.get('message') or data.get('retcode')}")
    return data


def _cover_url(data: dict) -> str:
    for field in ("cover_portrait_url", "cover_image_url"):
        value = str(data.get(field) or "").strip()
        if value.startswith(("http://", "https://")):
            return value
    return ""


def _format_number(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _normalize_item(data: dict) -> dict:
    taxonomy = data.get("taxonomy") if isinstance(data.get("taxonomy"), dict) else {}
    format_list = taxonomy.get("Format") or []
    format_slug = ""
    if format_list and isinstance(format_list[0], dict):
        format_slug = str(format_list[0].get("slug") or "").lower()
    if format_slug in KINDS:
        kind = format_slug
    else:
        country = str(data.get("country_id") or "").upper()
        kind = "manhwa" if country == "KR" else "manhua" if country == "CN" else "manga"
    year_raw = data.get("release_year")
    try:
        year = int(str(year_raw)) if year_raw not in (None, "") else None
    except (ValueError, TypeError):
        year = None
    score_raw = data.get("weighted_score")
    try:
        score = float(score_raw) if score_raw not in (None, "") and float(score_raw) > 0 else None
    except (ValueError, TypeError):
        score = None
    tags: list[str] = []
    for group in ("Genre", "Theme"):
        for tag in taxonomy.get(group) or []:
            name = tag.get("name") if isinstance(tag, dict) else None
            if isinstance(name, str) and name.strip() and name.strip() not in tags:
                tags.append(name.strip())
    authors: list[str] = []
    for author in taxonomy.get("Author") or []:
        name = author.get("name") if isinstance(author, dict) else None
        if isinstance(name, str) and name.strip() and name.strip() not in authors:
            authors.append(name.strip())
    description = re.sub(r"\s+", " ", str(data.get("description") or "")).strip()[:1600]
    return {
        "id": str(data.get("manga_id") or ""),
        "title": str(data.get("title") or "Untitled").strip(),
        "cover": _cover_url(data),
        "cover_small": _cover_url(data),
        "description": description,
        "year": year,
        "status": STATUS_MAP.get(data.get("status"), ""),
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": str(data.get("country_id") or "").lower(),
        "tags": tags[:10],
        "authors": authors[:3],
        "languages": ["id"],
        "last_chapter": _format_number(data.get("latest_chapter_number")),
        "last_volume": "",
        "content_rating": "safe",
        "score": score,
    }


def _list_raw(query: str, kind: str, sort: str, limit: int) -> list[dict]:
    params = [("offset", "0"), ("limit", str(limit))]
    if query:
        params.append(("q", query))
        if sort:
            params.append(("sort", sort))
    else:
        params.append(("sort", sort or "popularity"))
    if kind:
        if kind not in KINDS:
            raise ComicError("Kategori komik tidak valid.")
        params.append(("format", kind))
    data = _api_get("/v1/manga/list", params)
    items = data.get("data") if isinstance(data, dict) else None
    if not isinstance(items, list):
        raise ComicError("Respons katalog Shinigami tidak valid.")
    return [
        _normalize_item(item)
        for item in items
        if isinstance(item, dict) and item.get("manga_id")
    ][:limit]


def search(query: str = "", kind: str = "") -> list[dict]:
    query = (query or "").strip()[:100]
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise ComicError("Kategori komik tidak valid.")
    return _list_raw(query, kind, "popularity" if not query else "", 24)


def home() -> dict:
    jobs = [
        ("trending", "Lagi Ramai", "", "popularity"),
        ("latest", "Update Terbaru", "", "latest"),
        ("manhwa", "Manhwa", "manhwa", "popularity"),
        ("manga", "Manga", "manga", "popularity"),
    ]
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            key: pool.submit(_list_raw, "", kind, sort, 12)
            for key, _title, kind, sort in jobs
        }
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except ComicError:
                results[key] = []
    if not any(results.values()):
        raise ComicError("Tidak ada data komik dari Shinigami saat ini.")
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
    manga_id = _require_id(manga_id)
    data = _api_get(f"/v1/manga/detail/{quote(manga_id, safe='')}")
    item = data.get("data") if isinstance(data, dict) else None
    if not isinstance(item, dict) or not item.get("manga_id"):
        raise ComicError("Komik tidak ditemukan.")
    result = _normalize_item(item)
    if not result.get("last_chapter") and item.get("latest_chapter_number") is not None:
        result["last_chapter"] = _format_number(item.get("latest_chapter_number"))
    return result


def _normalize_chapter(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    chapter_id = str(item.get("chapter_id") or "")
    if not chapter_id:
        return None
    return {
        "id": chapter_id,
        "volume": "",
        "chapter": _format_number(item.get("chapter_number")),
        "title": str(item.get("chapter_title") or "").strip(),
        "language": "id",
        "pages": 0,
        "published_at": str(item.get("release_date") or ""),
        "external": False,
        "group": "",
        "_number": float(item.get("chapter_number") or 0),
    }


def _fetch_chapters(manga_id: str) -> list[dict]:
    now = time.time()
    with _chapters_lock:
        cached = _chapters_cache.get(manga_id)
        if cached and now - cached[0] < _CHAPTERS_CACHE_TTL:
            return [dict(chapter) for chapter in cached[1]]
    raw: list[dict] = []
    cursor = None
    seen_cursors: set[str] = set()
    for _ in range(200):
        params = {"cursor": cursor} if cursor else None
        data = _api_get(f"/v1/chapter/{quote(manga_id, safe='')}/list", params)
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            break
        raw.extend(items)
        meta = data.get("meta") if isinstance(data, dict) else {}
        has_next = bool(isinstance(meta, dict) and meta.get("has_next"))
        next_cursor = meta.get("next_cursor") if isinstance(meta, dict) else None
        if not has_next or not next_cursor or next_cursor in seen_cursors:
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    best: dict[str, dict] = {}
    for item in raw:
        chapter = _normalize_chapter(item)
        if chapter:
            best[chapter["id"]] = chapter
    chapters = sorted(
        best.values(),
        key=lambda chapter: (chapter["_number"], chapter["id"]),
    )
    for chapter in chapters:
        chapter.pop("_number", None)
    with _chapters_lock:
        _chapters_cache[manga_id] = (time.time(), [dict(c) for c in chapters])
    return chapters


def chapters(manga_id: str, lang: str = "") -> dict:
    manga_id = _require_id(manga_id)
    requested = (lang or "id").strip().lower()
    if requested not in LANG_LABELS:
        raise ComicError("Bahasa tidak didukung.")
    info = detail(manga_id)
    found = _fetch_chapters(info["id"])
    return {
        "manga_id": manga_id,
        "language": "id",
        "requested_language": requested,
        "languages": ["id"],
        "chapters": found,
    }


def chapter_pages(chapter_id: str) -> dict:
    chapter_id = _require_id(chapter_id)
    data = _api_get(f"/v1/chapter/detail/{quote(chapter_id, safe='')}")
    detail = data.get("data") if isinstance(data, dict) else None
    if not isinstance(detail, dict):
        raise ComicError("Chapter tidak ditemukan di Shinigami.")
    base = str(detail.get("base_url") or CDN_FALLBACK).strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        base = CDN_FALLBACK.rstrip("/")
    chapter = detail.get("chapter") if isinstance(detail.get("chapter"), dict) else {}
    path = "/" + str(chapter.get("path") or "").strip("/")
    if path != "/":
        path += "/"
    files = chapter.get("data") if isinstance(chapter.get("data"), list) else []
    urls = [
        f"{base}{path}{name}"
        for name in files
        if isinstance(name, str) and name
    ]
    if not urls:
        raise ComicError("Shinigami tidak punya gambar untuk chapter ini.")
    return {
        "chapter_id": chapter_id,
        "pages": urls,
        "headers": dict(IMAGE_HEADERS),
    }
