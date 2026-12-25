from __future__ import annotations

import base64
import hashlib
import io
import json
import socket
import subprocess
import threading
import time
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from scrapix import downloader as dl
from scrapix import file_tools as ft

HAS_FFMPEG = dl.has_ffmpeg()


@pytest.fixture()
def root(tmp_path: Path) -> Path:
    base = tmp_path / "root"
    base.mkdir()
    return base


def _pdf(path: Path, text: str = "Hello Scrapix") -> None:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.set_font("helvetica", size=14)
    pdf.cell(0, 10, text)
    pdf.output(str(path))


def _make_mp4(path: Path, seconds: int = 1) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc=duration={seconds}:size=64x64:rate=15",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-shortest", str(path),
        ],
        check=True,
    )


def _make_wav(path: Path, seconds: float = 1.0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}",
            str(path),
        ],
        check=True,
    )


def _make_mp3(path: Path, seconds: float = 0.5) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
            "-t", str(seconds), "-c:a", "libmp3lame", "-q:a", "5",
            str(path),
        ],
        check=True,
    )


# ---------------------------------------------------------------------------
# File manager safety and operations


def test_list_dir_safety_and_sorting(root: Path, tmp_path: Path):
    (root / "b.txt").write_text("b")
    (root / "A.txt").write_text("a")
    (root / "folder").mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (root / "escape.txt").symlink_to(outside)
    (root / "escape_dir").symlink_to(tmp_path)

    listing = ft.list_dir(root)
    names = [entry["name"] for entry in listing["entries"]]
    assert names[0] == "folder"
    assert "b.txt" in names and "A.txt" in names
    assert "escape.txt" not in names
    assert "escape_dir" not in names
    assert "path" in listing and "entries" in listing
    assert {"name", "path", "is_dir", "size", "mtime", "ext"} <= set(
        listing["entries"][0]
    )

    with pytest.raises(ft.ToolkitError):
        ft.list_dir(root, "../")
    with pytest.raises(ft.ToolkitError):
        ft.list_dir(root, "escape_dir")
    with pytest.raises(ft.ToolkitError):
        ft.list_dir(tmp_path / "missing")


def test_mkdir_rename_delete_and_validation(root: Path):
    folder = ft.mkdir(root, "", "docs")
    assert folder["is_dir"] and folder["path"] == "docs"
    with pytest.raises(ft.ToolkitError):
        ft.mkdir(root, "", "docs")

    nested = ft.mkdir(root, "docs", "sub")
    assert nested["path"] == "docs/sub"
    (root / "docs" / "sub" / "a.txt").write_text("data")

    renamed = ft.rename(root, "docs/sub", "renamed")
    assert renamed["path"] == "docs/renamed"
    assert (root / "docs" / "renamed" / "a.txt").read_text() == "data"

    for bad in ("", ".", "..", "a/b", "a\\b"):
        with pytest.raises(ft.ToolkitError):
            ft.rename(root, "docs/renamed", bad)
        with pytest.raises(ft.ToolkitError):
            ft.mkdir(root, "", bad)

    assert ft.delete_paths(root, ["docs/renamed/a.txt"]) == 1
    assert not (root / "docs" / "renamed" / "a.txt").exists()
    assert ft.delete_paths(root, ["docs"]) == 1
    assert not (root / "docs").exists()
    with pytest.raises(ft.ToolkitError):
        ft.delete_paths(root, [""])
    with pytest.raises(ft.ToolkitError):
        ft.delete_paths(root, ["../outside"])
    with pytest.raises(ft.ToolkitError):
        ft.delete_paths(root, ["missing.txt"])


def test_write_and_read_text_file(root: Path):
    entry = ft.write_text_file(root, "src/demo.py", "print('héllo')\n")
    assert entry["path"] == "src/demo.py"
    assert entry["name"] == "demo.py"
    assert entry["ext"] == "py"
    assert (root / "src" / "demo.py").read_text(encoding="utf-8") == "print('héllo')\n"

    data = ft.read_text_file(root, "src/demo.py")
    assert data["path"] == "src/demo.py"
    assert data["content"] == "print('héllo')\n"

    (root / "bad.txt").write_bytes(b"ok\xffbad")
    assert ft.read_text_file(root, "bad.txt")["content"] == "ok\ufffdbad"

    with pytest.raises(ft.ToolkitError):
        ft.read_text_file(root, "src/demo.py", max_bytes=2)
    with pytest.raises(ft.ToolkitError):
        ft.write_text_file(root, "../escape.txt", "no")
    with pytest.raises(ft.ToolkitError):
        ft.write_text_file(root, "src/demo.py", "x" * (ft.MAX_TEXT_BYTES + 1))
    with pytest.raises(ft.ToolkitError):
        ft.read_text_file(root, "missing.txt")


