from __future__ import annotations

import html
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, unquote, urljoin, urlparse

import requests

from .comic_base import ComicError

PROVIDER_LABEL = "KomikIndo"
BASE = "https://komikindo.sh"
UA = (
    "Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)
REQUEST_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "id-ID,id;q=0.9,en;q=0.8",
    "Referer": BASE + "/",
}
IMAGE_HEADERS = {
    "Referer": BASE + "/",
    "User-Agent": UA,
}
KINDS = {"manga": "manga", "manhwa": "manhwa", "manhua": "manhua"}
KIND_LABELS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
STATUS_MAP = {
    "berjalan": "ongoing",
    "ongoing": "ongoing",
    "tamat": "completed",
    "selesai": "completed",
    "completed": "completed",
    "hiatus": "hiatus",
}
_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
_CHAPTER_ID_RE = re.compile(r"^[^/\s?#]{1,220}$")
_TAG_RE = re.compile(r"<[^>]+>", re.S)
_WS_RE = re.compile(r"\s+")
_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][-a-zA-Z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""",
    re.S,
)
_CACHE_TTL = 300
_detail_cache: dict[str, tuple[float, dict, list[dict]]] = {}
_detail_lock = threading.Lock()


def _clean(text: str) -> str:
    value = html.unescape(_TAG_RE.sub(" ", text or ""))
    return _WS_RE.sub(" ", value).strip()


def _attrs(tag: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for match in _ATTR_RE.finditer(tag or ""):
        key = match.group(1).lower()
        raw = match.group(2) if match.group(2) is not None else match.group(3)
        result[key] = html.unescape(raw or "")
    return result


def _image_src(tag: str) -> str:
    attrs = _attrs(tag)
    for key in ("data-lazy-src", "data-src", "src"):
        value = str(attrs.get(key) or "").strip()
        if value and not value.startswith("data:"):
            return urljoin(BASE + "/", value)
    return ""


def _get(path: str, params=None, timeout: int = 20) -> str:
    url = urljoin(BASE + "/", path.lstrip("/"))
    try:
        resp = requests.get(url, params=params, headers=REQUEST_HEADERS, timeout=timeout)
    except requests.RequestException as exc:
        raise ComicError(f"Koneksi ke KomikIndo gagal: {exc}") from exc
    resp.encoding = "utf-8"
    body = resp.text or ""
    lower = body[:3000].lower()
    if resp.status_code in (403, 429, 503) or "just a moment" in lower or "cf-chl" in lower:
        raise ComicError("KomikIndo sedang memblokir akses (Cloudflare/rate limit). Coba lagi atau pindah sumber.")
    if resp.status_code == 404:
        raise ComicError("Komik atau chapter tidak ditemukan di KomikIndo.")
    if resp.status_code >= 400:
        raise ComicError(f"KomikIndo error HTTP {resp.status_code}")
    return body


def _normalize_kind(value) -> str:
    text = str(value or "").strip().lower()
    return text if text in KINDS else "manga"


def _normalize_status(value) -> str:
    text = str(value or "").strip().lower()
    for key, mapped in STATUS_MAP.items():
        if key in text:
            return mapped
    return ""


def _normalize_card(article_attrs: str, article_body: str) -> dict | None:
    attrs = _attrs(article_attrs)
    kind = _normalize_kind(attrs.get("data-kind"))
    heading = re.search(
        r"<h3[^>]*>.*?<a\b[^>]*href=[\"']([^\"']+)[\"'][^>]*>(.*?)</a>",
        article_body,
        re.S,
    )
    if not heading:
        return None
    link = html.unescape(heading.group(1)).strip()
    title = _clean(heading.group(2))
    if not title:
        return None
    match = re.search(r"/komik/([^/?#]+)/?", urlparse(link).path)
    if not match:
        return None
    slug = unquote(match.group(1)).strip()
    if not slug or not _SLUG_RE.fullmatch(slug):
        return None
    img_match = re.search(r"<img\b[^>]*>", article_body, re.S)
    cover = _image_src(img_match.group(0)) if img_match else ""
    kind_text = re.search(r"<small[^>]*class=[\"'][^\"']*k3-kind[^\"']*[\"'][^>]*>(.*?)</small>", article_body, re.S)
    status = _normalize_status(_clean(kind_text.group(1))) if kind_text else ""
    chapter_match = re.search(
        r"<a\b[^>]*class=[\"'][^\"']*k3-ch[^\"']*[\"'][^>]*>(.*?)</a>",
        article_body,
        re.S,
    )
    last_chapter = _clean(chapter_match.group(1)) if chapter_match else ""
    if last_chapter:
        last_chapter = re.sub(r"^(?:Ch\.|Chapter)\s*", "", last_chapter, flags=re.I).strip()
    score_match = re.search(
        r"<span[^>]*class=[\"'][^\"']*k3-score[^\"']*[\"'][^>]*>(.*?)</span>",
        article_body,
        re.S,
    )
    score = None
    if score_match:
        nums = re.findall(r"\d+(?:\.\d+)?", _clean(score_match.group(1)))
        if nums:
            try:
                value = float(nums[-1])
                score = value if value > 0 else None
            except ValueError:
                score = None
    return {
        "id": slug,
        "title": title,
        "cover": cover,
        "cover_small": cover,
        "description": "",
        "year": None,
        "status": status,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": {"manga": "ja", "manhwa": "ko", "manhua": "zh"}.get(kind, ""),
        "tags": [],
        "authors": [],
        "languages": ["id"],
        "last_chapter": last_chapter,
        "last_volume": "",
        "content_rating": "safe",
        "score": score,
    }


def _parse_cards(body: str) -> list[dict]:
    items: list[dict] = []
    seen: set[str] = set()
    for match in re.finditer(r"<article\b([^>]*)>(.*?)</article>", body or "", re.S):
        if "k3-card" not in match.group(1):
            continue
        item = _normalize_card(match.group(1), match.group(2))
        if not item or item["id"] in seen:
            continue
        seen.add(item["id"])
        items.append(item)
    return items


def _listing_cards(path: str, params=None) -> list[dict]:
    return _parse_cards(_get(path, params=params))


def search(query: str = "", kind: str = "") -> list[dict]:
    query = (query or "").strip()[:100]
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise ComicError("Kategori komik tidak valid.")
    if query:
        items = _parse_cards(_get("/", params={"s": query}))
    elif kind:
        items = _listing_cards(f"/{kind}/")
    else:
        items = _listing_cards("/daftar-manga/", params={"order": "popular"})
    if kind:
        items = [item for item in items if item.get("kind") == kind]
    return items[:24]


def home() -> dict:
    jobs = [
        ("trending", "Lagi Ramai", "/daftar-manga/", {"order": "popular"}),
        ("latest", "Update Terbaru", "/daftar-manga/", {"order": "update"}),
        ("manhwa", "Manhwa", "/manhwa/", None),
        ("manga", "Manga", "/manga/", None),
    ]
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            key: pool.submit(_listing_cards, path, params)
            for key, _title, path, params in jobs
        }
        for key, future in futures.items():
            try:
                results[key] = future.result()[:12]
            except ComicError:
                results[key] = []
    if not any(results.values()):
        raise ComicError("Tidak ada data komik dari KomikIndo saat ini.")
    sections = []
    for key, title, _path, _params in jobs:
        items = results.get(key) or []
        if items:
            sections.append({"id": key, "title": title, "items": items})
    return {
        "provider": PROVIDER_LABEL,
        "spotlight": (results.get("trending") or [])[:5],
        "sections": sections,
    }


def _chapter_sort_key(chapter: dict):
    match = re.search(r"\d+(?:\.\d+)?", chapter.get("chapter") or "")
    if match:
        try:
            return (0, float(match.group(0)), chapter.get("chapter") or "", chapter.get("id") or "")
        except ValueError:
            pass
    return (1, 0.0, chapter.get("chapter") or "", chapter.get("id") or "")


def _parse_chapters(body: str) -> list[dict]:
    start = body.find('id="chapter_list"')
    segment = body[start:] if start >= 0 else body
    found: dict[str, dict] = {}
    for match in re.finditer(
        r"<span[^>]*class=[\"'][^\"']*lchx[^\"']*[\"'][^>]*>\s*<a\b([^>]*)>(.*?)</a>",
        segment,
        re.S,
    ):
        attrs = _attrs(match.group(1))
        href = str(attrs.get("href") or "").strip()
        if not href:
            continue
        path = urlparse(href).path.rstrip("/")
        raw_id = unquote(path.rsplit("/", 1)[-1]).strip()
        if not raw_id or not _CHAPTER_ID_RE.fullmatch(raw_id):
            continue
        label = _clean(match.group(2))
        match_num = re.search(r"Chapter\s+(.+)$", label, flags=re.I)
        chapter_no = (match_num.group(1) if match_num else label).strip()
        if not chapter_no:
            chapter_no = raw_id
        found.setdefault(
            raw_id,
            {
                "id": raw_id,
                "volume": "",
                "chapter": chapter_no,
                "title": "",
                "language": "id",
                "pages": 0,
                "published_at": "",
                "external": False,
                "group": "",
            },
        )
    return sorted(found.values(), key=_chapter_sort_key)


def _fetch_detail(manga_id: str) -> tuple[dict, list[dict]]:
    slug = str(manga_id or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ComicError("ID komik tidak valid.")
    now = time.time()
    with _detail_lock:
        cached = _detail_cache.get(slug)
        if cached and now - cached[0] < _CACHE_TTL:
            return dict(cached[1]), [dict(ch) for ch in cached[2]]
    body = _get(f"/komik/{quote(slug, safe='')}/")
    title_match = re.search(r"<h1[^>]*id=[\"']ks-series-title[\"'][^>]*>(.*?)</h1>", body, re.S)
    if not title_match:
        title_match = re.search(r"<h1[^>]*class=[\"'][^\"']*entry-title[^\"']*[\"'][^>]*>(.*?)</h1>", body, re.S)
    if not title_match:
        raise ComicError("Komik tidak ditemukan di KomikIndo.")
    title = _clean(title_match.group(1))
    title = re.sub(r"^Komik\s+", "", title, flags=re.I).strip() or "Untitled"
    cover = ""
    volume = re.search(r"<div[^>]*class=[\"'][^\"']*ks-volume[^\"']*[\"'][^>]*>(.*?)</div>", body, re.S)
    if volume:
        img = re.search(r"<img\b[^>]*>", volume.group(1), re.S)
        if img:
            cover = _image_src(img.group(0))
    if not cover:
        meta = re.search(
            r"<meta[^>]+(?:property|name)=[\"']og:image[\"'][^>]*>",
            body,
            re.S,
        )
        if meta:
            cover = _attrs(meta.group(0)).get("content", "")
            if cover:
                cover = urljoin(BASE + "/", cover)
    kicker = re.search(r"<div[^>]*class=[\"'][^\"']*ks-kicker[^\"']*[\"'][^>]*>\s*<a\b[^>]*>(.*?)</a>", body, re.S)
    kind = _normalize_kind(_clean(kicker.group(1)) if kicker else "")
    status_match = re.search(r"<span[^>]*class=[\"'][^\"']*ks-status[^\"']*[\"'][^>]*>(.*?)</span>", body, re.S)
    status = _normalize_status(_clean(status_match.group(1))) if status_match else ""
    genres: list[str] = []
    genres_block = re.search(r"<div[^>]*class=[\"'][^\"']*ks-genres[^\"']*[\"'][^>]*>(.*?)</div>", body, re.S)
    if genres_block:
        for anchor in re.finditer(r"<a\b([^>]*)>(.*?)</a>", genres_block.group(1), re.S):
            attrs = _attrs(anchor.group(1))
            name = _clean(anchor.group(2)) or str(attrs.get("title") or "").strip()
            if name and name not in genres:
                genres.append(name)
    authors: list[str] = []
    credits = re.search(r"<p[^>]*class=[\"'][^\"']*ks-credits[^\"']*[\"'][^>]*>(.*?)</p>", body, re.S)
    if credits:
        raw_credits = _clean(credits.group(1))
        if raw_credits:
            parts = re.split(r"\s*×\s*", raw_credits) if "×" in raw_credits else [raw_credits]
            authors = [part.strip() for part in parts if part.strip()][:3]
    description = ""
    intro_start = body.find('class="ks-intro"')
    if intro_start >= 0:
        open_end = body.find(">", intro_start)
        tail = body[open_end + 1:] if open_end >= 0 else ""
        end_candidates = [
            tail.find('<div class="ks-actions"'),
            tail.find('<div id="chapter_list"'),
            tail.find('<div class="ks-list"'),
        ]
        ends = [pos for pos in end_candidates if pos > 0]
        intro_html = tail[:min(ends)] if ends else tail[:6000]
        description = _clean(intro_html)
        description = re.sub(r"\s*Selengkapnya\s*$", "", description, flags=re.I).strip()[:1600]
    chapters = _parse_chapters(body)
    last_chapter = chapters[-1]["chapter"] if chapters else ""
    item = {
        "id": slug,
        "title": title,
        "cover": cover,
        "cover_small": cover,
        "description": description,
        "year": None,
        "status": status,
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": {"manga": "ja", "manhwa": "ko", "manhua": "zh"}.get(kind, ""),
        "tags": genres[:10],
        "authors": authors,
        "languages": ["id"],
        "last_chapter": last_chapter,
        "last_volume": "",
        "content_rating": "safe",
        "score": None,
    }
    with _detail_lock:
        _detail_cache[slug] = (time.time(), dict(item), [dict(ch) for ch in chapters])
    return item, chapters


def detail(manga_id: str) -> dict:
    item, _chapters = _fetch_detail(manga_id)
    return item


def chapters(manga_id: str, lang: str = "") -> dict:
    slug = str(manga_id or "").strip()
    if not _SLUG_RE.fullmatch(slug):
        raise ComicError("ID komik tidak valid.")
    item, found = _fetch_detail(slug)
    requested = (lang or "id").strip().lower()
    return {
        "manga_id": slug,
        "language": "id",
        "requested_language": requested,
        "languages": ["id"],
        "chapters": found,
    }


def chapter_pages(chapter_id: str) -> dict:
    raw_id = unquote(str(chapter_id or "").strip())
    if not _CHAPTER_ID_RE.fullmatch(raw_id):
        raise ComicError("ID chapter tidak valid.")
    body = _get(f"/{quote(raw_id, safe='')}/")
    urls: list[str] = []
    for match in re.finditer(r"<img\b[^>]*>", body, re.S):
        tag = match.group(0)
        attrs = _attrs(tag)
        alt = str(attrs.get("alt") or "")
        title = str(attrs.get("title") or "")
        if "halaman" not in alt.lower() and "halaman" not in title.lower():
            continue
        src = _image_src(tag)
        if src and src not in urls:
            urls.append(src)
    if not urls:
        raise ComicError("KomikIndo tidak punya gambar untuk chapter ini.")
    return {
        "chapter_id": raw_id,
        "pages": urls,
        "headers": dict(IMAGE_HEADERS),
    }
