from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlencode, urljoin, urlparse

import requests

from .comic_base import ComicError

PROVIDER_LABEL = "KomikCast"
BASE = "https://14.voratoon.com"
BASE_CANDIDATES = (
    "https://14.voratoon.com",
    "https://v3.voratoon.com",
    "https://v2.voratoon.com",
    "https://v1.voratoon.com",
    "https://voratoon.co",
)
UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
REQUEST_HEADERS = {
    "User-Agent": UA,
    "Accept": "*/*",
    "Accept-Language": "id-ID,id;q=0.9,en-US;q=0.8,en;q=0.7",
    "RSC": "1",
}
IMAGE_HEADERS = {
    "Referer": BASE + "/",
    "Origin": BASE,
    "User-Agent": UA,
}
KINDS = {"manga": "manga", "manhwa": "manhwa", "manhua": "manhua"}
KIND_LABELS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
STATUS_MAP = {
    "ongoing": "ongoing",
    "on going": "ongoing",
    "completed": "completed",
    "complete": "completed",
    "hiatus": "hiatus",
    "cancelled": "cancelled",
    "canceled": "cancelled",
}
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,200}$")
_BASE_TTL = 900
_CHAPTERS_TTL = 300
_base_state = {"url": "", "at": 0.0}
_base_lock = threading.Lock()
_chapters_cache: dict[str, tuple[float, list[dict]]] = {}
_chapters_lock = threading.Lock()
_WS_RE = re.compile(r"\s+")


def _clean_text(value) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()


def _format_number(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value).strip()
    if number.is_integer():
        return str(int(number))
    return ("%s" % number).rstrip("0").rstrip(".")


def _origin(url: str) -> str:
    parsed = urlparse(url or "")
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return ""


def _request_rsc(path: str, timeout: int = 20) -> str:
    with _base_lock:
        cached = _base_state["url"]
        cached_at = _base_state["at"]
    candidates: list[str] = []
    if cached and time.time() - cached_at < _BASE_TTL:
        candidates.append(cached)
    for item in BASE_CANDIDATES:
        if item not in candidates:
            candidates.append(item)
    last_error = "tidak diketahui"
    for base in candidates:
        url = base.rstrip("/") + path
        headers = dict(REQUEST_HEADERS)
        headers["Referer"] = base.rstrip("/") + "/"
        try:
            resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        except requests.RequestException as exc:
            last_error = str(exc)
            continue
        resp.encoding = "utf-8"
        body = resp.text or ""
        if resp.status_code in (403, 429, 503):
            last_error = f"HTTP {resp.status_code}"
            continue
        if resp.status_code == 404:
            raise ComicError("Komik atau chapter tidak ditemukan di KomikCast.")
        if resp.status_code >= 400:
            last_error = f"HTTP {resp.status_code}"
            continue
        if '"initialData":' not in body:
            last_error = "respons bukan halaman komik"
            continue
        actual = _origin(getattr(resp, "url", "") or url) or base
        with _base_lock:
            _base_state["url"] = actual
            _base_state["at"] = time.time()
        return body
    raise ComicError(
        "Koneksi ke KomikCast gagal atau situs sedang memblokir akses "
        f"({last_error}). Coba lagi atau pindah sumber."
    )


def _extract_initial_data(body: str, predicate) -> dict:
    decoder = json.JSONDecoder()
    pos = 0
    while True:
        idx = body.find('"initialData":', pos)
        if idx < 0:
            break
        start = idx + len('"initialData":')
        try:
            value, end = decoder.raw_decode(body, start)
        except (ValueError, TypeError):
            pos = start
            continue
        if isinstance(value, dict) and predicate(value):
            return value
        pos = max(end, start)
    raise ComicError("Respons KomikCast tidak valid.")


def _normalize_kind(value) -> str:
    text = str(value or "").strip().lower()
    if text in KINDS:
        return text
    if "manhwa" in text:
        return "manhwa"
    if "manhua" in text or "donghua" in text:
        return "manhua"
    return "manga"


def _normalize_status(value) -> str:
    key = str(value or "").strip().lower()
    return STATUS_MAP.get(key, "")


