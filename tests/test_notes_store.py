import re
import time

import pytest

import scrapix.notes_store as notes_store
from scrapix.notes_store import NotesStore, NotesStoreError


def test_missing_file_returns_empty_defaults(tmp_path):
    store = NotesStore(tmp_path / "nested" / "notes.json")
    assert store.notes() == []
    assert store.reminders() == []
    assert store.delete_note("nope") is False
    assert store.delete_reminder("nope") is False
    assert not store.path.exists()


def test_note_crud_defaults_persistence_and_ordering(tmp_path):
    path = tmp_path / "notes.json"
    store = NotesStore(path)

    first = store.save_note({})
    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert first["title"] == "Tanpa judul"
    assert first["body"] == ""
    assert first["checklist"] == []
    assert first["tags"] == []
    assert first["color"] == ""
    assert first["pinned"] is False
    assert isinstance(first["created_at"], int)
    assert isinstance(first["updated_at"], int)
    assert first["created_at"] == first["updated_at"]

    time.sleep(0.005)
    second = store.save_note(
        {
            "title": "  Belanja  ",
            "body": "Susu dan roti",
            "checklist": [
                {"text": "Susu", "done": True},
                {"text": "Roti"},
            ],
            "tags": [" rumah ", "", "penting"],
            "color": "#22C55E",
            "pinned": True,
        }
    )
    assert second["title"] == "Belanja"
    assert second["checklist"] == [
        {"text": "Susu", "done": True},
        {"text": "Roti", "done": False},
    ]
    assert second["tags"] == ["rumah", "penting"]
    assert second["color"] == "#22c55e"
    assert second["pinned"] is True

    assert [item["id"] for item in store.notes()] == [second["id"], first["id"]]

    time.sleep(0.005)
    updated = store.save_note({"id": first["id"], "body": "Isi baru"})
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["updated_at"] >= first["updated_at"]
    assert updated["title"] == "Tanpa judul"
    assert updated["body"] == "Isi baru"
    assert [item["id"] for item in store.notes()] == [first["id"], second["id"]]
    assert len(store.notes()) == 2

    # New instance reads persisted data.
    reloaded = NotesStore(path)
    assert [item["id"] for item in reloaded.notes()] == [first["id"], second["id"]]
    assert reloaded.notes()[0]["body"] == "Isi baru"

    assert store.delete_note(first["id"]) is True
    assert store.delete_note(first["id"]) is False
    assert [item["id"] for item in store.notes()] == [second["id"]]
    assert reloaded.notes()[0]["id"] == second["id"]


def test_note_validation_errors(tmp_path):
    store = NotesStore(tmp_path / "notes.json")
    bad_payloads = [
        [],
        {"title": 123},
        {"title": "x" * 201},
        {"body": 5},
        {"body": "x" * 20001},
        {"checklist": "nope"},
        {"checklist": [{"text": 1}]},
        {"checklist": [{"text": "x" * 501}]},
        {"checklist": [{"text": "ok", "done": 1}]},
        {"checklist": ["not dict"]},
        {"checklist": [{"text": "a"}] * 101},
        {"tags": "nope"},
        {"tags": [1]},
        {"tags": ["x" * 41]},
        {"tags": ["ok"] * 21},
        {"color": "red"},
        {"color": "#12345"},
        {"pinned": "yes"},
        {"id": 123},
        {"id": ""},
    ]
    for payload in bad_payloads:
        with pytest.raises(NotesStoreError):
            store.save_note(payload)
    assert store.notes() == []

    valid = store.save_note({"color": "#abc", "title": "", "body": ""})
    assert valid["color"] == "#abc"
    assert valid["title"] == "Tanpa judul"


def test_reminder_crud_defaults_persistence_and_ordering(tmp_path):
    path = tmp_path / "notes.json"
    store = NotesStore(path)

    first = store.save_reminder({"due_at": 1700000000000})
    assert re.fullmatch(r"[0-9a-f]{32}", first["id"])
    assert first["title"] == "Pengingat"
    assert first["note"] == ""
    assert first["due_at"] == 1700000000000
    assert first["repeat"] == "none"
    assert first["done"] is False
    assert isinstance(first["created_at"], int)
    assert isinstance(first["updated_at"], int)

    time.sleep(0.005)
    second = store.save_reminder(
        {
            "title": "  Minum obat ",
            "note": "Setelah makan",
            "due_at": 1800000000000,
            "repeat": "daily",
            "done": True,
        }
    )
    assert second["title"] == "Minum obat"
    assert second["repeat"] == "daily"
    assert second["done"] is True
    assert [item["id"] for item in store.reminders()] == [second["id"], first["id"]]

    time.sleep(0.005)
    updated = store.save_reminder({"id": first["id"], "done": True, "repeat": "weekly"})
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["updated_at"] >= first["updated_at"]
    assert updated["due_at"] == 1700000000000
    assert updated["done"] is True
    assert updated["repeat"] == "weekly"
    assert [item["id"] for item in store.reminders()] == [first["id"], second["id"]]

    assert NotesStore(path).reminders()[0]["id"] == first["id"]

    assert store.delete_reminder(first["id"]) is True
    assert store.delete_reminder(first["id"]) is False
    assert [item["id"] for item in store.reminders()] == [second["id"]]


def test_reminder_validation_errors(tmp_path):
    store = NotesStore(tmp_path / "notes.json")
    bad_payloads = [
        [],
        {},
        {"due_at": 0},
        {"due_at": -1},
        {"due_at": True},
        {"due_at": 12.5},
        {"due_at": "1700000000000"},
        {"due_at": 1000, "title": 5},
        {"due_at": 1000, "title": "x" * 201},
        {"due_at": 1000, "note": "x" * 5001},
        {"due_at": 1000, "repeat": "yearly"},
        {"due_at": 1000, "done": "no"},
        {"due_at": 1000, "id": ""},
    ]
    for payload in bad_payloads:
        with pytest.raises(NotesStoreError):
            store.save_reminder(payload)
    assert store.reminders() == []


def test_corrupt_file_recovers_to_empty_and_can_save(tmp_path):
    path = tmp_path / "notes.json"
    path.write_text("{not valid json", encoding="utf-8")
    store = NotesStore(path)
    assert store.notes() == []
    assert store.reminders() == []

    path.write_text('["not", "an", "object"]', encoding="utf-8")
    assert store.notes() == []

    path.write_text(json_payload({"notes": "bad", "reminders": [1, {"id": "x"}]}), encoding="utf-8")
    assert store.notes() == []
    assert store.reminders() == [{"id": "x"}]

    note = store.save_note({"title": "Setelah rusak"})
    assert store.notes()[0]["id"] == note["id"]


def json_payload(value):
    import json

    return json.dumps(value)


def test_entry_limit_payload_limit_and_shared_file(tmp_path, monkeypatch):
    store = NotesStore(tmp_path / "notes.json")
    monkeypatch.setattr(notes_store, "MAX_NOTES", 2)
    store.save_note({"title": "a"})
    store.save_note({"title": "b"})
    with pytest.raises(NotesStoreError):
        store.save_note({"title": "c"})
    assert len(store.notes()) == 2

    monkeypatch.setattr(notes_store, "MAX_PAYLOAD_BYTES", 50)
    with pytest.raises(NotesStoreError):
        store.save_note({"id": store.notes()[0]["id"], "body": "x" * 500})
