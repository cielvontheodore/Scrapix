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


def test_roots_and_lazy_child_counts(fm):
    roots = fm.roots_info()["roots"]
    assert roots[0]["id"] == "app" and roots[0]["label"] == "Folder Scrapix"
    storage_root = next(r for r in roots if r["id"] == "root-1")
    assert storage_root["label"] == "storage"

    data = fm.list_dir("root-1", "")
    names = [e["name"] for e in data["entries"]]
    assert names == ["Download", "empty", "Music"]
    download = next(e for e in data["entries"] if e["name"] == "Download")
    assert download["is_dir"] is True
    assert download["child_count"] is None
    assert download["ext"] == ""

    counts = fm.counts("root-1", ["Download", "empty", "Music", "Download/sub"])["counts"]
    assert counts == {"Download": 2, "empty": 0, "Music": 0, "Download/sub": 1}

    data = fm.list_dir("root-1", "Download")
    entries = {e["name"]: e for e in data["entries"]}
    assert entries["catatan.txt"]["is_dir"] is False
    assert entries["catatan.txt"]["size"] == len("halo dunia")
    assert entries["catatan.txt"]["ext"] == "txt"
    assert entries["catatan.txt"]["child_count"] is None
    assert entries["sub"]["child_count"] is None

    data = fm.list_dir("root-1", "Download", counts=True)
    entries = {e["name"]: e for e in data["entries"]}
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
    assert "truncated" in found and "scanned" in found

    folder_hit = fm.search("root-1", "", "download")
    assert any(e["is_dir"] and e["path"] == "Download" for e in folder_hit["entries"])

    fuzzy = fm.search("root-1", "", "cttn")
    assert [e["name"] for e in fuzzy["entries"]] == ["catatan.txt"]
    fuzzy_folder = fm.search("root-1", "", "dwnld")
    assert any(e["is_dir"] and e["name"] == "Download" for e in fuzzy_folder["entries"])
    multi = fm.search("root-1", "", "download catatan")
    assert [e["path"] for e in multi["entries"]] == ["Download/catatan.txt"]
    multi_slash = fm.search("root-1", "", "download/catatan")
    assert [e["path"] for e in multi_slash["entries"]] == ["Download/catatan.txt"]

    many = fm.search("root-1", "", "a", limit=1)
    assert len(many["entries"]) == 1 and many["truncated"] is True

    dups = fm.duplicates("root-1", "")["groups"]
    assert len(dups) == 1
    assert dups[0]["size"] == 8192
    assert sorted(dups[0]["files"]) == ["Download/dup1.bin", "Download/sub/dup2.bin"]

    large = fm.large_files("root-1", "", 4000, limit=10)["entries"]
    assert {e["name"] for e in large} == {"dup1.bin", "dup2.bin"}
    assert large[0]["size"] == 8192

    info = fm.info("root-1", "Download/catatan.txt")
    assert info["sha256"] is None
    assert info["abs_path"].endswith("catatan.txt")
    assert "root-1" == info["root"]

    expected_sha = hashlib.sha256("halo dunia".encode()).hexdigest()
    hashed = fm.hash_file("root-1", "Download/catatan.txt")
    assert hashed["sha256"] == expected_sha
    assert fm.info("root-1", "Download/catatan.txt", include_hash=True)["sha256"] == expected_sha
    located = fm.locate("root-1", "Download/catatan.txt")
    assert located["abs_path"].endswith("catatan.txt") and located["is_file"] is True
    folder_info = fm.info("root-1", "Download")
    assert folder_info["is_dir"] is True and folder_info["sha256"] is None

    stats = fm.stats("root-1", "")
    assert stats["files"] == 5
    assert stats["dirs"] == 4
    assert stats["bytes"] > 16000
    assert stats["disk_total"] > 0
    disk = fm.disk_stats("root-1")
    assert disk["disk_total"] == stats["disk_total"]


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
    info = client.get("/api/fm/info?root=root-1&path=Download/balik.zip").get_json()
    assert info["name"] == "balik.zip" and info["sha256"] is None
    assert client.get("/api/fm/info?root=root-1&path=Download/balik.zip&hash=1").get_json()["sha256"]
    hashed = client.get("/api/fm/hash?root=root-1&path=Download/renamed.txt").get_json()
    assert hashed["sha256"] == hashlib.sha256(b"abc123").hexdigest()
    located = client.get("/api/fm/locate?root=root-1&path=Download/renamed.txt").get_json()
    assert located["abs_path"].endswith("renamed.txt")
    counts = client.get("/api/fm/counts?root=root-1&path=Download&path=Download/New").get_json()
    assert counts["counts"]["Download"] >= 2 and counts["counts"]["Download/New"] is None
    disk = client.get("/api/fm/disk?root=root-1").get_json()
    assert disk["disk_total"] > 0 and "files" not in disk
    stats = client.get("/api/fm/stats?root=root-1").get_json()
    assert stats["files"] >= 1
    assert client.get("/api/fm/search?root=root-1&q=balik").get_json()["entries"][0]["name"] == "balik.zip"
    assert client.get("/api/fm/raw?root=root-1&path=Download/renamed.txt").headers["Cache-Control"].startswith("private")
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
    py_counts = py.counts("root-1", ["sub", "sub/b.txt"])["counts"]
    py_dups = py.duplicates("root-1", "")["groups"]
    py_hash = py.hash_file("root-1", "a.txt")["sha256"]
    py_info = py.info("root-1", "a.txt")
    py_search = py.search("root-1", "", "b.txt")["entries"]
    py_fuzzy = py.search("root-1", "", "btt")["entries"]
    py_path = py.search("root-1", "", "sub b")["entries"]
    py_stats = py.stats("root-1", "")

    monkeypatch.setenv("SCRAPIX_RUST_FM", binary)
    rs_entries = rs.list_dir("root-1", "")["entries"]
    rs_counts = rs.counts("root-1", ["sub", "sub/b.txt"])["counts"]
    rs_dups = rs.duplicates("root-1", "")["groups"]
    rs_hash = rs.hash_file("root-1", "a.txt")["sha256"]
    rs_info = rs.info("root-1", "a.txt")
    rs_search = rs.search("root-1", "", "b.txt")["entries"]
    rs_fuzzy = rs.search("root-1", "", "btt")["entries"]
    rs_path = rs.search("root-1", "", "sub b")["entries"]
    rs_stats = rs.stats("root-1", "")

    assert [e["name"] for e in rs_entries] == [e["name"] for e in py_entries]
    assert rs_counts == py_counts
    assert sorted(tuple(g["files"]) for g in rs_dups) == sorted(tuple(g["files"]) for g in py_dups)
    assert rs_hash == py_hash
    assert rs_info["sha256"] is None and py_info["sha256"] is None
    assert [e["path"] for e in rs_search] == [e["path"] for e in py_search]
    assert [e["path"] for e in rs_fuzzy] == [e["path"] for e in py_fuzzy]
    assert [e["path"] for e in rs_path] == [e["path"] for e in py_path]
    assert (rs_stats["files"], rs_stats["dirs"], rs_stats["bytes"]) == (
        py_stats["files"], py_stats["dirs"], py_stats["bytes"]
    )


