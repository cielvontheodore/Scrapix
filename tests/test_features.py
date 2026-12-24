import io
import json
import time
from pathlib import Path

import pytest

from scrapix import anime as anime_mod
from scrapix import comic_download
from scrapix import comic_shinigami
from scrapix import converter as cv
from scrapix import downloader as dl
from scrapix.cancel import JobCancelled
from scrapix.web import create_app


def make_app(tmp_path, **kwargs):
    outdir = kwargs.pop("outdir", tmp_path / "out")
    return create_app(
        outdir,
        allow_any_url=True,
        cookie_store=tmp_path / "cookies.txt",
        history_store=tmp_path / "history.json",
        **kwargs,
    )


def post(client, path, body):
    return client.post(path, json=body)


def wait_job(client, job_id, timeout=6.0):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/jobs/{job_id}").get_json()
        if job["status"] in ("done", "error", "cancelled"):
            return job
        time.sleep(0.03)
    raise AssertionError("job did not finish")


def png_bytes(color=(20, 180, 90)):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (24, 32), color).save(buf, format="PNG")
    return buf.getvalue()


def pdf_bytes(text="Hello PDF"):
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, text)
    return bytes(pdf.output())


def test_reading_state_persists_across_restarts(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    assert client.get("/api/reading").get_json() == {
        "anime_history": [],
        "comic_history": [],
        "prefs": {
            "comic_source": "shinigami",
            "comic_reader_mode": "auto",
            "anime_skip_seconds": 10,
            "anime_controls_timeout": 3,
            "anime_subtitle_x": 50,
            "anime_subtitle_y": 88,
            "anime_subtitle_size": 100,
        },
    }
    anime = [{
        "key": "show1::1", "showId": "show1", "showTitle": "Show",
        "episode": "1", "time": 42, "duration": 100, "completed": False,
        "updatedAt": 1700000000000,
    }]
    comic = [{
        "key": "m1::c1", "mangaId": "m1", "mangaTitle": "Komik",
        "chapterId": "c1", "chapter": "1", "page": 3, "totalPages": 20,
        "source": "shinigami", "completed": False, "updatedAt": 1700000000001,
    }]
    r = client.put("/api/reading/anime", json={"history": anime})
    assert r.status_code == 200 and r.get_json()["history"][0]["key"] == "show1::1"
    r = client.put("/api/reading/comic", json={"history": comic})
    assert r.status_code == 200 and r.get_json()["history"][0]["source"] == "shinigami"
    r = client.put("/api/reading/prefs", json={
        "comic_source": "shinigami", "comic_reader_mode": "vertical",
        "anime_skip_seconds": 15, "anime_controls_timeout": 5,
        "anime_subtitle_x": 12, "anime_subtitle_y": 70, "anime_subtitle_size": 135,
    })
    assert r.status_code == 200 and r.get_json()["prefs"] == {
        "comic_source": "shinigami", "comic_reader_mode": "vertical",
        "anime_skip_seconds": 15, "anime_controls_timeout": 5,
        "anime_subtitle_x": 12, "anime_subtitle_y": 70, "anime_subtitle_size": 135,
    }
    reading_path = tmp_path / "reading.json"
    assert reading_path.is_file()
    assert reading_path.stat().st_mode & 0o777 == 0o600

    # New Flask app (same storage) behaves like a WebView restart on a new origin.
    restarted = make_app(tmp_path).test_client()
    state = restarted.get("/api/reading").get_json()
    assert state["anime_history"] == anime
    assert state["comic_history"] == comic
    assert state["prefs"]["comic_source"] == "shinigami"
    assert state["prefs"]["comic_reader_mode"] == "vertical"
    assert state["prefs"]["anime_skip_seconds"] == 15
    assert state["prefs"]["anime_controls_timeout"] == 5
    assert state["prefs"]["anime_subtitle_x"] == 12
    assert state["prefs"]["anime_subtitle_y"] == 70
    assert state["prefs"]["anime_subtitle_size"] == 135


def test_reading_migrates_removed_comic_sources(tmp_path):
    reading_path = tmp_path / "reading.json"
    reading_path.write_text(json.dumps({
        "prefs": {"comic_source": "mangadex", "comic_reader_mode": "vertical"},
        "comic_history": [
            {"key": "a", "mangaId": "a", "chapterId": "c", "source": "mangadex"},
            {"key": "b", "mangaId": "b", "chapterId": "c", "source": "comick"},
            {"key": "c", "mangaId": "c", "chapterId": "c", "source": "shinigami"},
            {"key": "d", "mangaId": "d", "chapterId": "c"},
        ],
    }), encoding="utf-8")
    client = make_app(tmp_path).test_client()
    state = client.get("/api/reading").get_json()
    assert state["prefs"]["comic_source"] == "shinigami"
    assert state["prefs"]["comic_reader_mode"] == "vertical"
    assert [entry["key"] for entry in state["comic_history"]] == ["c"]


def test_reading_state_validation_and_clear(tmp_path):
    client = make_app(tmp_path).test_client()
    assert client.put("/api/reading/anime", json={"history": "nope"}).status_code == 400
    assert client.put("/api/reading/comic", json={"history": {}}).status_code == 400
    assert client.put("/api/reading/prefs", json={"comic_source": "bad"}).status_code == 400
    assert client.put("/api/reading/prefs", json={"comic_source": "mangadex"}).status_code == 400
    assert client.put("/api/reading/prefs", json={"comic_source": "comick"}).status_code == 400
    assert client.put("/api/reading/prefs", json={"comic_reader_mode": "bad"}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_skip_seconds": 1}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_skip_seconds": 61}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_skip_seconds": True}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_controls_timeout": 0}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_controls_timeout": 31}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_subtitle_x": -1}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_subtitle_y": 101}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_subtitle_size": 69}).status_code == 400
    assert client.put("/api/reading/prefs", json={"anime_subtitle_size": 181}).status_code == 400
    r = client.put("/api/reading/prefs", json={
        "anime_skip_seconds": 7,
        "anime_subtitle_x": 0, "anime_subtitle_y": 100, "anime_subtitle_size": 180,
    })
    assert r.status_code == 200 and r.get_json()["prefs"]["anime_skip_seconds"] == 7
    assert r.get_json()["prefs"]["anime_controls_timeout"] == 3
    assert r.get_json()["prefs"]["anime_subtitle_x"] == 0
    assert r.get_json()["prefs"]["anime_subtitle_y"] == 100
    assert r.get_json()["prefs"]["anime_subtitle_size"] == 180
    assert client.put("/api/reading/prefs", data="{}", content_type="text/plain").status_code == 415

    big = [{"key": "x" * 5000, "showId": "s", "episode": "1"} for _ in range(120)]
    assert client.put("/api/reading/anime", json={"history": big}).status_code == 400
    assert client.get("/api/reading").get_json()["anime_history"] == []

    client.put("/api/reading/anime", json={"history": [{"key": "a", "showId": "s", "episode": "1"}]})
    client.put("/api/reading/comic", json={"history": [{"key": "c", "mangaId": "m", "chapterId": "c", "source": "shinigami"}]})
    r = client.delete("/api/reading/anime", headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.get_json()["removed"] == 1
    state = client.get("/api/reading").get_json()
    assert state["anime_history"] == [] and len(state["comic_history"]) == 1
    assert client.delete("/api/reading/comic", headers={"Content-Type": "application/json"}).status_code == 200
    assert client.get("/api/reading").get_json()["comic_history"] == []


def test_cancel_running_download_removes_partial_and_history(tmp_path, monkeypatch):
    def slow_download(url, outdir, *, kind, height, abr, on_progress, cookies=None, cancel=None):
        partial = outdir / "partial.mp4"
        partial.write_bytes(b"partial")
        for _ in range(200):
            if cancel and cancel():
                raise JobCancelled()
            time.sleep(0.01)
        return partial

    monkeypatch.setattr(dl, "download_media", slow_download)
    client = make_app(tmp_path).test_client()
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "video", "title": "Clip"})
    assert r.status_code == 202
    job_id = r.get_json()["id"]
    end = time.time() + 3
    while time.time() < end:
        if client.get(f"/api/jobs/{job_id}").get_json()["status"] == "running":
            break
        time.sleep(0.02)
    r = post(client, f"/api/jobs/{job_id}/cancel", {})
    assert r.status_code == 202
    job = wait_job(client, job_id)
    assert job["status"] == "cancelled" and job["message"] == "Dibatalkan"
    assert job["files"] == []
    assert client.get("/api/history").get_json()["history"] == []
    outdir = tmp_path / "out"
    assert not (outdir / "partial.mp4").exists()
    assert not list(outdir.glob(".scrapix-job-*"))


