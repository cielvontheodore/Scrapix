import json
import stat
import time
from datetime import date

import pytest

from scrapix import anime, anime_alerts
from scrapix.web import create_app


def _follow(show_id="show0001", title="Show One", cover="https://x.test/c.jpg", episode="1"):
    return {
        "show_id": show_id,
        "title": title,
        "cover": cover,
        "last_episode": episode,
    }


def _home_latest(*items):
    return {
        "provider": "test",
        "sections": [{"id": "latest", "title": "Episode Terbaru", "items": list(items)}],
    }


def _set_checked(store, mapping):
    data = json.loads(store.path.read_text(encoding="utf-8"))
    for follow in data["follows"]:
        if follow["show_id"] in mapping:
            follow["last_checked_at"] = mapping[follow["show_id"]]
    store._write(data)


@pytest.fixture
def client(tmp_path):
    return create_app(
        tmp_path,
        allow_any_url=True,
        cookie_store=tmp_path / "store-cookies.txt",
        history_store=tmp_path / "history.json",
    ).test_client()


def test_validation_and_atomic_persistence(tmp_path):
    path = tmp_path / "state" / "follows.json"
    store = anime_alerts.AnimeAlertsStore(path)

    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "show_id": "ab"})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "show_id": "bad id"})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "title": "   "})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "last_episode": True})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "last_episode": "abc"})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "last_episode": -1})
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow({**_follow(), "cover": 12})

    saved = store.add_follow({
        "show_id": "show0001",
        "title": "  Show One  ",
        "cover": "  https://x.test/c.jpg  ",
        "last_episode": 12,
    })
    assert saved["show_id"] == "show0001"
    assert saved["title"] == "Show One"
    assert saved["cover"] == "https://x.test/c.jpg"
    assert saved["last_episode"] == "12"
    assert saved["unseen_episode"] == ""
    assert saved["last_checked_at"] == 0
    assert saved["last_update_at"] == 0
    assert saved["last_error"] == ""
    assert saved["created_at"] > 0 and saved["updated_at"] == saved["created_at"]

    decimal = store.add_follow({
        **_follow("show0002", "Decimal", "", "03.50"),
    })
    assert decimal["last_episode"] == "3.5"
    float_ep = store.add_follow({
        **_follow("show0003", "Float Ep", "", 12.5),
    })
    assert float_ep["last_episode"] == "12.5"
    int_float = store.add_follow({
        **_follow("show0004", "Int Float", "", 4.0),
    })
    assert int_float["last_episode"] == "4"

    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert [p.name for p in path.parent.iterdir()] == ["follows.json"]
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["last_check_at"] == 0
    assert raw["last_auto_check_date"] == ""
    assert [item["show_id"] for item in raw["follows"]] == [
        "show0004", "show0003", "show0002", "show0001",
    ]
    assert [item["show_id"] for item in store.follows()] == [
        "show0004", "show0003", "show0002", "show0001",
    ]


