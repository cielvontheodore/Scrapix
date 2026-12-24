import re
import time

import pytest

import scrapix.music_store as music_store
from scrapix.music_store import MusicStore, MusicStoreError


def test_missing_file_returns_empty_defaults(tmp_path):
    store = MusicStore(tmp_path / "nested" / "music.json")
    assert store.favorites() == []
    assert store.playlists() == []
    assert store.delete_playlist("nope") is False
    assert not store.path.exists()


def test_favorites_set_dedupe_validation_and_persistence(tmp_path):
    path = tmp_path / "music.json"
    store = MusicStore(path)

    result = store.set_favorites([" /a.mp3 ", "b.mp3", "a.mp3", "b.mp3", "c.mp3"])
    assert result == ["/a.mp3", "b.mp3", "a.mp3", "c.mp3"]
    assert store.favorites() == result
    assert MusicStore(path).favorites() == result

    assert store.set_favorites([]) == []
    assert store.favorites() == []

    bad_values = [
        "not a list",
        None,
        [1],
        [None],
        [""],
        ["   "],
        ["x" * 501],
        ["ok"] * 2001,
    ]
    for value in bad_values:
        with pytest.raises(MusicStoreError):
            store.set_favorites(value)
    assert store.favorites() == []

    # Long paths at the limit are accepted.
    long_path = "x" * 500
    assert store.set_favorites([long_path]) == [long_path]


def test_playlist_crud_defaults_persistence_and_reload(tmp_path):
    path = tmp_path / "music.json"
    store = MusicStore(path)

    first = store.save_playlist({})
    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert first["name"] == "Playlist Baru"
    assert first["description"] == ""
    assert first["tracks"] == []
    assert isinstance(first["created_at"], int)
    assert isinstance(first["updated_at"], int)
    assert first["created_at"] == first["updated_at"]

    time.sleep(0.005)
    second = store.save_playlist(
        {
            "name": "  Santai  ",
            "description": "Lagu malam",
            "tracks": ["/a.mp3", "b.mp3", "/a.mp3", "b.mp3"],
        }
    )
    assert second["name"] == "Santai"
    assert second["description"] == "Lagu malam"
    assert second["tracks"] == ["/a.mp3", "b.mp3"]

    playlists = store.playlists()
    assert [item["id"] for item in playlists] == [first["id"], second["id"]]

    time.sleep(0.005)
    updated = store.save_playlist(
        {"id": first["id"], "name": "Baru", "tracks": ["x.mp3", "x.mp3"]}
    )
    assert updated["id"] == first["id"]
    assert updated["name"] == "Baru"
    assert updated["description"] == ""
    assert updated["tracks"] == ["x.mp3"]
    assert updated["created_at"] == first["created_at"]
    assert updated["updated_at"] >= first["updated_at"]

    reloaded = MusicStore(path)
    reloaded_playlists = reloaded.playlists()
    assert [item["id"] for item in reloaded_playlists] == [first["id"], second["id"]]
    assert reloaded_playlists[0]["name"] == "Baru"
    assert reloaded_playlists[0]["tracks"] == ["x.mp3"]

    assert store.delete_playlist(first["id"]) is True
    assert store.delete_playlist(first["id"]) is False
    assert store.delete_playlist("") is False
    assert store.delete_playlist(None) is False
    assert [item["id"] for item in store.playlists()] == [second["id"]]
    assert MusicStore(path).playlists()[0]["id"] == second["id"]

    # Unknown id on save creates a fresh playlist with a new id.
    created = store.save_playlist({"id": "unknown-id", "name": "Lain"})
    assert created["id"] != "unknown-id"
    assert len(store.playlists()) == 2


def test_playlist_validation_errors(tmp_path):
    store = MusicStore(tmp_path / "music.json")
    bad_payloads = [
        [],
        "nope",
        {"name": 123},
        {"name": "x" * 121},
        {"description": 5},
        {"description": "x" * 501},
        {"tracks": "nope"},
        {"tracks": [1]},
        {"tracks": [""]},
        {"tracks": ["x" * 501]},
        {"tracks": ["a"] * 501},
        {"id": 123},
    ]
    for payload in bad_payloads:
        with pytest.raises(MusicStoreError):
            store.save_playlist(payload)
    assert store.playlists() == []

    valid = store.save_playlist({"name": "", "tracks": []})
    assert valid["name"] == "Playlist Baru"


def test_max_playlists_and_payload_cap(tmp_path, monkeypatch):
    path = tmp_path / "music.json"
    store = MusicStore(path)
    for _ in range(music_store.MAX_PLAYLISTS):
        store.save_playlist({})
    with pytest.raises(MusicStoreError):
        store.save_playlist({})
    assert len(store.playlists()) == music_store.MAX_PLAYLISTS

    monkeypatch.setattr(music_store, "MAX_PAYLOAD_BYTES", 10)
    with pytest.raises(MusicStoreError):
        MusicStore(tmp_path / "small.json").set_favorites(["a.mp3"])


def test_corrupt_file_recovery(tmp_path):
    path = tmp_path / "music.json"
    path.write_text("{not valid json", encoding="utf-8")
    store = MusicStore(path)
    assert store.favorites() == []
    assert store.playlists() == []

    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert store.favorites() == []
    assert store.playlists() == []

    path.write_text('{"favorites": "bad", "playlists": "bad"}', encoding="utf-8")
    assert store.favorites() == []
    assert store.playlists() == []

    # Corrupt file is replaced cleanly after a write.
    assert store.set_favorites(["a.mp3"]) == ["a.mp3"]
    assert MusicStore(path).favorites() == ["a.mp3"]


def test_private_permissions(tmp_path):
    path = tmp_path / "private" / "music.json"
    store = MusicStore(path)
    store.set_favorites(["a.mp3"])
    assert (path.parent.stat().st_mode & 0o777) == 0o700
    assert (path.stat().st_mode & 0o777) == 0o600