# ---------------------------------------------------------------------------
# Archives


def test_extract_zip_zip_slip_and_default_dest(root: Path, tmp_path: Path):
    archive = root / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("folder/a.txt", "alpha")
        zf.writestr("b.txt", "beta")

    result = ft.extract_archive(root, "bundle.zip")
    assert result["dest"] == "bundle"
    assert result["files"] == ["bundle/b.txt", "bundle/folder/a.txt"]
    assert (root / "bundle" / "folder" / "a.txt").read_text() == "alpha"

    # Existing destination name gets a unique default.
    second = ft.extract_archive(root, "bundle.zip")
    assert second["dest"] == "bundle_extracted"

    # Explicit traversal destination is rejected.
    with pytest.raises(ft.ToolkitError):
        ft.extract_archive(root, "bundle.zip", "../escape")

    evil = root / "evil.zip"
    with zipfile.ZipFile(evil, "w") as zf:
        zf.writestr("../escape.txt", "bad")
    with pytest.raises(ft.ToolkitError):
        ft.extract_archive(root, "evil.zip")
    assert not (tmp_path / "escape.txt").exists()

    link_zip = root / "link.zip"
    with zipfile.ZipFile(link_zip, "w") as zf:
        info = zipfile.ZipInfo("link")
        info.create_system = 3
        info.external_attr = (0o120777 << 16)
        zf.writestr(info, "/etc/passwd")
    with pytest.raises(ft.ToolkitError):
        ft.extract_archive(root, "link.zip")


def test_extract_tar_gz_and_gz(root: Path):
    import tarfile

    tgz = root / "data.tar.gz"
    with tarfile.open(tgz, "w:gz") as tf:
        payload = b"tar content"
        info = tarfile.TarInfo("inner/file.txt")
        info.size = len(payload)
        tf.addfile(info, io.BytesIO(payload))
    result = ft.extract_archive(root, "data.tar.gz")
    assert result["dest"] == "data"
    assert result["files"] == ["data/inner/file.txt"]
    assert (root / "data" / "inner" / "file.txt").read_bytes() == b"tar content"

    import gzip

    gz = root / "note.txt.gz"
    with gzip.open(gz, "wb") as fh:
        fh.write(b"hello gz")
    gz_result = ft.extract_archive(root, "note.txt.gz")
    assert gz_result["dest"] == "note.txt"
    assert gz_result["files"] == ["note.txt/note.txt"]
    assert (root / "note.txt" / "note.txt").read_bytes() == b"hello gz"

    evil_tar = root / "evil.tar"
    with tarfile.open(evil_tar, "w") as tf:
        info = tarfile.TarInfo("../bad.txt")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    with pytest.raises(ft.ToolkitError):
        ft.extract_archive(root, "evil.tar")


def test_compress_archive_zip(root: Path):
    (root / "docs").mkdir()
    (root / "docs" / "a.txt").write_text("A")
    (root / "b.txt").write_text("B")

    result = ft.compress_archive(root, ["docs/a.txt", "b.txt"], "bundle.zip")
    # Archive is created next to the first selected path.
    assert result["path"] == "docs/bundle.zip"
    assert result["size"] > 0
    with zipfile.ZipFile(root / "docs" / "bundle.zip") as zf:
        assert sorted(zf.namelist()) == ["b.txt", "docs/a.txt"]
        assert zf.read("docs/a.txt") == b"A"

    # Unique archive names when target already exists.
    second = ft.compress_archive(root, ["b.txt"], "bundle.zip")
    assert second["path"] != "docs/bundle.zip"
    assert second["path"] == "bundle.zip"
    assert second["path"].endswith(".zip")

    with pytest.raises(ft.ToolkitError):
        ft.compress_archive(root, ["b.txt"], "bundle.txt")
    with pytest.raises(ft.ToolkitError):
        ft.compress_archive(root, ["b.txt"], "../bundle.zip")
    with pytest.raises(ft.ToolkitError):
        ft.compress_archive(root, ["b.txt"], "bundle.zip", fmt="tar")
    with pytest.raises(ft.ToolkitError):
        ft.compress_archive(root, ["missing.txt"], "bundle.zip")


# ---------------------------------------------------------------------------
# Search, duplicates, large files, upload/download


