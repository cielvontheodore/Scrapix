import pytest

from scrapix import comic

MID = "11111111-1111-1111-1111-111111111111"
CID = "22222222-2222-2222-2222-222222222222"


def manga_item(**overrides):
    attrs = {
        "title": {"en": "Solo Leveling"},
        "altTitles": [{"ko": "나 혼자만 레벨업"}],
        "description": {"en": "A weak hunter levels up."},
        "year": 2018,
        "status": "completed",
        "originalLanguage": "ko",
        "contentRating": "safe",
        "availableTranslatedLanguages": ["en", "id"],
        "lastChapter": "179",
        "tags": [{"attributes": {"name": {"en": "Action"}}}],
    }
    attrs.update(overrides)
    return {
        "id": MID,
        "type": "manga",
        "attributes": attrs,
        "relationships": [
            {"type": "cover_art", "attributes": {"fileName": "cover.jpg"}},
            {"type": "author", "attributes": {"name": "Chugong"}},
        ],
    }


def chapter_item(cid, number, *, external=None, readable="2024-01-01T00:00:00Z", pages=20):
    return {
        "id": cid,
        "type": "chapter",
        "attributes": {
            "volume": "1",
            "chapter": number,
            "title": "Chapter title",
            "translatedLanguage": "en",
            "pages": pages,
            "readableAt": readable,
            "publishAt": readable,
            "externalUrl": external,
        },
        "relationships": [
            {"type": "scanlation_group", "attributes": {"name": "Group A"}},
        ],
    }


def test_normalize_manga_manhwa_fields():
    item = comic._normalize_manga(manga_item())
    assert item["title"] == "Solo Leveling"
    assert item["kind"] == "manhwa" and item["kind_label"] == "Manhwa"
    assert item["cover"] == f"https://uploads.mangadex.org/covers/{MID}/cover.jpg.512.jpg"
    assert item["cover_small"].endswith("cover.jpg.256.jpg")
    assert item["languages"] == ["id", "en"]
    assert item["tags"] == ["Action"] and item["authors"] == ["Chugong"]


def test_search_params_filter_kind_and_rating(monkeypatch):
    captured = {}

    def fake_get(path, params=None):
        captured["path"] = path
        captured["params"] = list(params or [])
        return {"result": "ok", "data": [manga_item()]}

    monkeypatch.setattr(comic, "_api_get", fake_get)
    results = comic.search("solo", "manhwa")
    assert results[0]["title"] == "Solo Leveling"
    assert captured["path"] == "/manga"
    params = captured["params"]
    assert ("title", "solo") in params
    assert ("originalLanguage[]", "ko") in params
    assert ("contentRating[]", "safe") in params
    assert ("contentRating[]", "suggestive") in params
    assert ("availableTranslatedLanguage[]", "id") in params

    with pytest.raises(comic.ComicError):
        comic.search("x", "invalid")


def test_home_builds_sections_and_spotlight(monkeypatch):
    def fake_raw(query, kind, order, limit):
        if kind == "manhwa":
            return [comic._normalize_manga(manga_item())]
        return [comic._normalize_manga(manga_item(title={"en": kind or order}))]

    monkeypatch.setattr(comic, "_search_raw", fake_raw)
    data = comic.home()
    assert data["provider"] == "MangaDex"
    assert len(data["spotlight"]) >= 1
    assert [s["id"] for s in data["sections"]] == ["trending", "latest", "manhwa", "manga"]
    assert data["sections"][2]["items"][0]["kind"] == "manhwa"


def test_detail_rejects_adult_content(monkeypatch):
    monkeypatch.setattr(
        comic, "_api_get",
        lambda path, params=None: {"result": "ok", "data": manga_item(contentRating="erotica")},
    )
    with pytest.raises(comic.ComicError, match="tidak didukung"):
        comic.detail(MID)
    with pytest.raises(comic.ComicError, match="tidak valid"):
        comic.detail("../../etc/passwd")


def test_chapters_dedupe_sort_skip_external_and_fallback_en(monkeypatch):
    calls = []

    def fake_get(path, params=None):
        calls.append((path, list(params or [])))
        if path.startswith("/manga/") and "/feed" not in path:
            return {"result": "ok", "data": manga_item(availableTranslatedLanguages=["en"])}
        if path.endswith("/feed"):
            lang = dict(params or []).get("translatedLanguage[]")
            if lang == "id":
                return {"result": "ok", "data": [], "total": 0}
            return {
                "result": "ok",
                "data": [
                    chapter_item(CID + "1", "2"),
                    chapter_item(CID + "2", "1", readable="2024-01-02T00:00:00Z"),
                    chapter_item(CID + "3", "1", readable="2024-01-01T00:00:00Z"),
                    chapter_item(CID + "4", "3", external="https://external.test/3"),
                ],
                "total": 4,
            }
        raise AssertionError((path, params))

    monkeypatch.setattr(comic, "_api_get", fake_get)
    data = comic.chapters(MID, "id")
    assert data["language"] == "en" and data["requested_language"] == "id"
    assert data["languages"] == ["en"]
    chapters = data["chapters"]
    assert [c["chapter"] for c in chapters] == ["1", "2"]
    # Latest readableAt wins for duplicate chapter 1.
    assert chapters[0]["id"] == CID + "2"
    assert all(not c["external"] for c in chapters)
    assert any(dict(p).get("translatedLanguage[]") == "id" for _, p in calls)


def test_chapter_pages_prefers_data_saver(monkeypatch):
    monkeypatch.setattr(
        comic, "_api_get",
        lambda path, params=None: {
            "baseUrl": "https://node.mangadex.network",
            "chapter": {
                "hash": "abc123",
                "data": ["orig1.png"],
                "dataSaver": ["small1.jpg", "small2.jpg"],
            },
        },
    )
    data = comic.chapter_pages(CID)
    assert data["pages"] == [
        "https://node.mangadex.network/data-saver/abc123/small1.jpg",
        "https://node.mangadex.network/data-saver/abc123/small2.jpg",
    ]
    assert data["headers"]["Referer"] == "https://mangadex.org/"