def test_thumbnail_generation_and_web_route(tmp_path):
    from PIL import Image

    app_root = tmp_path / "out"
    app_root.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    src = storage / "photo.jpg"
    Image.new("RGB", (2400, 1600), (30, 130, 90)).save(src, "JPEG")
    (storage / "note.txt").write_text("teks", encoding="utf-8")

    service = FileManagerService(app_root, [str(storage)], cache_dir=tmp_path / "cache")
    thumb = service.thumbnail("root-1", "photo.jpg", width=400)
    assert thumb.is_file()
    with Image.open(thumb) as opened:
        assert opened.size == (400, 267)
    first_mtime = thumb.stat().st_mtime_ns
    again = service.thumbnail("root-1", "photo.jpg", width=400)
    assert again == thumb and again.stat().st_mtime_ns == first_mtime
    with pytest.raises(FmError):
        service.thumbnail("root-1", "note.txt", width=400)

    client = create_app(
        app_root,
        allow_any_url=True,
        fm_roots=[str(storage)],
    ).test_client()
    resp = client.get("/api/fm/thumb?root=root-1&path=photo.jpg&w=300")
    assert resp.status_code == 200
    assert resp.mimetype == "image/jpeg"
    assert resp.headers["Cache-Control"].startswith("private")
    assert client.get("/api/fm/thumb?root=root-1&path=note.txt").status_code == 400