def test_search_duplicates_large_files(root: Path):
    (root / "a").mkdir()
    (root / "b").mkdir()
    data = b"same content"
    (root / "a" / "Report-Final.txt").write_bytes(data)
    (root / "b" / "report-final-copy.txt").write_bytes(data)
    (root / "unique.txt").write_bytes(b"unique")
    (root / "big.bin").write_bytes(b"x" * 1_100_000)

    results = ft.search_files(root, "REPORT")
    assert {item["path"] for item in results} == {
        "a/Report-Final.txt", "b/report-final-copy.txt"
    }
    assert all({"path", "name", "size", "mtime", "is_dir"} <= set(item) for item in results)
    assert ft.search_files(root, "nomatch") == []
    with pytest.raises(ft.ToolkitError):
        ft.search_files(root, "   ")

    groups = ft.duplicate_files(root)
    assert len(groups) == 1
    group = groups[0]
    assert group["size"] == len(data)
    assert group["hash"] == hashlib.sha256(data).hexdigest()
    assert [f["path"] for f in group["files"]] == [
        "a/Report-Final.txt", "b/report-final-copy.txt"
    ]

    big = ft.large_files(root, min_mb=1)
    assert [item["path"] for item in big] == ["big.bin"]
    assert big[0]["size"] == 1_100_000


def test_download_path_and_save_upload(root: Path):
    (root / "file.txt").write_text("ok")
    resolved = ft.file_path_for_download(root, "file.txt")
    assert resolved.is_file() and resolved.read_text() == "ok"
    with pytest.raises(ft.ToolkitError):
        ft.file_path_for_download(root, "missing.txt")
    with pytest.raises(ft.ToolkitError):
        ft.file_path_for_download(root, "../file.txt")
    with pytest.raises(ft.ToolkitError):
        ft.file_path_for_download(root, "")

    first = ft.save_upload(root, "uploads", "photo.jpg", b"jpgdata")
    assert first["path"] == "uploads/photo.jpg"
    second = ft.save_upload(root, "uploads", "photo.jpg", b"jpgdata2")
    assert second["path"] != first["path"]
    assert (root / second["path"]).read_bytes() == b"jpgdata2"

    cleaned = ft.save_upload(root, "uploads", "../../evil.txt", b"safe")
    assert cleaned["path"] == "uploads/evil.txt"
    assert not (root.parent / "evil.txt").exists()
    with pytest.raises(ft.ToolkitError):
        ft.save_upload(root, "uploads", "a.txt", "notbytes")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Media tools


def test_image_compress_resizes_strips_exif_and_flattens(root: Path, tmp_path: Path):
    src = tmp_path / "photo.jpg"
    im = Image.new("RGB", (400, 200), (20, 100, 180))
    exif = Image.Exif()
    exif[0x010F] = "FakeMaker"
    im.save(src, quality=95, exif=exif)
    out = tmp_path / "out"

    result = ft.process_media(
        "image_compress", src, out, {"max_side": 100, "format": "webp", "quality": 60}
    )
    assert len(result) == 1
    target = result[0]
    assert target.name == "photo_compressed.webp"
    with Image.open(target) as compressed:
        assert compressed.size == (100, 50)
        assert compressed.format == "WEBP"
        assert not compressed.getexif()

    again = ft.process_media("image_compress", src, out, {"max_side": 50})[0]
    assert again.name.startswith("photo_compressed")
    assert again.suffix == ".jpg"
    assert again != target

    rgba = tmp_path / "alpha.png"
    transparent = Image.new("RGBA", (20, 10), (255, 0, 0, 0))
    transparent.putpixel((10, 5), (0, 0, 255, 255))
    transparent.save(rgba)
    jpg = ft.process_media("image_compress", rgba, out, {"format": "jpg"})[0]
    with Image.open(jpg) as flat:
        assert flat.mode == "RGB"
        # Transparent areas become white.
        r, g, b = flat.getpixel((0, 0))[:3]
        assert r > 240 and g > 240 and b > 240

    with pytest.raises(ft.ToolkitError):
        ft.process_media("image_compress", src, out, {"format": "bmp"})
    with pytest.raises(ft.ToolkitError):
        ft.process_media("image_compress", src, out, {"quality": 0})


def test_pdf_compress_and_encryption_error(root: Path, tmp_path: Path):
    from pypdf import PdfReader, PdfWriter

    src = tmp_path / "doc.pdf"
    _pdf(src)
    out = tmp_path / "out"
    result = ft.process_media("pdf_compress", src, out)
    assert result[0].name == "doc_compressed.pdf"
    assert result[0].read_bytes().startswith(b"%PDF")
    assert len(PdfReader(str(result[0])).pages) == 1

    encrypted = tmp_path / "locked.pdf"
    writer = PdfWriter(clone_from=str(src))
    writer.encrypt("secret")
    with encrypted.open("wb") as fh:
        writer.write(fh)
    with pytest.raises(ft.ToolkitError):
        ft.process_media("pdf_compress", encrypted, out)