def test_cancel_queued_job_is_skipped(tmp_path, monkeypatch):
    import threading

    started = []
    lock = threading.Lock()
    release = threading.Event()

    def fake(url, outdir, *, kind, height, abr, on_progress, cookies=None, cancel=None):
        if "hold" in url:
            with lock:
                started.append(url)
            release.wait(4)
            if cancel and cancel():
                raise JobCancelled()
            path = outdir / ("hold" + url.rsplit("/", 1)[-1] + ".mp4")
            path.write_bytes(b"ok")
            return path
        path = outdir / "queued.mp4"
        path.write_bytes(b"should not run")
        return path

    monkeypatch.setattr(dl, "download_media", fake)
    client = make_app(tmp_path).test_client()
    jobs = []
    for idx in (1, 2):
        r = post(client, "/api/download", {
            "url": f"https://x.test/hold{idx}", "kind": "video", "title": f"Hold {idx}",
        })
        assert r.status_code == 202
        jobs.append(r.get_json()["id"])
    deadline = time.time() + 3
    while time.time() < deadline and len(started) < 2:
        time.sleep(0.02)
    assert len(started) == 2
    r = post(client, "/api/download", {
        "url": "https://x.test/queued", "kind": "video", "title": "Queued",
    })
    queued_id = r.get_json()["id"]
    r = post(client, f"/api/jobs/{queued_id}/cancel", {})
    assert r.status_code == 202 and r.get_json()["status"] == "cancelled"
    release.set()
    for job_id in jobs:
        assert wait_job(client, job_id)["status"] == "done"
    time.sleep(0.1)
    assert client.get(f"/api/jobs/{queued_id}").get_json()["status"] == "cancelled"
    assert not (tmp_path / "out" / "queued.mp4").exists()
    titles = [e["title"] for e in client.get("/api/history").get_json()["history"]]
    assert titles == ["Hold 1", "Hold 2"] or titles == ["Hold 2", "Hold 1"]


