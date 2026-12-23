from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

import requests

PROVIDER_LABEL = "MangaDex"
BASE = "https://api.mangadex.org"
COVER_BASE = "https://uploads.mangadex.org"
UA = "Scrapix/0.2 (local comic reader; +https://github.com/cielvontheodore/Scrapix)"

KINDS = {"manga": ["ja"], "manhwa": ["ko"], "manhua": ["zh", "zh-hk"]}
KIND_LABELS = {"manga": "Manga", "manhwa": "Manhwa", "manhua": "Manhua"}
LANG_LABELS = {"id": "Indonesia", "en": "English"}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


class ComicError(Exception):
    """User-facing comic provider error."""


def _require_id(value: str) -> str:
    text = str(value or "").strip()
    if not _ID_RE.fullmatch(text):
        raise ComicError("ID komik tidak valid.")
    return text


def _api_get(path: str, params=None) -> dict:
    try:
        resp = requests.get(
            BASE + path,
            params=params,
            headers={"User-Agent": UA, "Accept": "application/json"},
            timeout=20,
        )
    except requests.RequestException as exc:
        raise ComicError(f"Koneksi ke MangaDex gagal: {exc}") from exc
    if resp.status_code == 429:
        retry = resp.headers.get("Retry-After") or "sebentar"
        raise ComicError(f"MangaDex kena rate limit. Coba lagi dalam {retry} detik.")
    if resp.status_code >= 400:
        raise ComicError(f"MangaDex error HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as exc:
        raise ComicError("Respons MangaDex tidak valid.") from exc
    if not isinstance(data, dict):
        raise ComicError("Respons MangaDex tidak valid.")
    if data.get("result") == "error":
        errors = data.get("errors") or []
        detail = ""
        if errors and isinstance(errors[0], dict):
            detail = str(errors[0].get("detail") or errors[0].get("title") or "")
        raise ComicError(f"MangaDex error: {detail or 'permintaan gagal'}")
    return data


def _pick_localized(mapping, prefs=("id", "en")) -> str:
    if not isinstance(mapping, dict):
        return ""
    for key in prefs:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for value in mapping.values():
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _pick_title(attrs: dict) -> str:
    title = _pick_localized(attrs.get("title"), ("id", "en"))
    if title:
        return title
    for alt in attrs.get("altTitles") or []:
        candidate = _pick_localized(alt, ("id", "en", "ja", "ko", "zh"))
        if candidate:
            return candidate
    return "Untitled"


def _kind_for_language(original_language: str) -> str:
    value = str(original_language or "").lower()
    if value == "ko":
        return "manhwa"
    if value in ("zh", "zh-hk", "zh-hant"):
        return "manhua"
    return "manga"


def _normalize_manga(item: dict) -> dict:
    attrs = item.get("attributes") or {}
    manga_id = str(item.get("id") or "")
    cover_file = ""
    authors: list[str] = []
    for rel in item.get("relationships") or []:
        if not isinstance(rel, dict):
            continue
        rel_type = rel.get("type")
        rel_attrs = rel.get("attributes") or {}
        if rel_type == "cover_art":
            cover_file = str(rel_attrs.get("fileName") or cover_file)
        elif rel_type == "author":
            name = rel_attrs.get("name")
            if isinstance(name, str) and name.strip() and name.strip() not in authors:
                authors.append(name.strip())
    cover = (
        f"{COVER_BASE}/covers/{manga_id}/{cover_file}"
        if manga_id and cover_file
        else ""
    )
    cover_small = cover + ".256.jpg" if cover else ""
    if cover:
        cover = cover + ".512.jpg"
    original = str(attrs.get("originalLanguage") or "").lower()
    kind = _kind_for_language(original)
    tags: list[str] = []
    for tag in attrs.get("tags") or []:
        if not isinstance(tag, dict):
            continue
        name = _pick_localized((tag.get("attributes") or {}).get("name"), ("en", "id"))
        if name and name not in tags:
            tags.append(name)
    available = attrs.get("availableTranslatedLanguages") or []
    languages = [lang for lang in ("id", "en") if lang in available]
    description = _pick_localized(attrs.get("description"), ("id", "en"))
    description = re.sub(r"\s+", " ", description).strip()[:1600]
    return {
        "id": manga_id,
        "title": _pick_title(attrs),
        "cover": cover,
        "cover_small": cover_small,
        "description": description,
        "year": attrs.get("year") if isinstance(attrs.get("year"), int) else None,
        "status": str(attrs.get("status") or ""),
        "kind": kind,
        "kind_label": KIND_LABELS[kind],
        "original_language": original,
        "tags": tags[:10],
        "authors": authors[:3],
        "languages": languages,
        "last_chapter": str(attrs.get("lastChapter") or ""),
        "last_volume": str(attrs.get("lastVolume") or ""),
        "content_rating": str(attrs.get("contentRating") or ""),
    }


def _manga_params(query: str, kind: str, order: str, limit: int) -> list[tuple[str, str]]:
    params: list[tuple[str, str]] = [
        ("limit", str(limit)),
        ("offset", "0"),
        ("includes[]", "cover_art"),
        ("includes[]", "author"),
        ("includes[]", "artist"),
        ("hasAvailableChapters", "true"),
        ("contentRating[]", "safe"),
        ("contentRating[]", "suggestive"),
        ("availableTranslatedLanguage[]", "id"),
        ("availableTranslatedLanguage[]", "en"),
        (f"order[{order}]", "desc"),
    ]
    if query:
        params.append(("title", query))
    if kind:
        if kind not in KINDS:
            raise ComicError("Kategori komik tidak valid.")
        for language in KINDS[kind]:
            params.append(("originalLanguage[]", language))
    return params


def _search_raw(query: str, kind: str, order: str, limit: int) -> list[dict]:
    data = _api_get("/manga", _manga_params(query, kind, order, limit))
    items = data.get("data") or []
    return [
        _normalize_manga(item)
        for item in items
        if isinstance(item, dict) and item.get("id")
    ][:limit]


def search(query: str = "", kind: str = "") -> list[dict]:
    query = (query or "").strip()[:100]
    kind = (kind or "").strip().lower()
    if kind and kind not in KINDS:
        raise ComicError("Kategori komik tidak valid.")
    order = "relevance" if query else "followedCount"
    return _search_raw(query, kind, order, 24)


def home() -> dict:
    jobs = [
        ("trending", "Lagi Ramai", "", "followedCount"),
        ("latest", "Update Terbaru", "", "latestUploadedChapter"),
        ("manhwa", "Manhwa", "manhwa", "followedCount"),
        ("manga", "Manga", "manga", "followedCount"),
    ]
    results: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {
            key: pool.submit(_search_raw, "", kind, order, 12)
            for key, _title, kind, order in jobs
        }
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except ComicError:
                results[key] = []
    if not any(results.values()):
        raise ComicError("Tidak ada data komik dari MangaDex saat ini.")
    sections = []
    for key, title, _kind, _order in jobs:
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
    data = _api_get(
        f"/manga/{manga_id}",
        [
            ("includes[]", "cover_art"),
            ("includes[]", "author"),
            ("includes[]", "artist"),
        ],
    )
    item = data.get("data")
    if not isinstance(item, dict) or not item.get("id"):
        raise ComicError("Komik tidak ditemukan.")
    result = _normalize_manga(item)
    if result.get("content_rating") in ("erotica", "pornographic"):
        raise ComicError("Konten tidak didukung.")
    return result


def _normalize_chapter(item: dict) -> dict | None:
    if item.get("type") not in (None, "chapter"):
        return None
    attrs = item.get("attributes") or {}
    groups: list[str] = []
    for rel in item.get("relationships") or []:
        if isinstance(rel, dict) and rel.get("type") == "scanlation_group":
            name = (rel.get("attributes") or {}).get("name")
            if isinstance(name, str) and name.strip() and name.strip() not in groups:
                groups.append(name.strip())
    return {
        "id": str(item.get("id") or ""),
        "volume": str(attrs.get("volume") or ""),
        "chapter": str(attrs.get("chapter") or ""),
        "title": str(attrs.get("title") or "").strip(),
        "language": str(attrs.get("translatedLanguage") or ""),
        "pages": int(attrs.get("pages") or 0),
        "published_at": str(attrs.get("readableAt") or attrs.get("publishAt") or ""),
        "external": bool(attrs.get("externalUrl")),
        "group": ", ".join(groups[:2]),
    }


def _fetch_chapters(manga_id: str, language: str) -> list[dict]:
    raw: list[dict] = []
    offset = 0
    limit = 100
    for _ in range(5):
        params = [
            ("limit", str(limit)),
            ("offset", str(offset)),
            ("translatedLanguage[]", language),
            ("order[chapter]", "asc"),
            ("includes[]", "scanlation_group"),
        ]
        data = _api_get(f"/manga/{manga_id}/feed", params)
        raw.extend(data.get("data") or [])
        total = int(data.get("total") or 0)
        if not data.get("data") or offset + limit >= total:
            break
        offset += limit
    best: dict[tuple[str, str], dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        chapter = _normalize_chapter(item)
        if not chapter or not chapter["id"] or chapter["external"]:
            continue
        key = (chapter["volume"], chapter["chapter"])
        if not chapter["chapter"] and not chapter["title"]:
            key = (chapter["volume"], chapter["id"])
        existing = best.get(key)
        if existing is None or chapter["published_at"] > existing["published_at"]:
            best[key] = chapter

    def sort_key(chapter: dict):
        match = re.match(r"\d+(?:\.\d+)?", chapter["chapter"])
        return (
            float(match.group(0)) if match else float("inf"),
            chapter["chapter"],
            chapter["id"],
        )

    return sorted(best.values(), key=sort_key)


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
    found = _fetch_chapters(manga_id, target)
    actual = target
    if not found and target != "en":
        found = _fetch_chapters(manga_id, "en")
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
    data = _api_get(f"/at-home/server/{chapter_id}")
    base = str(data.get("baseUrl") or "").rstrip("/")
    chapter = data.get("chapter") or {}
    page_hash = str(chapter.get("hash") or "")
    saver = chapter.get("dataSaver") or []
    original = chapter.get("data") or []
    if not base.startswith(("http://", "https://")) or not page_hash:
        raise ComicError("Server gambar MangaDex tidak valid.")
    if saver:
        names = saver
        quality = "data-saver"
    elif original:
        names = original
        quality = "data"
    else:
        raise ComicError("Chapter tidak punya halaman gambar.")
    urls = [
        f"{base}/{quality}/{page_hash}/{name}"
        for name in names
        if isinstance(name, str) and name
    ]
    if not urls:
        raise ComicError("Chapter tidak punya halaman gambar.")
    return {
        "chapter_id": chapter_id,
        "pages": urls,
        "headers": {"Referer": "https://mangadex.org/"},
    }