def test_upsert_preserves_baseline_and_refollow_resets(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    original = store.add_follow(_follow(episode="5"))
    created = original["created_at"]

    monkeypatch.setattr(
        anime,
        "home",
        lambda: _home_latest({"id": "show0001", "episode": 6}),
    )
    result = store.check()
    assert result["ok"] is True
    assert len(result["updates"]) == 1

    updated = store.add_follow({
        "show_id": "show0001",
        "title": "New Title",
        "cover": "https://x.test/new.jpg",
        "last_episode": 1,
    })
    assert updated["title"] == "New Title"
    assert updated["cover"] == "https://x.test/new.jpg"
    assert updated["last_episode"] == "6"
    assert updated["unseen_episode"] == "6"
    assert updated["created_at"] == created
    assert updated["last_update_at"] > 0
    assert len(store.follows()) == 1

    assert store.remove_follow("show0001") is True
    readded = store.add_follow(_follow(episode="1"))
    assert readded["last_episode"] == "1"
    assert readded["unseen_episode"] == ""
    assert readded["last_update_at"] == 0
    assert readded["created_at"] >= created


def test_remove_mark_seen_and_limit(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    assert store.remove_follow("missing1") is False
    assert not store.path.exists()
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.mark_seen("missing1")

    store.add_follow(_follow(episode="1"))
    monkeypatch.setattr(
        anime,
        "home",
        lambda: _home_latest({"id": "show0001", "episode": 2}),
    )
    assert store.check()["updates"][0]["episode"] == "2"
    assert store.follows()[0]["unseen_episode"] == "2"

    before = store.follows()[0]["updated_at"]
    seen = store.mark_seen("show0001")
    assert seen["unseen_episode"] == ""
    assert seen["last_episode"] == "2"
    assert seen["updated_at"] >= before
    assert store.follows()[0]["unseen_episode"] == ""
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.mark_seen("missing1")

    assert anime_alerts.MAX_FOLLOWS == 200
    monkeypatch.setattr(anime_alerts, "MAX_FOLLOWS", 2)
    store.add_follow(_follow("show0002", episode="1"))
    with pytest.raises(anime_alerts.AnimeAlertsError):
        store.add_follow(_follow("show0003", episode="1"))
    # Upserting an existing follow is still allowed at the limit.
    assert store.add_follow(_follow("show0002", title="Renamed"))["title"] == "Renamed"


def test_corrupt_file_fallback_and_loaded_validation(tmp_path):
    path = tmp_path / "follows.json"
    path.write_text("{not json", encoding="utf-8")
    store = anime_alerts.AnimeAlertsStore(path)
    assert store.snapshot() == {
        "follows": [],
        "last_check_at": 0,
        "last_auto_check_date": "",
    }

    path.write_text(json.dumps({
        "follows": [
            {"show_id": "bad"},
            {
                "show_id": "good0001",
                "title": "  Loaded  ",
                "last_episode": 2,
                "unseen_episode": 3.5,
                "created_at": "oops",
            },
        ],
        "last_check_at": "bad",
        "last_auto_check_date": 123,
    }), encoding="utf-8")
    snap = store.snapshot()
    assert snap["last_check_at"] == 0
    assert snap["last_auto_check_date"] == ""
    assert len(snap["follows"]) == 1
    follow = snap["follows"][0]
    assert follow["show_id"] == "good0001"
    assert follow["title"] == "Loaded"
    assert follow["last_episode"] == "2"
    assert follow["unseen_episode"] == "3.5"
    assert follow["created_at"] == 0
    assert follow["last_checked_at"] == 0
    assert follow["last_error"] == ""


def test_check_no_follows_skips_provider(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")

    def fail():
        raise AssertionError("home should not be called")

    monkeypatch.setattr(anime, "home", fail)
    result = store.check()
    assert result == {
        "ok": True,
        "updates": [],
        "follows": [],
        "checked_at": 0,
        "last_auto_check_date": "",
        "skipped": False,
        "error": "",
    }
    assert not store.path.exists()


def test_check_detects_latest_updates_cooldown_and_force(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    store.add_follow(_follow("show0001", "First", "https://x.test/1.jpg", "1"))
    store.add_follow(_follow("show0002", "Second", "https://x.test/2.jpg", "3"))

    calls = {"home": 0}
    latest_state = {
        "items": [
            {"id": "show0001", "episode": 2},
            {"id": "show0001", "episode": 4},
            {"id": "show0002", "episode": "3.5"},
        ]
    }

    def home():
        calls["home"] += 1
        return _home_latest(*latest_state["items"])

    monkeypatch.setattr(anime, "home", home)
    result = store.check()
    assert result["ok"] is True
    assert result["skipped"] is False
    assert result["error"] == ""
    assert result["last_auto_check_date"] == date.today().isoformat()
    assert result["checked_at"] > 0
    assert calls["home"] == 1
    by_id = {item["id"]: item for item in result["updates"]}
    assert set(by_id) == {"show0001:4", "show0002:3.5"}
    assert by_id["show0001:4"] == {
        "id": "show0001:4",
        "show_id": "show0001",
        "title": "First",
        "cover": "https://x.test/1.jpg",
        "episode": "4",
        "previous_episode": "1",
        "detected_at": result["checked_at"],
    }
    assert by_id["show0002:3.5"]["previous_episode"] == "3"
    follows = {item["show_id"]: item for item in result["follows"]}
    assert follows["show0001"]["last_episode"] == "4"
    assert follows["show0001"]["unseen_episode"] == "4"
    assert follows["show0001"]["last_error"] == ""
    assert follows["show0001"]["last_update_at"] == result["checked_at"]
    assert follows["show0001"]["last_checked_at"] == result["checked_at"]
    assert follows["show0002"]["last_episode"] == "3.5"
    assert follows["show0002"]["unseen_episode"] == "3.5"

    snap = store.snapshot()
    assert snap["last_check_at"] == result["checked_at"]
    assert snap["last_auto_check_date"] == date.today().isoformat()

    skipped = store.check()
    assert skipped["ok"] is True
    assert skipped["skipped"] is True
    assert skipped["reason"] == "checked_today"
    assert skipped["updates"] == []
    assert skipped["checked_at"] == result["checked_at"]
    assert skipped["follows"] == result["follows"]
    assert calls["home"] == 1

    # Manual force bypasses the same-day cooldown and detects a newer episode.
    latest_state["items"] = [
        {"id": "show0001", "episode": 5},
        {"id": "show0002", "episode": "3.5"},
    ]
    forced = store.check(force=True)
    assert forced["ok"] is True
    assert forced["skipped"] is False
    assert calls["home"] == 2
    assert [item["id"] for item in forced["updates"]] == ["show0001:5"]
    assert forced["updates"][0]["previous_episode"] == "4"
    assert forced["last_auto_check_date"] == date.today().isoformat()
    stored = json.loads(store.path.read_text(encoding="utf-8"))
    assert stored["last_auto_check_date"] == date.today().isoformat()
    assert stored["last_check_at"] == forced["checked_at"]


def test_check_home_error_does_not_advance_baseline(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    store.add_follow(_follow(episode="3"))

    def boom():
        raise anime.AnimeError("Provider mati")

    monkeypatch.setattr(anime, "home", boom)
    result = store.check(force=True)
    assert result["ok"] is False
    assert result["error"] == "Provider mati"
    assert result["updates"] == []
    assert result["checked_at"] == 0
    assert result["last_auto_check_date"] == ""
    assert result["skipped"] is False
    snap = store.snapshot()
    assert snap["follows"][0]["last_episode"] == "3"
    assert snap["follows"][0]["last_checked_at"] == 0
    assert snap["last_check_at"] == 0
    assert snap["last_auto_check_date"] == ""

    def empty_boom():
        raise Exception("")

    monkeypatch.setattr(anime, "home", empty_boom)
    result = store.check()
    assert result["ok"] is False
    assert result["error"] == "Gagal cek provider."
    assert store.snapshot()["follows"][0]["last_episode"] == "3"


def test_check_fallback_episodes_decimal_errors_and_isolation(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    store.add_follow(_follow("showA001", "A", episode="3"))
    store.add_follow(_follow("showB001", "B", episode="2"))
    store.add_follow(_follow("showC001", "C", episode="1"))

    monkeypatch.setattr(anime, "home", lambda: _home_latest())

    def episodes(show_id):
        if show_id == "showA001":
            return ["1", "2", "3.5"]
        if show_id == "showB001":
            return ["1", "2"]
        raise anime.AnimeError("rusak")

    monkeypatch.setattr(anime, "episodes", episodes)
    result = store.check()
    assert result["ok"] is True
    assert result["skipped"] is False
    assert len(result["updates"]) == 1
    update = result["updates"][0]
    assert update["id"] == "showA001:3.5"
    assert update["show_id"] == "showA001"
    assert update["episode"] == "3.5"
    assert update["previous_episode"] == "3"
    assert update["title"] == "A" and update["cover"] == "https://x.test/c.jpg"

    follows = {item["show_id"]: item for item in result["follows"]}
    assert follows["showA001"]["last_episode"] == "3.5"
    assert follows["showA001"]["unseen_episode"] == "3.5"
    assert follows["showA001"]["last_checked_at"] == result["checked_at"]
    assert follows["showA001"]["last_error"] == ""
    assert follows["showB001"]["last_episode"] == "2"
    assert follows["showB001"]["unseen_episode"] == ""
    assert follows["showB001"]["last_checked_at"] == result["checked_at"]
    assert follows["showB001"]["last_error"] == ""
    assert follows["showC001"]["last_episode"] == "1"
    assert follows["showC001"]["last_error"] == "rusak"
    assert follows["showC001"]["last_checked_at"] == 0


def test_fallback_cap_and_30_minute_cooldown(tmp_path, monkeypatch):
    store = anime_alerts.AnimeAlertsStore(tmp_path / "follows.json")
    for index in range(1, 11):
        store.add_follow(_follow(f"show{index:04d}", f"Show {index}", episode="1"))
    _set_checked(store, {f"show{index:04d}": index * 1000 for index in range(1, 11)})

    called = []

    def episodes(show_id):
        called.append(show_id)
        return ["1"]

    monkeypatch.setattr(anime, "home", lambda: _home_latest())
    monkeypatch.setattr(anime, "episodes", episodes)
    result = store.check()
    assert result["ok"] is True
    assert called == [f"show{index:04d}" for index in range(1, 9)]
    assert len(called) == 8
    follows = {item["show_id"]: item for item in result["follows"]}
    for index in range(1, 9):
        assert follows[f"show{index:04d}"]["last_checked_at"] == result["checked_at"]
    assert follows["show0009"]["last_checked_at"] == 9000
    assert follows["show0010"]["last_checked_at"] == 10000

    # A follow not in latest checked within 30 minutes is skipped unless forced.
    other = anime_alerts.AnimeAlertsStore(tmp_path / "other.json")
    other.add_follow(_follow("showA001", "A", episode="1"))
    other.add_follow(_follow("showB001", "B", episode="1"))
    now_ms = int(time.time() * 1000)
    _set_checked(other, {
        "showA001": now_ms - 5 * 60 * 1000,
        "showB001": now_ms - 40 * 60 * 1000,
    })
    called.clear()
    normal = other.check()
    assert normal["ok"] is True
    assert called == ["showB001"]
    assert other.follows()[0]["show_id"] == "showB001"
    assert (
        {item["show_id"]: item for item in normal["follows"]}["showA001"]["last_checked_at"]
        == now_ms - 5 * 60 * 1000
    )
    called.clear()
    forced = other.check(force=True)
    assert forced["ok"] is True
    assert "showA001" in called and "showB001" in called


def test_flask_follow_and_check_endpoints(client, monkeypatch):
    empty = client.get("/api/anime/follows")
    assert empty.status_code == 200
    assert empty.get_json() == {
        "follows": [],
        "last_check_at": 0,
        "last_auto_check_date": "",
    }

    bad = client.post("/api/anime/follows", json={"show_id": "ab", "title": "X", "last_episode": 1})
    assert bad.status_code == 400
    assert bad.get_json()["error"]
    bad_list = client.post("/api/anime/follows", json=[])
    assert bad_list.status_code == 400

    created = client.post("/api/anime/follows", json=_follow())
    assert created.status_code == 200
    body = created.get_json()
    assert body["ok"] is True
    assert body["follow"]["show_id"] == "show0001"
    assert [item["show_id"] for item in body["follows"]] == ["show0001"]

    listed = client.get("/api/anime/follows")
    assert listed.status_code == 200
    assert [item["show_id"] for item in listed.get_json()["follows"]] == ["show0001"]

    home_items = {"items": [{"id": "show0001", "episode": 2}]}
    home_calls = {"count": 0}

    def home():
        home_calls["count"] += 1
        return _home_latest(*home_items["items"])

    monkeypatch.setattr(anime, "home", home)
    monkeypatch.setattr(anime, "episodes", lambda show_id: ["1", "2"])

    checked = client.post("/api/anime/updates/check", json={})
    assert checked.status_code == 200
    checked_body = checked.get_json()
    assert checked_body["ok"] is True
    assert checked_body["skipped"] is False
    assert [item["id"] for item in checked_body["updates"]] == ["show0001:2"]
    assert checked_body["follows"][0]["unseen_episode"] == "2"

    second = client.post("/api/anime/updates/check", json={})
    assert second.status_code == 200
    assert second.get_json()["skipped"] is True
    assert second.get_json()["reason"] == "checked_today"
    assert home_calls["count"] == 1

    forced_query = client.post("/api/anime/updates/check?force=1", json={})
    assert forced_query.status_code == 200
    assert forced_query.get_json()["skipped"] is False
    assert home_calls["count"] == 2
    forced_body = client.post("/api/anime/updates/check", json={"force": True})
    assert forced_body.status_code == 200
    assert forced_body.get_json()["skipped"] is False
    assert home_calls["count"] == 3

    seen = client.post("/api/anime/follows/show0001/seen", json={})
    assert seen.status_code == 200
    seen_body = seen.get_json()
    assert seen_body["ok"] is True
    assert seen_body["follow"]["unseen_episode"] == ""
    assert seen_body["follows"][0]["unseen_episode"] == ""

    missing_seen = client.post("/api/anime/follows/show9999/seen", json={})
    assert missing_seen.status_code == 404
    assert missing_seen.get_json()["error"] == "Anime tidak diikuti"

    missing_delete = client.delete("/api/anime/follows/show9999", json={})
    assert missing_delete.status_code == 404
    assert missing_delete.get_json()["error"] == "Anime tidak diikuti"

    removed = client.delete("/api/anime/follows/show0001", json={})
    assert removed.status_code == 200
    assert removed.get_json() == {"ok": True, "removed": True, "follows": []}
    assert client.get("/api/anime/follows").get_json()["follows"] == []

    # Provider failure still returns HTTP 200 with ok False and error text.
    def fail():
        raise anime.AnimeError("Provider down")

    client.post("/api/anime/follows", json=_follow())
    monkeypatch.setattr(anime, "home", fail)
    failed = client.post("/api/anime/updates/check", json={"force": True})
    assert failed.status_code == 200
    failed_body = failed.get_json()
    assert failed_body["ok"] is False
    assert failed_body["error"] == "Provider down"


def test_check_default_json(tmp_path, monkeypatch):
    monkeypatch.setattr(
        anime_alerts,
        "DEFAULT_FOLLOWS_STORE",
        tmp_path / "default" / "anime_follows.json",
    )
    anime_alerts.store_default().add_follow(_follow(episode="1"))
    monkeypatch.setattr(
        anime,
        "home",
        lambda: _home_latest({"id": "show0001", "episode": 2}),
    )
    raw = anime_alerts.check_default_json(force=True)
    assert isinstance(raw, str)
    result = json.loads(raw)
    assert result["ok"] is True
    assert [item["id"] for item in result["updates"]] == ["show0001:2"]
    assert (tmp_path / "default" / "anime_follows.json").is_file()