def test_list_and_counts_cache_invalidated_on_mutations(fm):
    assert [e["name"] for e in fm.list_dir("root-1", "Download")["entries"]] == ["catatan.txt", "sub"]
    assert fm.counts("root-1", ["Download"])["counts"]["Download"] == 2
    fm.mkdir("root-1", "Download", "Baru")
    assert [e["name"] for e in fm.list_dir("root-1", "Download")["entries"]] == ["Baru", "catatan.txt", "sub"]
    assert fm.counts("root-1", ["Download"])["counts"]["Download"] == 3
    fm.delete("root-1", ["Download/Baru"])
    assert fm.counts("root-1", ["Download"])["counts"]["Download"] == 2


def test_text_read_write_unicode_and_cache_invalidation(fm, tmp_path):
    storage = tmp_path / "storage"
    initial = fm.list_dir("root-1", "Download")["entries"]
    before = next(e for e in initial if e["name"] == "catatan.txt")
    assert fm.counts("root-1", ["Download"])["counts"]["Download"] == 2

    original = fm.read_text("root-1", "Download/catatan.txt")
    assert original["root"] == "root-1"
    assert original["path"] == "Download/catatan.txt"
    assert original["name"] == "catatan.txt"
    assert original["content"] == "halo dunia"
    assert original["size"] == len("halo dunia".encode("utf-8"))
    assert original["abs_path"].endswith("catatan.txt")
    assert isinstance(original["mtime_ms"], int)

    text = "Halo 🌍\nbaris dua — ünïcode\n"
    written = fm.write_text("root-1", "Download/catatan.txt", text)
    assert written["root"] == "root-1"
    assert written["path"] == "Download/catatan.txt"
    assert written["name"] == "catatan.txt"
    assert written["size"] == len(text.encode("utf-8"))
    assert isinstance(written["mtime_ms"], int)
    assert written["abs_path"].endswith("catatan.txt")
    assert (storage / "Download" / "catatan.txt").read_text(encoding="utf-8") == text
    assert fm.read_text("root-1", "Download/catatan.txt")["content"] == text

    after = fm.list_dir("root-1", "Download")["entries"]
    updated = next(e for e in after if e["name"] == "catatan.txt")
    assert updated["size"] == len(text.encode("utf-8"))
    assert updated["size"] != before["size"]
    assert updated["mtime_ms"] == written["mtime_ms"]

    created = fm.write_text("root-1", "Download/baru.txt", "isi baru")
    assert created["path"] == "Download/baru.txt"
    assert (storage / "Download" / "baru.txt").read_text(encoding="utf-8") == "isi baru"
    names = [e["name"] for e in fm.list_dir("root-1", "Download")["entries"]]
    assert "baru.txt" in names
    assert fm.counts("root-1", ["Download"])["counts"]["Download"] == 3

    with pytest.raises(FmError):
        fm.write_text("root-1", "Download/baru.txt", 123)
    with pytest.raises(FmError):
        fm.write_text("root-1", "Download/baru.txt", None)