def test_strip_metadata_image_pdf(root: Path, tmp_path: Path):
    from pypdf import PdfReader, PdfWriter

    src = tmp_path / "pic.png"
    im = Image.new("RGB", (30, 30), (0, 128, 0))
    exif = Image.Exif()
    exif[0x013B] = "Someone"
    im.save(src, exif=exif)
    out = tmp_path / "out"
    clean = ft.process_media("strip_metadata", src, out)[0]
    assert clean.name == "pic_clean.png"
    with Image.open(clean) as stripped:
        assert not stripped.getexif()
        assert stripped.size == (30, 30)

    pdf_path = tmp_path / "meta.pdf"
    _pdf(pdf_path)
    writer = PdfWriter(clone_from=str(pdf_path))
    writer.add_metadata({"/Title": "Secret Title", "/Author": "Secret Author"})
    with pdf_path.open("wb") as fh:
        writer.write(fh)
    assert PdfReader(str(pdf_path)).metadata

    pdf_clean = ft.process_media("strip_metadata", pdf_path, out)[0]
    assert pdf_clean.name == "meta_clean.pdf"
    metadata = PdfReader(str(pdf_clean)).metadata
    assert not metadata or not metadata.get("/Title")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_ffmpeg_media_operations(root: Path, tmp_path: Path):
    out = tmp_path / "out"
    wav = tmp_path / "tone.wav"
    _make_wav(wav, 1.0)
    mp4 = tmp_path / "clip.mp4"
    _make_mp4(mp4, 1)

    # strip_metadata media keeps extension and works for audio/video.
    clean_wav = ft.process_media("strip_metadata", wav, out)[0]
    assert clean_wav.name == "tone_clean.wav" and clean_wav.stat().st_size > 100

    # extract_audio uses converter and rejects unsupported types.
    mp3 = ft.process_media("extract_audio", wav, out)[0]
    assert mp3.suffix == ".mp3" and mp3.stat().st_size > 100
    bad = tmp_path / "x.txt"
    bad.write_text("no")
    with pytest.raises(ft.ToolkitError):
        ft.process_media("extract_audio", bad, out)

    gif = ft.process_media("video_gif", mp4, out)[0]
    assert gif.read_bytes()[:6] in (b"GIF89a", b"GIF87a")

    # trim video and audio
    trimmed_video = ft.process_media(
        "trim_media", mp4, out, {"start": 0, "end": 0.5}
    )[0]
    assert trimmed_video.name == "clip_trim.mp4"
    assert trimmed_video.stat().st_size > 100
    trimmed_audio = ft.process_media(
        "trim_media", wav, out, {"start": 0.1, "end": 0.6}
    )[0]
    assert trimmed_audio.name == "tone_trim.mp3"
    assert trimmed_audio.stat().st_size > 100
    with pytest.raises(ft.ToolkitError):
        ft.process_media("trim_media", mp4, out, {"start": 1, "end": 0.5})
    with pytest.raises(ft.ToolkitError):
        ft.process_media("trim_media", mp4, out, {"start": -1, "end": 2})
    with pytest.raises(ft.ToolkitError):
        ft.process_media("trim_media", mp4, out, {"start": 0})

    # video compress with crf and target_mb
    compressed = ft.process_media("video_compress", mp4, out, {"crf": 30})[0]
    assert compressed.name == "clip_compressed.mp4"
    assert compressed.read_bytes()[4:8] == b"ftyp"
    compressed2 = ft.process_media(
        "video_compress", mp4, out, {"target_mb": 0.2}
    )[0]
    assert compressed2.exists() and compressed2.stat().st_size > 100


# ---------------------------------------------------------------------------
# Music library