def test_cancel_convert_and_anime_jobs(tmp_path, monkeypatch):
    def slow_convert(op_id, files, outdir, cancel=None):
        partial = outdir / "partial.jpg"
        partial.write_bytes(b"partial")
        for _ in range(200):
            if cancel and cancel():
                raise JobCancelled()
            time.sleep(0.01)
        return [partial]

    monkeypatch.setattr(cv, "convert", slow_convert)
    monkeypatch.setattr(
        anime_mod, "resolve_stream",
        lambda show, ep, mode="sub": {"url": "https://cdn.test/m.m3u8", "headers": {}},
    )

    def slow_anime(stream, outdir, title, cancel=None):
        partial = outdir / "partial.mp4"
        partial.write_bytes(b"partial")
        for _ in range(200):
            if cancel and cancel():
                raise JobCancelled()
            time.sleep(0.01)
        return partial

    monkeypatch.setattr(anime_mod, "download_episode", slow_anime)
    client = make_app(tmp_path).test_client()
    png = png_bytes()
    r = client.post(
        "/api/convert",
        data={"op": "image_jpg", "files": (io.BytesIO(png), "a.png")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 202
    convert_id = r.get_json()["id"]
    r = post(client, "/api/anime/download", {
        "show": "s1", "episode": "1", "mode": "sub", "title": "Anime E1",
        "show_title": "Anime",
    })
    assert r.status_code == 202
    anime_id = r.get_json()["id"]
    time.sleep(0.08)
    assert post(client, f"/api/jobs/{convert_id}/cancel", {}).status_code == 202
    assert post(client, f"/api/jobs/{anime_id}/cancel", {}).status_code == 202
    assert wait_job(client, convert_id)["status"] == "cancelled"
    assert wait_job(client, anime_id)["status"] == "cancelled"
    assert client.get("/api/history").get_json()["history"] == []
    out = tmp_path / "out"
    assert not (out / "partial.jpg").exists()
    assert not (out / "partial.mp4").exists()
    assert not list(out.glob(".scrapix-job-*"))


def test_comic_download_job_creates_pdf_and_history(tmp_path, monkeypatch):
    monkeypatch.setattr(comic_shinigami, "chapter_pages", lambda cid: {
        "chapter_id": cid,
        "pages": ["https://cdn.test/p1.png", "https://cdn.test/p2.png"],
        "headers": {"Referer": "https://shinigami.id/"},
    })
    png = png_bytes()

    class FakeResp:
        status_code = 200
        headers = {"Content-Type": "image/png"}

        def iter_content(self, chunk_size=65536):
            yield png

        def close(self):
            pass

    calls = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, headers))
        return FakeResp()

    monkeypatch.setattr(comic_download.requests, "get", fake_get)
    client = make_app(tmp_path).test_client()
    r = post(client, "/api/comic/download", {
        "source": "shinigami", "chapter_id": "ch-1",
        "title": "TBATE - Ch. 1", "thumbnail": "https://cdn.test/cover.jpg",
    })
    assert r.status_code == 202
    job = wait_job(client, r.get_json()["id"], timeout=8)
    assert job["status"] == "done", job
    assert job["files"][0]["name"] == "TBATE - Ch. 1.pdf"
    assert job["files"][0]["mime"] == "application/pdf"
    pdf_resp = client.get(f"/api/jobs/{job['id']}/files/0")
    assert pdf_resp.data.startswith(b"%PDF")
    assert len(calls) == 2
    assert calls[0][0] == "https://cdn.test/p1.png"
    assert calls[0][1]["Referer"] == "https://shinigami.id/"
    hist = client.get("/api/history?scope=comic").get_json()["history"]
    assert len(hist) == 1 and hist[0]["kind"] == "comic"
    assert hist[0]["title"] == "TBATE - Ch. 1"
    assert client.get("/api/history?scope=downloader").get_json()["history"] == []
    assert client.get("/api/history?scope=anime").get_json()["history"] == []