def test_text_read_write_rejections_and_safety(fm, tmp_path):
    storage = tmp_path / "storage"
    outside_dir = tmp_path / "outside_dir"
    outside_dir.mkdir()
    outside_file = tmp_path / "outside.txt"
    outside_file.write_text("rahasia", encoding="utf-8")

    # Path validation
    for bad in ("../evil.txt", "Download/../../evil.txt", "/etc/passwd", "", ".", None):
        with pytest.raises(FmError):
            fm.write_text("root-1", bad, "x")
    with pytest.raises(FmError):
        fm.write_text("nope", "a.txt", "x")
    with pytest.raises(FmError):
        fm.write_text("root-1", "tidak-ada-folder/a.txt", "x")
    with pytest.raises(FmError):
        fm.write_text("root-1", "Download", "x")
    with pytest.raises(FmError):
        fm.write_text("root-1", "Download/sub", "x")

    # Size limit (bytes, not characters)
    with pytest.raises(FmError):
        fm.write_text("root-1", "Download/too-big.txt", "é" * 1_000_001)
    assert not (storage / "Download" / "too-big.txt").exists()
    with pytest.raises(FmError):
        fm.write_text("root-1", "Download/too-big.txt", "x" * 2_000_001)

    # Symlink target and symlink parent
    try:
        os.symlink(outside_file, storage / "link.txt")
        os.symlink(outside_dir, storage / "linkdir")
    except OSError:
        return
    with pytest.raises(FmError):
        fm.write_text("root-1", "link.txt", "pwn")
    assert outside_file.read_text(encoding="utf-8") == "rahasia"
    with pytest.raises(FmError):
        fm.write_text("root-1", "linkdir/new.txt", "pwn")
    assert not (outside_dir / "new.txt").exists()
    with pytest.raises(FmError):
        fm.read_text("root-1", "link.txt")
    (outside_dir / "outside.txt").write_text("rahasia", encoding="utf-8")
    with pytest.raises(FmError):
        fm.read_text("root-1", "linkdir/outside.txt")

    # Read rejections
    (storage / "Download" / "binary.bin").write_bytes(b"abc\x00def")
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download/binary.bin")
    (storage / "Download" / "invalid-utf8.txt").write_bytes(b"\xff\xfe\xfd")
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download/invalid-utf8.txt")
    (storage / "Download" / "max.txt").write_bytes(b"a" * 2_000_001)
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download/max.txt")
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download/catatan.txt", max_bytes=2)
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download")
    with pytest.raises(FmError):
        fm.read_text("root-1", "Download/missing.txt")
    with pytest.raises(FmError):
        fm.read_text("root-1", "../outside.txt")
    with pytest.raises(FmError):
        fm.read_text("root-1", "/etc/passwd")


def test_web_text_routes_roundtrip_and_errors(tmp_path):
    app_root = tmp_path / "out"
    app_root.mkdir()
    storage = tmp_path / "storage"
    storage.mkdir()
    (storage / "note.txt").write_text("awal", encoding="utf-8")
    (storage / "binary.bin").write_bytes(b"\x00\x01\x02")
    info_dir = storage / "folder"
    info_dir.mkdir()
    client = create_app(
        app_root,
        allow_any_url=True,
        fm_roots=[str(storage)],
    ).test_client()

    got = client.get("/api/fm/text?root=root-1&path=note.txt")
    assert got.status_code == 200
    body = got.get_json()
    assert body["content"] == "awal"
    assert body["root"] == "root-1" and body["path"] == "note.txt"

    text = "halo ✨\nbaris baru"
    saved = client.post("/api/fm/text", json={
        "root": "root-1", "path": "note.txt", "content": text,
    })
    assert saved.status_code == 200
    payload = saved.get_json()
    assert payload["ok"] is True
    assert payload["file"]["path"] == "note.txt"
    assert payload["file"]["size"] == len(text.encode("utf-8"))
    assert client.get("/api/fm/text?root=root-1&path=note.txt").get_json()["content"] == text

    new = client.post("/api/fm/text", json={
        "root": "root-1", "path": "sub/baru.txt", "content": "x",
    })
    assert new.status_code == 404
    created = client.post("/api/fm/text", json={
        "root": "root-1", "path": "baru.txt", "content": "baru",
    })
    assert created.status_code == 200
    assert (storage / "baru.txt").read_text(encoding="utf-8") == "baru"

    assert client.get("/api/fm/text?root=root-1&path=missing.txt").status_code == 404
    assert client.get("/api/fm/text?root=root-1&path=../note.txt").status_code == 400
    assert client.get("/api/fm/text?root=root-1&path=binary.bin").status_code == 400
    assert client.get("/api/fm/text?root=root-1&path=folder").status_code == 400
    assert client.post("/api/fm/text", json={
        "root": "root-1", "path": "../evil.txt", "content": "x",
    }).status_code == 400
    assert client.post("/api/fm/text", json={
        "root": "root-1", "path": "folder", "content": "x",
    }).status_code == 400
    assert client.post("/api/fm/text", json={
        "root": "root-1", "path": "note.txt", "content": "x" * 2_000_001,
    }).status_code == 400
    assert client.post("/api/fm/text", data="bukan json", content_type="text/plain").status_code == 415