def test_music_list_and_lyrics(root: Path):
    (root / "music").mkdir()
    (root / "music" / "Artist - Song Name.mp3").write_bytes(b"fake mp3")
    (root / "music" / "ARTIST - SONG NAME.LRC").write_text(
        "[00:00.00]Hello lyric", encoding="utf-8"
    )
    (root / "music" / "Just Title.flac").write_bytes(b"fake flac")
    (root / "music" / "note.txt").write_text("ignore")

    tracks = ft.music_list(root)
    by_name = {item["name"]: item for item in tracks}
    assert set(by_name) == {"Artist - Song Name.mp3", "Just Title.flac"}

    song = by_name["Artist - Song Name.mp3"]
    assert song["artist"] == "Artist"
    assert song["title"] == "Song Name"
    assert song["album"] == ""
    assert song["duration"] == 0.0
    assert song["has_art"] is False
    assert song["ext"] == "mp3"
    assert song["path"] == "music/Artist - Song Name.mp3"
    assert song["url_path"].endswith("Artist%20-%20Song%20Name.mp3")
    assert song["has_lyrics"] is True

    other = by_name["Just Title.flac"]
    assert other["artist"] == ""
    assert other["title"] == "Just Title"
    assert other["album"] == ""
    assert other["duration"] == 0.0
    assert other["has_art"] is False
    assert other["has_lyrics"] is False

    with pytest.raises(ft.ToolkitError, match="Cover tidak ditemukan"):
        ft.music_art(root, song["path"])
    with pytest.raises(ft.ToolkitError):
        ft.music_art(root, "note.txt")
    with pytest.raises(ft.ToolkitError):
        ft.music_art(root, "../music/Artist - Song Name.mp3")

    assert ft.music_lyrics(root, song["path"]) == "[00:00.00]Hello lyric"
    with pytest.raises(ft.ToolkitError):
        ft.music_lyrics(root, other["path"])
    with pytest.raises(ft.ToolkitError):
        ft.music_lyrics(root, "../music/Artist - Song Name.mp3")

    # Very large lyrics are capped at 100 KB.
    (root / "music" / "Big.mp3").write_bytes(b"x")
    (root / "music" / "Big.lrc").write_text("a" * (ft.MAX_LYRICS_BYTES + 100))
    assert len(ft.music_lyrics(root, "music/Big.mp3").encode()) == ft.MAX_LYRICS_BYTES


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_music_metadata_and_cover_art(root: Path):
    pytest.importorskip("mutagen")
    from mutagen.id3 import APIC, ID3, TALB, TIT2, TPE1

    music_dir = root / "music"
    music_dir.mkdir()
    track_path = music_dir / "raw-file-name.mp3"
    _make_mp3(track_path, seconds=0.5)

    cover_buf = io.BytesIO()
    Image.new("RGB", (8, 8), (200, 30, 30)).save(cover_buf, format="JPEG")
    cover_bytes = cover_buf.getvalue()

    tags = ID3()
    tags.add(TIT2(encoding=3, text=["Tagged Title"]))
    tags.add(TPE1(encoding=3, text=["Tagged Artist"]))
    tags.add(TALB(encoding=3, text=["Tagged Album"]))
    tags.add(
        APIC(
            encoding=3,
            mime="image/jpeg",
            type=3,
            desc="Cover",
            data=cover_bytes,
        )
    )
    tags.save(str(track_path))

    tracks = ft.music_list(root)
    assert len(tracks) == 1
    track = tracks[0]
    assert track["title"] == "Tagged Title"
    assert track["artist"] == "Tagged Artist"
    assert track["album"] == "Tagged Album"
    assert 0 < track["duration"] < 5
    assert isinstance(track["duration"], float)
    assert track["has_art"] is True
    assert track["path"] == "music/raw-file-name.mp3"
    assert track["has_lyrics"] is False

    art_bytes, mime = ft.music_art(root, track["path"])
    assert art_bytes == cover_bytes
    assert mime == "image/jpeg"

    with pytest.raises(ft.ToolkitError):
        ft.music_art(root, "../raw-file-name.mp3")
    with pytest.raises(ft.ToolkitError):
        ft.music_art(root, "music/missing.mp3")


# ---------------------------------------------------------------------------
# Network tools


def test_ping_check_port_and_wake_on_lan(root: Path):
    with pytest.raises(ft.ToolkitError):
        ft.ping_host("")
    with pytest.raises(ft.ToolkitError):
        ft.ping_host("-c 10 evil")
    with pytest.raises(ft.ToolkitError):
        ft.ping_host("example.com;rm -rf /")
    with pytest.raises(ft.ToolkitError):
        ft.ping_host("example.com", count=0)

    ping = ft.ping_host("127.0.0.1", count=1)
    assert ping["host"] == "127.0.0.1"
    assert isinstance(ping["reachable"], bool)
    assert isinstance(ping["output"], str)

    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    open_port = server.getsockname()[1]
    try:
        info = ft.check_port("127.0.0.1", open_port, timeout=2)
        assert info["open"] is True
        assert info["port"] == open_port
        assert info["latency_ms"] >= 0
    finally:
        server.close()

    closed = ft.check_port("127.0.0.1", open_port, timeout=0.5)
    assert closed["open"] is False
    assert "error" in closed
    with pytest.raises(ft.ToolkitError):
        ft.check_port("127.0.0.1", 70000)

    assert ft.wake_on_lan("aa:bb:cc:dd:ee:ff") == {
        "mac": "AA:BB:CC:DD:EE:FF",
        "sent": True,
    }
    assert ft.wake_on_lan("AA-BB-CC-DD-EE-FF")["sent"] is True
    assert ft.wake_on_lan("aabb.ccdd.eeff")["sent"] is True
    for bad_mac in ("", "aa:bb:cc", "zz:bb:cc:dd:ee:ff", "aabbccddeeff00"):
        with pytest.raises(ft.ToolkitError):
            ft.wake_on_lan(bad_mac)


