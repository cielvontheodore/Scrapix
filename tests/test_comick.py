import pytest

from scrapix import comic
from scrapix import comic_comick as ck

HID = "xu2nKanZ"


def search_item(**overrides):
    item = {
        "id": 20160,
        "hid": HID,
        "slug": "00-sono-bisque-doll-wa-koi-wo-suru",
        "title": "Sono Bisque Doll wa Koi o suru",
        "rating": "8.8",
        "bayesian_rating": "8.77",
        "desc": "A cosplay story.",
        "status": 2,
        "last_chapter": 115.5,
        "year": 2018,
        "country": "jp",
        "content_rating": "suggestive",
        "genres": [244, 251],
        "md_covers": [{"b2key": "YgYxzR.jpg", "is_primary": True}],
    }
    item.update(overrides)
    return item


def test_search_normalizes_comick_item(monkeypatch):
    captured = {}

    def fake_get(path, params=None):
        captured["path"] = path
        captured["params"] = list(params or [])
        return [search_item()]

    monkeypatch.setattr(ck, "_api_get", fake_get)
    monkeypatch.setattr(ck, "_genre_map", lambda: {244: "Action", 251: "Drama"})
    results = ck.search("sono", "manhwa")
    assert results[0]["id"] == HID and results[0]["title"].startswith("Sono")
    assert results[0]["cover"] == "https://meo.comick.pictures/YgYxzR.jpg"
    assert results[0]["kind"] == "manga" and results[0]["status"] == "completed"
    assert results[0]["score"] == 8.77 and results[0]["last_chapter"] == "115.5"
    assert results[0]["tags"] == ["Action", "Drama"]
    params = captured["params"]
    assert ("country", "kr") in params and ("q", "sono") in params
    assert ("content_rating", "safe") in params and ("content_rating", "suggestive") in params
    assert captured["path"] == "/v1.0/search/"


def test_detail_and_language_list(monkeypatch):
    monkeypatch.setattr(ck, "_api_get", lambda path, params=None: {
        "comic": search_item(
            title="The Bisque Doll Falls In Love",
            md_titles=[{"title": "My Dress-Up Darling", "lang": "en", "is_default": True}],
            md_comic_md_genres=[{"md_genres": {"name": "Comedy"}}],
        ),
        "authors": [{"name": "Fukuda Shinichi"}],
        "artists": [{"name": "Fukuda Shinichi"}],
        "langList": ["en", "fr", "id"],
    })
    detail = ck.detail(HID)
    assert detail["title"] == "My Dress-Up Darling"
    assert detail["languages"] == ["id", "en"]
    assert detail["authors"] == ["Fukuda Shinichi"]
    assert detail["tags"] == ["Comedy"]


def test_detail_rejects_adult_and_invalid_id(monkeypatch):
    monkeypatch.setattr(ck, "_api_get", lambda path, params=None: {
        "comic": search_item(contentRating="erotica", content_rating="erotica"),
    })
    with pytest.raises(comic.ComicError, match="tidak didukung"):
        ck.detail(HID)
    with pytest.raises(comic.ComicError, match="tidak valid"):
        ck.detail("../bad id")


def test_chapters_paginates_dedupes_and_falls_back(monkeypatch):
    calls = []

    def fake_get(path, params=None):
        calls.append((path, list(params or [])))
        if path.startswith("/v1.0/comic/") and "/chapters" not in path:
            return {
                "comic": search_item(),
                "authors": [{"name": "A"}],
                "langList": ["en"],
            }
        if path.endswith("/chapters"):
            lang = dict(params or []).get("lang")
            if lang == "id":
                return {"chapters": [], "total": 0}
            return {
                "chapters": [
                    {"hid": "c1", "chap": "2", "vol": "1", "lang": "en", "title": "Two",
                     "group_name": ["G1"], "up_count": 2, "updated_at": "2025-01-02"},
                    {"hid": "c2", "chap": "1", "vol": "1", "lang": "en", "title": "One A",
                     "group_name": ["G1"], "up_count": 1, "updated_at": "2025-01-01"},
                    {"hid": "c3", "chap": "1", "vol": "1", "lang": "en", "title": "One B",
                     "group_name": ["G2"], "up_count": 9, "updated_at": "2025-01-03"},
                ],
                "total": 3,
                "limit": 300,
            }
        raise AssertionError((path, params))

    monkeypatch.setattr(ck, "_api_get", fake_get)
    monkeypatch.setattr(ck, "_genre_map", lambda: {})
    data = ck.chapters(HID, "id")
    assert data["language"] == "en" and data["requested_language"] == "id"
    assert [c["chapter"] for c in data["chapters"]] == ["1", "2"]
    assert data["chapters"][0]["id"] == "c3"
    assert data["chapters"][0]["group"] == "G2"


def test_chapter_pages_returns_cdn_urls_or_clear_error(monkeypatch):
    monkeypatch.setattr(ck, "_api_get", lambda path, params=None: [
        {"b2key": "p1.jpg", "name": "1.jpg"},
        {"b2key": "p2.jpg", "name": "2.jpg"},
    ])
    data = ck.chapter_pages("chap123")
    assert data["pages"] == [
        "https://meo.comick.pictures/p1.jpg",
        "https://meo.comick.pictures/p2.jpg",
    ]
    assert data["headers"]["Referer"] == "https://comick.dev/"
    assert data["headers"]["User-Agent"].startswith("Mozilla/")

    monkeypatch.setattr(ck, "_api_get", lambda path, params=None: [])
    with pytest.raises(comic.ComicError, match="tidak punya gambar"):
        ck.chapter_pages("chap123")
