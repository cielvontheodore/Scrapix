import json

import pytest

from scrapix import comic_komikcast as kc
from scrapix.comic_base import ComicError


def rsc(payload: dict) -> str:
    return '0:["$","$L1",null]\n1:["$","$L2",null,{"initialData":' + json.dumps(payload) + '}]\n'


def raw_item(slug: str, title: str, fmt: str = "manhua", **extra) -> dict:
    data = {
        "title": title,
        "slug": slug,
        "coverImage": f"https://cvr.voratoon.me/prod/{slug}.webp",
        "format": fmt,
        "type": "mirror",
        "status": "ongoing",
        "author": "Nightingale",
        "rating": 9,
        "totalChapters": "958",
        "synopsis": "Sinopsis  komik\nini",
        "releaseDate": "2019-10-20T00:00:00",
        "genres": [{"data": {"name": "Action"}}, {"data": {"name": "Fantasy"}}],
    }
    data.update(extra)
    return {
        "id": 1,
        "data": data,
        "chapters": [{"chapterIndex": 951, "data": {"index": 951}}],
    }


BROWSE = {
    "series": [
        raw_item("magic-emperor", "Magic Emperor", "manhua"),
        raw_item("nano-machine", "Nano Machine", "manhwa"),
    ],
    "seriesMeta": {"page": 1, "lastPage": 2},
}

DETAIL = {
    "series": [raw_item("magic-emperor", "Magic Emperor", "manhua")],
    "chapters": [
        {"chapterIndex": 3, "data": {"index": 3, "title": "Tiga"}, "createdAt": "2026-01-03"},
        {"chapterIndex": 2, "data": {"index": 2, "title": ""}, "createdAt": "2026-01-02"},
        {"chapterIndex": 1, "data": {"index": 1, "title": "Awal"}, "createdAt": "2026-01-01"},
        {"chapterIndex": 1, "data": {"index": 1, "title": "dup"}, "createdAt": "2026-01-01"},
    ],
}

CHAPTER = {
    "series": [raw_item("magic-emperor", "Magic Emperor", "manhua")],
    "chapter": {
        "data": {
            "images": [
                "https://cdn.voratoon.com/wp-content/img/M/Magic-Emperor/001ff/01.jpg",
                "https://cdn.voratoon.com/wp-content/img/M/Magic-Emperor/001ff/02.jpg",
            ]
        }
    },
}


def test_komikcast_home_search_and_kind_filter(monkeypatch):
    calls = []

    def fake_rsc(path, timeout=20):
        calls.append(path)
        return rsc(BROWSE)

    monkeypatch.setattr(kc, "_request_rsc", fake_rsc)
    home = kc.home()
    assert home["provider"] == "KomikCast"
    assert home["spotlight"][0]["id"] == "magic-emperor"
    assert {s["id"] for s in home["sections"]} == {"trending", "latest"}
    assert any("sort=popular" in p for p in calls) and any("sort=new" in p for p in calls)

    calls.clear()
    results = kc.search("nano", "manhwa")
    assert len(results) == 1
    item = results[0]
    assert item["id"] == "nano-machine" and item["title"] == "Nano Machine"
    assert item["kind"] == "manhwa" and item["kind_label"] == "Manhwa"
    assert item["status"] == "ongoing" and item["last_chapter"] == "951"
    assert item["year"] == 2019 and item["score"] == 9.0
    assert item["cover"] == "https://cvr.voratoon.me/prod/nano-machine.webp"
    assert item["tags"] == ["Action", "Fantasy"] and item["authors"] == ["Nightingale"]
    assert "q=nano" in calls[0]
    with pytest.raises(ComicError, match="Kategori"):
        kc.search("nano", "bad")