def test_http_test_with_mock(monkeypatch: pytest.MonkeyPatch):
    import requests

    captured: dict = {}

    class FakeResponse:
        status_code = 201
        headers = {"Content-Type": "text/plain"}
        encoding = "utf-8"
        url = "https://example.test/final"

        def iter_content(self, chunk_size=1):
            yield b"hello "
            yield b"world"
            yield b"x" * 300_000

        def close(self):
            captured["closed"] = True

    def fake_request(method, url, **kwargs):
        captured.update(method=method, url=url, kwargs=kwargs)
        return FakeResponse()

    monkeypatch.setattr(requests, "request", fake_request)
    result = ft.http_test(
        "https://example.test/start",
        method="post",
        headers={"X-Test": "1"},
        body="payload",
    )
    assert result["status"] == 201
    assert result["headers"] == {"Content-Type": "text/plain"}
    assert result["body"].startswith("hello world")
    assert len(result["body"].encode()) <= ft.MAX_HTTP_PREVIEW
    assert result["url"] == "https://example.test/final"
    assert isinstance(result["elapsed_ms"], int)
    assert captured["method"] == "POST"
    assert captured["kwargs"]["headers"] == {"X-Test": "1"}
    assert captured["kwargs"]["data"] == "payload"
    assert captured["kwargs"]["stream"] is True
    assert captured["closed"] is True

    patch_result = ft.http_test("https://example.test/start", method="patch")
    assert patch_result["status"] == 201
    assert captured["method"] == "PATCH"

    options_result = ft.http_test("https://example.test/start", method="OPTIONS")
    assert options_result["status"] == 201
    assert captured["method"] == "OPTIONS"

    with pytest.raises(ft.ToolkitError):
        ft.http_test("https://example.test/start", method="TRACE")

    def failing_request(*args, **kwargs):
        raise requests.ConnectionError("no route")

    monkeypatch.setattr(requests, "request", failing_request)
    with pytest.raises(ft.ToolkitError):
        ft.http_test("https://example.test/")

    with pytest.raises(ft.ToolkitError):
        ft.http_test("ftp://example.test/")
    with pytest.raises(ft.ToolkitError):
        ft.http_test("not a url")


def test_dns_lookup_validation_and_doh(monkeypatch: pytest.MonkeyPatch):
    import requests

    for bad_host in ("", "   ", "bad host", "bad_host!", "a" * 254, "-bad.com", "bad..com"):
        with pytest.raises(ft.ToolkitError):
            ft.dns_lookup(bad_host)
    for bad_host in (None, 123):
        with pytest.raises(ft.ToolkitError):
            ft.dns_lookup(bad_host)  # type: ignore[arg-type]
    with pytest.raises(ft.ToolkitError):
        ft.dns_lookup("example.com", "PTR")
    with pytest.raises(ft.ToolkitError):
        ft.dns_lookup("93.184.216.34", "MX")

    calls: list[dict] = []
    payloads = {
        "A": {
            "Status": 0,
            "Answer": [
                {"name": "example.com", "type": 1, "data": "93.184.216.34"},
                {"name": "example.com", "type": 1, "data": "93.184.216.35"},
            ],
        },
        "MX": {
            "Status": 0,
            "Answer": [{"name": "example.com", "type": 15, "data": "10 mail.example.com."}],
        },
        "TXT": {
            "Status": 0,
            "Answer": [{"name": "example.com", "type": 16, "data": '"v=spf1 -all"'}],
        },
    }

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def json(self):
            return self.payload

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append({
            "url": url,
            "params": dict(params or {}),
            "headers": dict(headers or {}),
            "timeout": timeout,
        })
        return FakeResponse(payloads[params["type"]])

    monkeypatch.setattr(requests, "get", fake_get)
    a_result = ft.dns_lookup("example.com.")
    assert a_result == {
        "host": "example.com.",
        "type": "A",
        "records": ["93.184.216.34", "93.184.216.35"],
        "source": "doh",
    }
    assert calls[-1] == {
        "url": "https://cloudflare-dns.com/dns-query",
        "params": {"name": "example.com.", "type": "A"},
        "headers": {"Accept": "application/dns-json"},
        "timeout": 8,
    }
    mx_result = ft.dns_lookup("example.com", "mx")
    assert mx_result["type"] == "MX"
    assert mx_result["records"] == ["10 mail.example.com."]
    assert mx_result["source"] == "doh"
    txt_result = ft.dns_lookup("example.com", "TXT")
    assert txt_result["records"] == ["v=spf1 -all"]

    monkeypatch.setattr(
        requests, "get", lambda *a, **k: FakeResponse({"Status": 3})
    )
    with pytest.raises(ft.ToolkitError, match="Domain tidak ditemukan"):
        ft.dns_lookup("missing.example", "A")