def test_cancel_comic_job_cleans_files(tmp_path, monkeypatch):
    def slow_comic(provider, chapter_id, outdir, filename, cancel=None, on_progress=None):
        partial = outdir / filename
        partial.write_bytes(b"%PDF-partial")
        for _ in range(200):
            if cancel and cancel():
                raise JobCancelled()
            time.sleep(0.01)
        return partial

    monkeypatch.setattr(comic_download, "download_chapter_pdf", slow_comic)
    client = make_app(tmp_path).test_client()
    r = post(client, "/api/comic/download", {
        "source": "shinigami", "chapter_id": "ch1", "title": "Komik - Ch. 1",
    })
    assert r.status_code == 202
    job_id = r.get_json()["id"]
    time.sleep(0.08)
    assert post(client, f"/api/jobs/{job_id}/cancel", {}).status_code == 202
    job = wait_job(client, job_id)
    assert job["status"] == "cancelled" and job["files"] == []
    assert client.get("/api/history?scope=comic").get_json()["history"] == []
    out = tmp_path / "out"
    assert not (out / "Komik - Ch. 1.pdf").exists()
    assert not list(out.glob(".scrapix-job-*"))


def test_storage_summary_scoped_cleanup_and_pdf_clear(tmp_path, monkeypatch):
    def fake_media(url, outdir, *, kind, height, abr, on_progress, cookies=None, cancel=None):
        path = outdir / "clip.mp4"
        path.write_bytes(b"1234567890")
        return path

    def fake_convert(op_id, files, outdir, cancel=None):
        path = outdir / "photo.jpg"
        path.write_bytes(b"12345678901234567890")
        return [path]

    def fake_anime(stream, outdir, title, cancel=None):
        path = outdir / "episode.mp4"
        path.write_bytes(b"123456789012345678901234567890")
        return path

    def fake_comic(provider, chapter_id, outdir, filename, cancel=None, on_progress=None):
        path = outdir / filename
        path.write_bytes(b"%PDF" + b"x" * 26)
        return path

    monkeypatch.setattr(dl, "download_media", fake_media)
    monkeypatch.setattr(cv, "convert", fake_convert)
    monkeypatch.setattr(comic_download, "download_chapter_pdf", fake_comic)
    monkeypatch.setattr(
        anime_mod, "resolve_stream",
        lambda show, ep, mode="sub": {"url": "https://cdn.test/m.m3u8", "headers": {}},
    )
    monkeypatch.setattr(anime_mod, "download_episode", fake_anime)

    client = make_app(tmp_path).test_client()
    out = tmp_path / "out"
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "video", "title": "Downloader"})
    assert wait_job(client, r.get_json()["id"])["status"] == "done"
    r = client.post(
        "/api/convert",
        data={"op": "image_jpg", "files": (io.BytesIO(png_bytes()), "a.png")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert wait_job(client, r.get_json()["id"])["status"] == "done"
    r = post(client, "/api/anime/download", {"show": "s", "episode": "1", "mode": "sub", "title": "Anime E1"})
    assert wait_job(client, r.get_json()["id"])["status"] == "done"
    r = post(client, "/api/comic/download", {"source": "shinigami", "chapter_id": "c1", "title": "Komik Ch1"})
    assert wait_job(client, r.get_json()["id"])["status"] == "done"

    pdf = pdf_bytes()
    r = client.post(
        "/api/pdf/import",
        data={"files": (io.BytesIO(pdf), "Doc.pdf")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200
    client.put("/api/reading/anime", json={"history": [{"key": "s::1", "showId": "s", "episode": "1"}]})
    client.put("/api/reading/comic", json={"history": [{"key": "m::c", "mangaId": "m", "chapterId": "c", "source": "shinigami"}]})
    inbox = tmp_path / "pdf_inbox"
    inbox.mkdir(exist_ok=True)
    (inbox / "leftover.pdf").write_bytes(pdf)

    storage = client.get("/api/storage").get_json()
    assert storage["history"]["downloader"] == {"count": 1, "bytes": 10}
    assert storage["history"]["convert"] == {"count": 1, "bytes": 20}
    assert storage["history"]["anime"] == {"count": 1, "bytes": 30}
    assert storage["history"]["comic"] == {"count": 1, "bytes": 30}
    assert storage["reading"]["anime"] == 1 and storage["reading"]["comic"] == 1
    assert storage["pdf"]["count"] == 1 and storage["pdf"]["bytes"] > 0
    assert storage["pdf"]["inbox_count"] == 1
    assert storage["total_bytes"] > 0

    # Delete only downloader history (keep files).
    r = client.delete(
        "/api/history?scope=downloader",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200 and r.get_json()["removed"] == 1
    assert r.get_json()["deleted_files"] == 0
    assert (out / "clip.mp4").is_file()
    assert client.get("/api/history?scope=downloader").get_json()["history"] == []
    assert len(client.get("/api/history?scope=convert").get_json()["history"]) == 1

    # Delete convert files + history: only its file disappears.
    r = client.delete(
        "/api/history?scope=convert&delete_files=1",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200 and r.get_json()["removed"] == 1
    assert r.get_json()["deleted_files"] == 1 and r.get_json()["freed"] == 20
    assert not (out / "photo.jpg").exists()
    assert (out / "clip.mp4").is_file()
    assert (out / "episode.mp4").is_file()
    assert (out / "Komik Ch1.pdf").is_file()

    # Clear anime history without touching anime files.
    r = client.delete(
        "/api/history?scope=anime",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200 and (out / "episode.mp4").is_file()
    assert client.get("/api/history?scope=anime").get_json()["history"] == []

    # Delete comic files + history.
    r = client.delete(
        "/api/history?scope=comic&delete_files=1",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200 and r.get_json()["removed"] == 1
    assert not (out / "Komik Ch1.pdf").exists()

    # Reading histories clear independently.
    assert client.delete("/api/reading/anime", headers={"Content-Type": "application/json"}).status_code == 200
    state = client.get("/api/reading").get_json()
    assert state["anime_history"] == [] and len(state["comic_history"]) == 1

    # Clearing PDF library removes files and leftover inbox.
    r = client.delete("/api/pdf", headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.get_json()["removed"] == 1
    assert client.get("/api/pdf/list").get_json()["files"] == []
    assert list(inbox.iterdir()) == []

    after = client.get("/api/storage").get_json()
    assert after["history"]["downloader"]["count"] == 0
    assert after["history"]["convert"]["count"] == 0
    assert after["history"]["anime"]["count"] == 0
    assert after["history"]["comic"]["count"] == 0
    assert after["reading"]["anime"] == 0 and after["reading"]["comic"] == 1
    assert after["pdf"]["count"] == 0 and after["pdf"]["inbox_count"] == 0


def test_history_delete_files_is_path_safe(tmp_path):
    outdir = tmp_path / "out"
    outdir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("keep", encoding="utf-8")
    keep = outdir / "keep.txt"
    keep.write_text("keep too", encoding="utf-8")
    history = tmp_path / "history.json"
    history.write_text(json.dumps([
        {
            "id": "bad", "title": "Bad", "kind": "video",
            "files": [{"name": "secret.txt", "size": 4, "mime": "text/plain", "path": "../secret.txt"}],
        },
        {
            "id": "shared1", "title": "One", "kind": "video",
            "files": [{"name": "keep.txt", "size": 8, "mime": "text/plain", "path": "keep.txt"}],
        },
        {
            "id": "shared2", "title": "Two", "kind": "convert",
            "files": [{"name": "keep.txt", "size": 8, "mime": "text/plain", "path": "keep.txt"}],
        },
    ]), encoding="utf-8")
    client = make_app(tmp_path, outdir=outdir).test_client()
    r = client.delete(
        "/api/history?scope=downloader&delete_files=1",
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 200 and r.get_json()["removed"] == 2
    assert r.get_json()["deleted_files"] == 0
    assert secret.is_file() and keep.is_file()
    assert client.get("/api/history?scope=convert").get_json()["history"][0]["id"] == "shared2"


def test_cancel_unknown_job_and_finished_cancel(tmp_path, monkeypatch):
    def fake_media(url, outdir, *, kind, height, abr, on_progress, cookies=None, cancel=None):
        path = outdir / "clip.mp4"
        path.write_bytes(b"ok")
        return path

    monkeypatch.setattr(dl, "download_media", fake_media)
    client = make_app(tmp_path).test_client()
    assert post(client, "/api/jobs/nope/cancel", {}).status_code == 404
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "video"})
    job_id = r.get_json()["id"]
    assert wait_job(client, job_id)["status"] == "done"
    r = post(client, f"/api/jobs/{job_id}/cancel", {})
    assert r.status_code == 202 and r.get_json()["status"] == "done"
    entries = client.get("/api/history").get_json()["history"]
    assert len(entries) == 1 and entries[0]["files"][0]["name"] == "clip.mp4"