def test_komikcast_detail_chapters_and_cache(monkeypatch):
    kc._chapters_cache.clear()
    calls = []

    def fake_rsc(path, timeout=20):
        calls.append(path)
        if path == "/series/magic-emperor":
            return rsc(DETAIL)
        raise AssertionError(path)

    monkeypatch.setattr(kc, "_request_rsc", fake_rsc)
    detail = kc.detail("magic-emperor")
    assert detail["title"] == "Magic Emperor"
    assert detail["kind"] == "manhua" and detail["status"] == "ongoing"
    assert detail["description"] == "Sinopsis komik ini"
    assert detail["last_chapter"] == "3"

    data = kc.chapters("magic-emperor")
    assert data["language"] == "id" and data["requested_language"] == "id"
    assert [c["chapter"] for c in data["chapters"]] == ["1", "2", "3"]
    assert [c["id"] for c in data["chapters"]] == [
        "magic-emperor::1", "magic-emperor::2", "magic-emperor::3"
    ]
    assert data["chapters"][0]["title"] == "Awal"
    assert data["chapters"][0]["published_at"] == "2026-01-01"
    with pytest.raises(ComicError, match="ID komik tidak valid"):
        kc.detail("../bad")


def test_komikcast_pages_and_errors(monkeypatch):
    kc._base_state.update({"url": "https://voratoon.test", "at": 9e12})
    seen = []

    def fake_rsc(path, timeout=20):
        seen.append(path)
        if path == "/series/magic-emperor/chapter/1":
            return rsc(CHAPTER)
        if path == "/series/magic-emperor/chapter/9":
            return rsc({"series": [], "chapter": {"data": {"images": []}}})
        raise ComicError("tidak ditemukan")

    monkeypatch.setattr(kc, "_request_rsc", fake_rsc)
    pages = kc.chapter_pages("magic-emperor::1")
    assert seen == ["/series/magic-emperor/chapter/1"]
    assert pages["pages"] == [
        "https://cdn.voratoon.com/wp-content/img/M/Magic-Emperor/001ff/01.jpg",
        "https://cdn.voratoon.com/wp-content/img/M/Magic-Emperor/001ff/02.jpg",
    ]
    assert pages["headers"]["Referer"] == "https://voratoon.test/"
    with pytest.raises(ComicError, match="tidak punya gambar"):
        kc.chapter_pages("magic-emperor::9")
    with pytest.raises(ComicError, match="ID chapter tidak valid"):
        kc.chapter_pages("no-separator")
    with pytest.raises(ComicError, match="ID chapter tidak valid"):
        kc.chapter_pages("../bad::1")


def test_komikcast_base_discovery_and_invalid_response(monkeypatch):
    old = dict(kc._base_state)
    kc._base_state.update({"url": "", "at": 0.0})
    calls = []

    class Resp:
        status_code = 200
        encoding = "utf-8"
        url = "https://v3.voratoon.com/browse?page=1&sort=popular"

        def __init__(self, text):
            self.text = text

    def fake_get(url, headers=None, timeout=20, allow_redirects=True):
        calls.append((url, headers.get("RSC"), headers.get("Referer")))
        if url.startswith("https://14.voratoon.com/"):
            raise kc.requests.ConnectionError("down")
        return Resp(rsc({"series": [], "seriesMeta": {}}))

    monkeypatch.setattr(kc.requests, "get", fake_get)
    body = kc._request_rsc("/browse?page=1&sort=popular")
    assert "initialData" in body
    assert calls[0][0].startswith("https://14.voratoon.com/")
    assert calls[1][0].startswith("https://v3.voratoon.com/")
    assert calls[1][1] == "1"
    assert kc._base_state["url"] == "https://v3.voratoon.com"

    def bad_get(url, headers=None, timeout=20, allow_redirects=True):
        return Resp("<html>bukan rsc</html>")

    monkeypatch.setattr(kc.requests, "get", bad_get)
    kc._base_state.update({"url": "", "at": 0.0})
    with pytest.raises(ComicError, match="tidak valid|gagal"):
        kc._request_rsc("/browse")
    kc._base_state.update(old)
