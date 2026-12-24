import hashlib
import io
import os
import shutil
import zipfile

import pytest

from scrapix.fm_service import FileManagerService, FmError
from scrapix.web import create_app


@pytest.fixture
def fm(tmp_path):
    app_root = tmp_path / "out"
    app_root.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "Download").mkdir()
    (storage / "Download" / "catatan.txt").write_text("halo dunia", encoding="utf-8")
    (storage / "Download" / "sub").mkdir()
    (storage / "Download" / "sub" / "foto.jpg").write_bytes(b"\xff\xd8\xff" + b"x" * 10)
    (storage / "Music").mkdir()
    (storage / "empty").mkdir()
    (app_root / "Nebeng").mkdir()
    return FileManagerService(app_root, [str(storage)])


def test_roots_and_list_with_child_counts(fm):
    roots = fm.roots_info()["roots"]
    assert roots[0]["id"] == "app" and roots[0]["label"] == "Folder Scrapix"
    storage_root = next(r for r in roots if r["id"] == "root-1")
    assert storage_root["label"] == "storage"

    data = fm.list_dir("root-1", "")
    names = [e["name"] for e in data["entries"]]
    assert names == ["Download", "empty", "Music"]
    download = next(e for e in data["entries"] if e["name"] == "Download")
    assert download["is_dir"] is True
    assert download["child_count"] == 2
    assert download["ext"] == ""

    data = fm.list_dir("root-1", "Download")
    entries = {e["name"]: e for e in data["entries"]}
    assert entries["catatan.txt"]["is_dir"] is False
    assert entries["catatan.txt"]["size"] == len("halo dunia")
    assert entries["catatan.txt"]["ext"] == "txt"
    assert entries["catatan.txt"]["child_count"] is None
    assert entries["sub"]["child_count"] == 1


def test_path_validation_and_symlink_skip(fm, tmp_path):
    storage = tmp_path / "storage"
    with pytest.raises(FmError):
        fm.list_dir("root-1", "../")
    with pytest.raises(FmError):
        fm.list_dir("root-1", "/etc")
    with pytest.raises(FmError):
        fm.list_dir("root-1", "Download/../../")
    with pytest.raises(FmError):
        fm.list_dir("root-1", "tidak-ada")
    with pytest.raises(FmError):
        fm.list_dir("nope", "")

    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    try:
        os.symlink(outside, storage / "link.txt")
    except OSError:
        return
    entries = fm.list_dir("root-1", "")["entries"]
    assert "link.txt" not in [e["name"] for e in entries]
    with pytest.raises(FmError):
        fm.info("root-1", "link.txt")
    with pytest.raises(FmError):
        fm.file_for_send("root-1", "link.txt")


def test_search_duplicates_large_info_stats(fm, tmp_path):
    storage = tmp_path / "storage"
    (storage / "Download" / "dup1.bin").write_bytes(b"a" * 8192)
    (storage / "Download" / "sub" / "dup2.bin").write_bytes(b"a" * 8192)
    (storage / "big.bin").write_bytes(b"b" * 512)

    found = fm.search("root-1", "", "CATATAN")
    assert [e["name"] for e in found["entries"]] == ["catatan.txt"]
    assert found["entries"][0]["path"] == "Download/catatan.txt"

    dups = fm.duplicates("root-1", "")["groups"]
    assert len(dups) == 1
    assert dups[0]["size"] == 8192
    assert sorted(dups[0]["files"]) == ["Download/dup1.bin", "Download/sub/dup2.bin"]

    large = fm.large_files("root-1", "", 4000, limit=10)["entries"]
    assert {e["name"] for e in large} == {"dup1.bin", "dup2.bin"}
    assert large[0]["size"] == 8192

    info = fm.info("root-1", "Download/catatan.txt")
    assert info["sha256"] == hashlib.sha256("halo dunia".encode()).hexdigest()
    assert info["abs_path"].endswith("catatan.txt")
    assert "root-1" == info["root"]
    folder_info = fm.info("root-1", "Download")
    assert folder_info["is_dir"] is True and folder_info["sha256"] is None

    stats = fm.stats("root-1", "")
    assert stats["files"] == 5
    assert stats["dirs"] == 4
    assert stats["bytes"] > 16000
    assert stats["disk_total"] > 0


def test_mutations_copy_move_compress_delete(fm, tmp_path):
    storage = tmp_path / "storage"
    app_root = tmp_path / "out"

    folder = fm.mkdir("root-1", "Download", "Baru")
    assert folder["name"] == "Baru" and folder["is_dir"]
    with pytest.raises(FmError):
        fm.mkdir("root-1", "Download", "Baru")
    with pytest.raises(FmError):
        fm.mkdir("root-1", "Download", "../jahat")

    renamed = fm.rename("root-1", "Download/catatan.txt", "catatan-baru.txt")
    assert renamed["name"] == "catatan-baru.txt"
    assert (storage / "Download" / "catatan-baru.txt").is_file()
    with pytest.raises(FmError):
        fm.rename("root-1", "Download/catatan-baru.txt", "sub")

    copied = fm.copy_or_move(
        "root-1", ["Download/catatan-baru.txt"], "app", "", move=False
    )
    assert copied["paths"] == ["catatan-baru.txt"]
    assert (app_root / "catatan-baru.txt").read_text(encoding="utf-8") == "halo dunia"

    moved = fm.copy_or_move(
        "root-1", ["Download/sub/foto.jpg"], "app", "Nebeng", move=True
    )
    assert moved["paths"] == ["Nebeng/foto.jpg"]
    assert (app_root / "Nebeng" / "foto.jpg").is_file()
    assert not (storage / "Download" / "sub" / "foto.jpg").exists()

    archive = fm.compress("root-1", "Download", ["Download/catatan-baru.txt"], "arsip")
    assert archive["name"] == "arsip.zip"
    with zipfile.ZipFile(storage / "Download" / "arsip.zip") as zf:
        assert zf.namelist() == ["catatan-baru.txt"]
        assert zf.read("catatan-baru.txt") == b"halo dunia"

    deleted = fm.delete("root-1", ["Download/Baru", "Download/arsip.zip"])
    assert set(deleted["deleted"]) == {"Download/Baru", "Download/arsip.zip"}
    assert not (storage / "Download" / "Baru").exists()
    with pytest.raises(FmError):
        fm.delete("root-1", [""])