def test_dns_lookup_socket_fallback(monkeypatch: pytest.MonkeyPatch):
    import requests

    def fail_get(*args, **kwargs):
        raise requests.ConnectionError("offline")

    monkeypatch.setattr(requests, "get", fail_get)
    lookups: list[tuple] = []

    def fake_getaddrinfo(host, port, family=0, *args, **kwargs):
        lookups.append((host, port, family))
        if family == socket.AF_INET:
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", 0)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.2", 0)),
            ]
        if family == socket.AF_INET6:
            return [
                (
                    socket.AF_INET6, socket.SOCK_STREAM, 6, "",
                    ("2001:db8::1", 0, 0, 0),
                )
            ]
        return []

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    result = ft.dns_lookup("example.com")
    assert result == {
        "host": "example.com",
        "type": "A",
        "records": ["10.0.0.1", "10.0.0.2"],
        "source": "socket",
    }
    assert lookups[-1][2] == socket.AF_INET

    result6 = ft.dns_lookup("example.com", "AAAA")
    assert result6["records"] == ["2001:db8::1"]
    assert result6["source"] == "socket"
    assert lookups[-1][2] == socket.AF_INET6

    with pytest.raises(ft.ToolkitError, match="DNS lookup gagal"):
        ft.dns_lookup("example.com", "MX")

    def broken_getaddrinfo(*args, **kwargs):
        raise socket.gaierror("no dns")

    monkeypatch.setattr(socket, "getaddrinfo", broken_getaddrinfo)
    with pytest.raises(ft.ToolkitError, match="DNS lookup gagal"):
        ft.dns_lookup("example.com", "A")


def test_tls_inspect_validation():
    with pytest.raises(ft.ToolkitError, match="Gunakan https"):
        ft.tls_inspect("http://example.com")
    for bad in ("", "   ", "ftp://example.com", "https://", "https://bad host"):
        with pytest.raises(ft.ToolkitError):
            ft.tls_inspect(bad)
    with pytest.raises(ft.ToolkitError):
        ft.tls_inspect(123)  # type: ignore[arg-type]
    with pytest.raises(ft.ToolkitError):
        ft.tls_inspect("example.com:99999")
    with pytest.raises(ft.ToolkitError):
        ft.tls_inspect("example.com:abc")
    for bad_port in (0, 65536, -1, "abc", True):
        with pytest.raises(ft.ToolkitError):
            ft.tls_inspect("example.com", port=bad_port)  # type: ignore[arg-type]


