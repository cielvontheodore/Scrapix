import pytest

from scrapix.comic_base import ComicError
from scrapix import comic_shinigami as sg

MID = "caf1c938-7512-4850-9b60-9c15f9dca173"


def manga_item(**overrides):
    item = {
        "manga_id": MID,
        "title": "The Beginning After The End",
        "description": "Raja Gray bereinkarnasi.",
        "alternative_title": "TBATE | The Beginning After The End",
        "release_year": "2018",
        "status": 1,
        "cover_image_url": "https://cdn.shinigami.gg/banner.jpg",
        "cover_portrait_url": "https://cdn.shinigami.gg/portrait.jpg",
        "weighted_score": 8.7,
        "country_id": "KR",
        "latest_chapter_number": 258,
        "taxonomy": {
            "Format": [{"name": "Manhwa", "slug": "manhwa"}],
            "Author": [{"name": "TurtleMe"}],
            "Genre": [{"name": "Action", "slug": "action"}, {"name": "Fantasy", "slug": "fantasy"}],
        },
    }
    item.update(overrides)
    return item


def test_search_and_normalize_shinigami(monkeypatch):
    captured = {}

    def fake_get(path, params=None):
        captured["path"] = path
        captured["params"] = list(params or [])
        return {"retcode": 0, "data": [manga_item()]}

    monkeypatch.setattr(sg, "_api_get", fake_get)
    results = sg.search("tbate", "manhwa")
    item = results[0]
    assert item["id"] == MID and item["title"] == "The Beginning After The End"
    assert item["kind"] == "manhwa" and item["kind_label"] == "Manhwa"
    assert item["cover"] == "https://cdn.shinigami.gg/portrait.jpg"
    assert item["year"] == 2018 and item["last_chapter"] == "258"
    assert item["authors"] == ["TurtleMe"] and item["tags"] == ["Action", "Fantasy"]
    assert item["languages"] == ["id"] and item["status"] == "ongoing"
    assert captured["path"] == "/v1/manga/list"
    assert ("q", "tbate") in captured["params"]
    assert ("format", "manhwa") in captured["params"]


def test_detail_pages_and_error(monkeypatch):
    monkeypatch.setattr(sg, "_api_get", lambda path, params=None: {"retcode": 0, "data": manga_item()})
    d = sg.detail(MID)
    assert d["id"] == MID and d["last_chapter"] == "258"
    with pytest.raises(ComicError, match="tidak valid"):
        sg.detail("../bad")

    monkeypatch.setattr(sg, "_api_get", lambda path, params=None: {
        "data": {
            "base_url": "https://cdn.shinigami.gg",
            "chapter": {
                "path": "/chapter/manga_x/chapter_y/",
                "data": ["00-a.jpg", "01-b.jpg"],
            },
        },
    })
    pages = sg.chapter_pages("chapter-y-123")
    assert pages["pages"] == [
        "https://cdn.shinigami.gg/chapter/manga_x/chapter_y/00-a.jpg",
        "https://cdn.shinigami.gg/chapter/manga_x/chapter_y/01-b.jpg",
    ]
    assert pages["headers"]["Referer"] == "https://shinigami.id/"
    monkeypatch.setattr(sg, "_api_get", lambda path, params=None: {"data": {"chapter": {"path": "/x/", "data": []}}})
    with pytest.raises(ComicError, match="tidak punya gambar"):
        sg.chapter_pages("chapter-y-123")


def test_chapters_cursor_pagination_sort_and_cache(monkeypatch):
    sg._chapters_cache.clear()
    calls = []

    def fake_get(path, params=None):
        calls.append((path, dict(params or {})))
        if "/v1/manga/detail/" in path:
            return {"data": manga_item()}
        if "/chapter/" in path and path.endswith("/list"):
            cursor = (params or {}).get("cursor")
            if not cursor:
                return {
                    "data": [
                        {"chapter_id": "c3", "chapter_number": 3, "chapter_title": "Tiga"},
                        {"chapter_id": "c2", "chapter_number": 2.0, "chapter_title": ""},
                    ],
                    "meta": {"has_next": True, "next_cursor": "next1"},
                }
            return {
                "data": [{"chapter_id": "c1", "chapter_number": 1, "chapter_title": "Awal"}],
                "meta": {"has_next": False, "next_cursor": None},
            }
        raise AssertionError((path, params))

    monkeypatch.setattr(sg, "_api_get", fake_get)
    data = sg.chapters(MID, "en")
    assert data["language"] == "id" and data["requested_language"] == "en"
    assert [c["chapter"] for c in data["chapters"]] == ["1", "2", "3"]
    assert data["chapters"][1]["chapter"] == "2"
    list_calls = [c for c in calls if c[0].endswith("/list")]
    assert len(list_calls) == 2 and list_calls[1][1].get("cursor") == "next1"
    sg.chapters(MID, "id")
    assert len([c for c in calls if c[0].endswith("/list")]) == 2