def test_web_routes_upload_download_and_operations(tmp_path):
    app_root = tmp_path / "out"
    app_root.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "Download").mkdir()
    client = create_app(
        app_root,
        allow_any_url=True,
        fm_roots=[str(storage)],
    ).test_client()

    roots = client.get("/api/fm/roots").get_json()["roots"]
    assert [r["id"] for r in roots] == ["app", "root-1"]

    r = client.post(
        "/api/fm/upload",
        data={
            "root": "root-1",
            "path": "Download",
            "files": (io.BytesIO(b"abc123"), "upload.txt"),
        },
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200
    assert r.get_json()["entries"][0]["name"] == "upload.txt"
    assert client.get("/api/fm/download?root=root-1&path=Download/upload.txt").data == b"abc123"
    raw = client.get("/api/fm/raw?root=root-1&path=Download/upload.txt")
    assert raw.status_code == 200 and raw.data == b"abc123"

    r = client.post("/api/fm/mkdir", json={"root": "root-1", "path": "Download", "name": "New"})
    assert r.status_code == 200 and r.get_json()["entry"]["name"] == "New"
    r = client.post("/api/fm/rename", json={
        "root": "root-1", "path": "Download/upload.txt", "new_name": "renamed.txt"
    })
    assert r.status_code == 200
    r = client.post("/api/fm/copy", json={
        "root": "root-1", "paths": ["Download/renamed.txt"], "dest_root": "app", "dest_path": ""
    })
    assert r.status_code == 200 and r.get_json()["paths"] == ["renamed.txt"]
    r = client.post("/api/fm/move", json={
        "root": "app", "paths": ["renamed.txt"], "dest_root": "root-1", "dest_path": "Download/New"
    })
    assert r.status_code == 200 and r.get_json()["paths"] == ["Download/New/renamed.txt"]
    r = client.post("/api/fm/compress", json={
        "root": "root-1", "path": "Download", "paths": ["Download/New/renamed.txt"], "name": "balik.zip"
    })
    assert r.status_code == 200 and r.get_json()["entry"]["name"] == "balik.zip"
    r = client.post("/api/fm/delete", json={"root": "root-1", "paths": ["Download/New"]})
    assert r.status_code == 200 and r.get_json()["deleted"] == ["Download/New"]

    listing = client.get("/api/fm/list?root=root-1&path=Download").get_json()
    names = [e["name"] for e in listing["entries"]]
    assert "renamed.txt" in names and "New" not in names and "balik.zip" in names
    assert client.get("/api/fm/info?root=root-1&path=Download/balik.zip").get_json()["name"] == "balik.zip"
    assert client.get("/api/fm/stats?root=root-1").get_json()["files"] >= 1
    assert client.get("/api/fm/search?root=root-1&q=balik").get_json()["entries"][0]["name"] == "balik.zip"
    assert client.get("/api/fm/list?root=root-1&path=../").status_code == 400
    assert client.get("/api/fm/download?root=root-1&path=../out").status_code == 400


def test_rust_engine_parity_when_configured(tmp_path, monkeypatch):
    binary = os.environ.get("SCRAPIX_RUST_FM", "")
    if not binary or not os.path.isfile(binary):
        pytest.skip("Rust engine not configured")
    app_root = tmp_path / "out"
    app_root.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "a.txt").write_text("same", encoding="utf-8")
    (storage / "sub").mkdir()
    (storage / "sub" / "b.txt").write_text("same", encoding="utf-8")
    (storage / "c.txt").write_text("unique", encoding="utf-8")

    py = FileManagerService(app_root, [str(storage)])
    monkeypatch.setenv("SCRAPIX_RUST_FM", binary)
    rs = FileManagerService(app_root, [str(storage)])

    for service in (py, rs):
        pass
    # Python fallback via disabling env after capturing results
    monkeypatch.delenv("SCRAPIX_RUST_FM", raising=False)
    py_entries = py.list_dir("root-1", "")["entries"]
    py_dups = py.duplicates("root-1", "")["groups"]
    py_info = py.info("root-1", "a.txt")
    py_search = py.search("root-1", "", "b.txt")["entries"]
    py_stats = py.stats("root-1", "")

    monkeypatch.setenv("SCRAPIX_RUST_FM", binary)
    rs_entries = rs.list_dir("root-1", "")["entries"]
    rs_dups = rs.duplicates("root-1", "")["groups"]
    rs_info = rs.info("root-1", "a.txt")
    rs_search = rs.search("root-1", "", "b.txt")["entries"]
    rs_stats = rs.stats("root-1", "")

    assert [e["name"] for e in rs_entries] == [e["name"] for e in py_entries]
    assert [e["child_count"] for e in rs_entries] == [e["child_count"] for e in py_entries]
    assert sorted(tuple(g["files"]) for g in rs_dups) == sorted(tuple(g["files"]) for g in py_dups)
    assert rs_info["sha256"] == py_info["sha256"]
    assert [e["path"] for e in rs_search] == [e["path"] for e in py_search]
    assert (rs_stats["files"], rs_stats["dirs"], rs_stats["bytes"]) == (
        py_stats["files"], py_stats["dirs"], py_stats["bytes"]
    )