def test_tls_inspect_mocked_certificate(monkeypatch: pytest.MonkeyPatch):
    now = time.time()
    valid_from_ts = int(now) - 10 * 86400
    valid_to_ts = int(now) + 12 * 86400 + 3600
    cert = {
        "subject": (
            (("commonName", "example.com"),),
            (("organizationName", "Example Org"),),
        ),
        "issuer": (
            (("commonName", "Example CA"),),
            (("organizationName", "CA Org"),),
        ),
        "notBefore": time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(valid_from_ts)),
        "notAfter": time.strftime("%b %d %H:%M:%S %Y GMT", time.gmtime(valid_to_ts)),
        "subjectAltName": (
            ("DNS", "example.com"),
            ("DNS", "www.example.com"),
            ("IP Address", "93.184.216.34"),
        ),
    }
    captured: dict = {"conns": [], "wraps": [], "raw": [], "tls": []}

    class FakeRaw:
        def __init__(self):
            self.closed = False

        def close(self):
            self.closed = True

    class FakeTLS:
        def __init__(self):
            self.closed = False

        def getpeercert(self):
            return cert

        def version(self):
            return "TLSv1.3"

        def cipher(self):
            return ("TLS_AES_256_GCM_SHA384", "TLSv1.3", 256)

        def close(self):
            self.closed = True

    class FakeContext:
        def wrap_socket(self, sock, server_hostname=None):
            captured["wraps"].append((sock, server_hostname))
            tls = FakeTLS()
            captured["tls"].append(tls)
            return tls

    def fake_create_connection(address, timeout=None):
        raw = FakeRaw()
        captured["raw"].append(raw)
        captured["conns"].append((address, timeout))
        return raw

    monkeypatch.setattr(ft.socket, "create_connection", fake_create_connection)
    monkeypatch.setattr(ft.ssl, "create_default_context", lambda: FakeContext())

    result = ft.tls_inspect("https://example.com:8443/path", timeout=30)
    assert captured["conns"][0] == (("example.com", 8443), 15.0)
    assert captured["wraps"][0][0] is captured["raw"][0]
    assert captured["wraps"][0][1] == "example.com"
    assert result == {
        "host": "example.com",
        "port": 8443,
        "subject": "CN=example.com, O=Example Org",
        "issuer": "CN=Example CA, O=CA Org",
        "valid_from": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(valid_from_ts)),
        "valid_to": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(valid_to_ts)),
        "days_left": 12,
        "san": ["example.com", "www.example.com"],
        "protocol": "TLSv1.3",
        "cipher": "TLS_AES_256_GCM_SHA384",
    }
    assert captured["tls"][0].closed is True

    overridden = ft.tls_inspect("example.com:8443", port=9443, timeout=1)
    assert captured["conns"][-1] == (("example.com", 9443), 1.0)
    assert overridden["host"] == "example.com"
    assert overridden["port"] == 9443
    assert captured["tls"][-1].closed is True


def test_tls_inspect_connection_error(monkeypatch: pytest.MonkeyPatch):
    def fail_connect(*args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(ft.socket, "create_connection", fail_connect)
    with pytest.raises(ft.ToolkitError, match="Gagal memeriksa TLS"):
        ft.tls_inspect("example.com")


# ---------------------------------------------------------------------------
# Utilities


def test_hash_base64_and_json_tools():
    h = ft.hash_text("hello", "sha256")
    assert h["hex"] == hashlib.sha256(b"hello").hexdigest()
    assert h["bits"] == 256
    assert ft.hash_text("hello", "md5")["bits"] == 128
    assert ft.hash_text("hello", "sha1")["bits"] == 160
    assert ft.hash_text("hello", "sha512")["bits"] == 512
    with pytest.raises(ft.ToolkitError):
        ft.hash_text("hello", "bad")

    encoded = ft.base64_transform("héllo", "encode")
    assert encoded["mode"] == "encode"
    assert encoded["output"] == base64.b64encode("héllo".encode()).decode()
    decoded = ft.base64_transform(encoded["output"], "decode")
    assert decoded == {"mode": "decode", "output": "héllo"}
    with pytest.raises(ft.ToolkitError):
        ft.base64_transform("not base64!", "decode")
    with pytest.raises(ft.ToolkitError):
        ft.base64_transform("x", "other")

    formatted = ft.json_tool('{"a":1,"b":[2,3]}', "format")
    assert formatted["valid"] is True
    assert json.loads(formatted["output"]) == {"a": 1, "b": [2, 3]}
    assert "\n" in formatted["output"]
    minified = ft.json_tool('{ "a": 1, "b": [2, 3] }', "minify")
    assert minified == {"valid": True, "output": '{"a":1,"b":[2,3]}'}
    validated = ft.json_tool('{"a": 1}', "validate")
    assert validated["valid"] is True
    invalid = ft.json_tool("{bad", "format")
    assert invalid["valid"] is False
    assert invalid["error"]
    with pytest.raises(ft.ToolkitError):
        ft.json_tool("{}", "unknown")


def test_qr_data_url():
    try:
        import qrcode  # noqa: F401
    except ImportError:
        pytest.skip("qrcode not installed")

    url = ft.qr_data_url("https://example.com/scrapix", size=256)
    assert url.startswith("data:image/png;base64,")
    raw = base64.b64decode(url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as img:
        assert img.size == (256, 256)
    with pytest.raises(ft.ToolkitError):
        ft.qr_data_url("")
    with pytest.raises(ft.ToolkitError):
        ft.qr_data_url("abc", size=10)


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_audio_trim_falls_back_to_m4a_when_encoder_missing(tmp_path: Path, monkeypatch):
    wav = tmp_path / "tone.wav"
    _make_wav(wav, 1.0)
    monkeypatch.setattr(ft, "audio_output_codec", lambda: "m4a")
    out = tmp_path / "out"
    trimmed = ft.process_media("trim_media", wav, out, {"start": 0.1, "end": 0.6})[0]
    assert trimmed.name == "tone_trim.m4a"
    assert trimmed.stat().st_size > 100