def _normalize_item(raw: dict) -> dict | None:
    if not isinstance(raw, dict):
        return None
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    slug = str(data.get("slug") or "").strip()
    if not slug or not _SLUG_RE.fullmatch(slug):
        return None
    title = _clean_text(data.get("title")) or "Untitled"
    cover = str(data.get("coverImage") or data.get("cover") or "").strip()
    if cover and not cover.startswith(("http://", "https://")):
        cover = urljoin(BASE + "/", cover)
    kind = _normalize_kind(data.get("format") or data.get("type"))
    status = _normalize_status(data.get("status"))
    year = None
    release = str(data.get("releaseDate") or "")
    year_match = re.match(r"(\d{4})", release)
    if year_match:
        year = int(year_match.group(1))
    genres: list[str] = []
    for genre in data.get("genres") or []:
        if not isinstance(genre, dict):
            continue
        name = ""
        nested = genre.get("data")
        if isinstance(nested, dict):
            name = str(nested.get("name") or "")
        if not name:
            name = str(genre.get("name") or "")
        name = _clean_text(name)
        if name and name not in genres:
            genres.append(name)
    author = _clean_text(data.get("author"))
    authors = [author] if author else []
    score = None
    try:
        rating = float(data.get("rating")) if data.get("rating") not in (None, "") else 0.0
        score = rating if rating > 0 else None
    except (TypeError, ValueError):
        score = None
    description = _clean_text(data.get("synopsis"))[:1600]
    chapters = raw.get("chapters") if isinstance(raw.get("chapters"), list) else []
    last_chapter = _format_number(data.get("totalChapters"))
    if chapters:
        latest = _normalize_chapter(chapters[0], slug)
        if latest:
            last_chapter = latest["chapter"]
    return {
        "id": slug,
        "title": title,
        "cover": cover,
        "cover_small": cover,
        "description": description,
        "year": year,
        "status": status,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": {"manga": "ja", "manhwa": "ko", "manhua": "zh"}.get(kind, ""),
        "tags": genres[:10],
        "authors": authors[:3],
        "languages": ["id"],
        "last_chapter": last_chapter,
        "last_volume": "",
        "content_rating": "safe",
        "score": score,
    }


def _normalize_chapter(raw: dict, slug: str) -> dict | None:
    if not isinstance(raw, dict):
        return None
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    index = raw.get("chapterIndex")
    if index is None:
        index = data.get("index")
    number = _format_number(index)
    if not number:
        return None
    return {
        "id": f"{slug}::{number}",
        "volume": "",
        "chapter": number,
        "title": _clean_text(data.get("title")),
        "language": "id",
        "pages": 0,
        "published_at": str(raw.get("createdAt") or raw.get("updatedAt") or ""),
        "external": False,
        "group": "",
    }


def _chapter_sort_key(chapter: dict):
    text = str(chapter.get("chapter") or "")
    try:
        return (0, float(text), text)
    except ValueError:
        return (1, 0.0, text)


def _parse_chapters(raw_chapters: list, slug: str) -> list[dict]:
    best: dict[str, dict] = {}
    for raw in raw_chapters or []:
        chapter = _normalize_chapter(raw, slug)
        if chapter and chapter["id"] not in best:
            best[chapter["id"]] = chapter
    return sorted(best.values(), key=_chapter_sort_key)


def _browse(query: str, kind: str, sort: str, limit: int) -> list[dict]:
    params = {"page": "1"}
    if sort:
        params["sort"] = sort
    if query:
        params["q"] = query
    path = "/browse?" + urlencode(params)
    body = _request_rsc(path)
    data = _extract_initial_data(
        body,
        lambda value: "series" in value and "chapter" not in value,
    )
    items: list[dict] = []
    seen: set[str] = set()
    for raw in data.get("series") or []:
        item = _normalize_item(raw)
        if not item or item["id"] in seen:
            continue
        if kind and item["kind"] != kind:
            continue
        seen.add(item["id"])
        items.append(item)
        if len(items) >= limit:
            break
    return items


def search(query: str = "", kind: str = "") -> list[dict]:
    query = (query or "").strip()[:100]
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise ComicError("Kategori komik tidak valid.")
    return _browse(query, kind, "popular", 24)


def home() -> dict:
    jobs = [
        ("trending", "Lagi Ramai", "popular"),
        ("latest", "Update Terbaru", "new"),
    ]
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = {
            key: pool.submit(_browse, "", "", sort, 12)
            for key, _title, sort in jobs
        }
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except ComicError:
                results[key] = []
    if not any(results.values()):
        raise ComicError("Tidak ada data komik dari KomikCast saat ini.")
    sections = []
    for key, title, _sort in jobs:
        items = results.get(key) or []
        if items:
            sections.append({"id": key, "title": title, "items": items})
    return {
        "provider": PROVIDER_LABEL,
        "spotlight": (results.get("trending") or [])[:5],
        "sections": sections,
    }


def _series_data(slug: str, *, with_chapters: bool) -> tuple[dict, list[dict]]:
    body = _request_rsc(f"/series/{quote(slug, safe='')}")
    if with_chapters:
        data = _extract_initial_data(
            body,
            lambda value: "series" in value and "chapters" in value and "chapter" not in value,
        )
    else:
        data = _extract_initial_data(
            body,
            lambda value: "series" in value and "chapter" not in value,
        )
    series = data.get("series") if isinstance(data.get("series"), list) else []
    if not series:
        raise ComicError("Komik tidak ditemukan di KomikCast.")
    item = _normalize_item(series[0])
    if not item:
        raise ComicError("Komik tidak ditemukan di KomikCast.")
    chapters = _parse_chapters(data.get("chapters") or [], slug)
    if chapters:
        item["last_chapter"] = chapters[-1]["chapter"]
    return item, chapters


def detail(manga_id: str) -> dict:
    slug = str(manga_id or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ComicError("ID komik tidak valid.")
    item, _chapters = _series_data(slug, with_chapters=False)
    return item


def _fetch_chapters(slug: str) -> list[dict]:
    now = time.time()
    with _chapters_lock:
        cached = _chapters_cache.get(slug)
        if cached and now - cached[0] < _CHAPTERS_TTL:
            return [dict(chapter) for chapter in cached[1]]
    _item, chapters = _series_data(slug, with_chapters=True)
    with _chapters_lock:
        _chapters_cache[slug] = (time.time(), [dict(chapter) for chapter in chapters])
    return chapters


def chapters(manga_id: str, lang: str = "") -> dict:
    slug = str(manga_id or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ComicError("ID komik tidak valid.")
    _item, found = _series_data(slug, with_chapters=True)
    with _chapters_lock:
        _chapters_cache[slug] = (time.time(), [dict(chapter) for chapter in found])
    requested = (lang or "id").strip().lower()
    return {
        "manga_id": slug,
        "language": "id",
        "requested_language": requested,
        "languages": ["id"],
        "chapters": found,
    }


def chapter_pages(chapter_id: str) -> dict:
    raw_id = str(chapter_id or "").strip()
    if "::" not in raw_id:
        raise ComicError("ID chapter tidak valid.")
    slug, number = raw_id.split("::", 1)
    if not _SLUG_RE.fullmatch(slug) or not re.fullmatch(r"\d+(?:\.\d+)?", number):
        raise ComicError("ID chapter tidak valid.")
    body = _request_rsc(
        f"/series/{quote(slug, safe='')}/chapter/{quote(number, safe='')}"
    )
    data = _extract_initial_data(body, lambda value: "chapter" in value)
    chapter = data.get("chapter") if isinstance(data.get("chapter"), dict) else {}
    chapter_data = chapter.get("data") if isinstance(chapter.get("data"), dict) else {}
    images = chapter_data.get("images")
    if not isinstance(images, list) or not images:
        data_images = chapter_data.get("dataImages")
        if isinstance(data_images, dict):
            images = list(data_images.values())
    urls: list[str] = []
    for image in images or []:
        if not isinstance(image, str) or not image.strip():
            continue
        url = urljoin(BASE + "/", image.strip())
        if url.startswith(("http://", "https://")) and url not in urls:
            urls.append(url)
    if not urls:
        raise ComicError("KomikCast tidak punya gambar untuk chapter ini.")
    with _base_lock:
        base = _base_state["url"] or BASE
    headers = {
        "Referer": base.rstrip("/") + "/",
        "Origin": base.rstrip("/"),
        "User-Agent": UA,
    }
    return {
        "chapter_id": raw_id,
        "pages": urls,
        "headers": headers,
    }
