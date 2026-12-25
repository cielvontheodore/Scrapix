import base64
import io
import re
import time

import pytest

from scrapix import downloader as dl
from scrapix.web import create_app


@pytest.fixture
def client(tmp_path):
    return create_app(
        tmp_path,
        allow_any_url=True,
        cookie_store=tmp_path / "store-cookies.txt",
        history_store=tmp_path / "history.json",
    ).test_client()


def _pdf_bytes(text="Hello PDF"):
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, text)
    return bytes(pdf.output())


def post(client, path, body):
    return client.post(path, json=body)


def wait_done(client, job_id, timeout=5):
    end = time.time() + timeout
    while time.time() < end:
        j = client.get(f"/api/jobs/{job_id}").get_json()
        if j["status"] in ("done", "error"):
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def test_pwa_files_served(client):
    assert b"Scrapix" in client.get("/").data
    m = client.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.mimetype == "application/manifest+json"
    sw = client.get("/sw.js")
    assert sw.status_code == 200 and sw.headers["Cache-Control"] == "no-cache"
    assert client.get("/icon-512.png").status_code == 200
    assert client.get("/fonts/inter-latin-var.woff2").status_code == 200
    pdfjs = client.get("/pdfjs/build/pdf.min.mjs")
    assert pdfjs.status_code == 200 and "javascript" in pdfjs.mimetype
    assert client.get("/nope.txt").status_code == 404


def test_pdf_viewer_continuous_gesture_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="pdfPages"' in html
    assert 'id="pdfZoomInfo"' in html
    assert 'id="pdfPageBadge"' in html
    assert "pdf-chrome-hidden" in html
    assert "touchstart" in html
    assert "pdfPageIndexForScroll" in html


def test_anime_v2_markup(client):
    html = client.get("/").get_data(as_text=True)

    public_ids = [
        "view-anime", "animeProviderHint", "animeQuery", "animeSearchBtn",
        "animeDownloadHistoryBtn", "animeWatchHistoryBtn", "animeHome",
        "animeHero", "animeContinueCard", "animeHomeStatus",
        "animeHomeSections", "animeDetailView", "animeDetailHero",
        "animeWatchCard", "animeProgCard", "animeEpCard",
        "animeSubtitlePanel", "animePlayerSettings", "animeSkipSeconds",
        "animeControlsTimeout", "animeSubtitleBtn", "animeSettingsBtn",
        "animeFullscreenBtn", "animeVolumeBtn", "animeVolumeSlider",
        "animeSkipToast", "animePlayBtn", "animeBackBtn",
        "animeForwardBtn", "animeQuality", "animeSubtitle", "animeDownload",
        "animeModeSub", "animeModeDub", "animeVideo", "animePlayer",
        "animeHeroPlay", "animeDetailPlay", "animeEpSearch", "animeEpisodes",
        "animeAllView", "animeAllGrid", "animeAllBack", "animeSearchView",
        "animeResults", "animeBackHome", "animeShowBack",
        "animeSubtitleOverlay", "animeSubtitleClose", "animeSettingsClose",
        "animeFollowRail", "animeFollowBtn", "animeFollowLabel",
    ]
    for element_id in public_ids:
        assert f'id="{element_id}"' in html, element_id

    new_markup = [
        'class="an-topbar"', 'class="an-hero"', "an-rail", 'class="an-grid"',
        'class="an-detail-hero"', 'class="an-ep-panel"',
        'class="an-watch-panel"', "an-side-panel", "an-setting-grid",
        "an-sub-presets", "an-ep-search", "an-poster-fallback",
    ]
    for marker in new_markup:
        assert marker in html, marker

    for marker in (
        "an-follow-btn", "an-follow-check", "an-follow-status",
        "animeFollowCheckBtn", "notifyAnimeUpdate", "__scrapixOpenRoute",
        "consumePendingRoute", "Diikuti", "Cek sekarang",
    ):
        assert marker in html, marker

    # Card rail: fixed title height and non-stretching cards/posters.
    assert "align-items: flex-start" in html
    assert "min-height: 2.64em" in html
    assert "flex: none" in html

    # Detail view order: hero, then watch/player card, then episode card.
    assert (
        html.index('id="animeDetailHero"')
        < html.index('id="animeWatchCard"')
        < html.index('id="animeEpCard"')
    )

    # Player controls: volume, subtitle panel with presets/ranges, settings.
    assert 'data-sub-range="x"' in html
    assert 'data-sub-range="y"' in html
    assert 'data-sub-range="size"' in html
    for preset in ("left", "right", "top", "bottom"):
        assert f'data-sub-preset="{preset}"' in html, preset
    assert 'id="animeVolume"' in html
    assert 'id="animeVolumeSlider"' in html
    assert 'id="animeSkipSeconds"' in html
    assert 'id="animeControlsTimeout"' in html
    assert "an-sub-sliders" in html

    # Old duplicate subtitle settings block and old anime search card are gone.
    assert "animeSubtitleSettings" not in html
    assert 'id="animeSearchCard"' not in html

    # Anime route toggles the body view class.
    assert 'classList.toggle("view-anime"' in html


def test_config_lists_sites(client):
    cfg = client.get("/api/config").get_json()
    assert [s["key"] for s in cfg["sites"]] == [
        "youtube", "instagram", "tiktok", "twitter", "reddit", "facebook", "pinterest",
    ]
    hosts = {s["key"]: s["hosts"] for s in cfg["sites"]}
    assert "youtube.com" in hosts["youtube"] and "youtu.be" in hosts["youtube"]
    assert "x.com" in hosts["twitter"] and "redd.it" in hosts["reddit"]
    assert 320 in cfg["audio_bitrates"]
    assert any(op["id"] == "pdf_to_docx" for op in cfg["convert_ops"])
    assert cfg["anime_provider"].startswith("Miruro")
    assert cfg["comic_provider"] == "Shinigami + KomikIndo + KomikCast"
    assert [c["id"] for c in cfg["comic_sources"]] == ["shinigami", "komikindo", "komikcast"]


def test_probe_ok_and_error(client, monkeypatch):
    monkeypatch.setattr(
        dl, "probe",
        lambda url, cookies=None: dl.MediaInfo(
            "T", "U", 65, [1080, 720], "https://x.test/thumb.jpg"
        ),
    )
    r = post(client, "/api/probe", {"url": "https://x.test/v"})
    data = r.get_json()
    assert r.status_code == 200 and data["heights"] == [1080, 720]
    assert data["thumbnail"] == "https://x.test/thumb.jpg"
    assert data["photo_count"] == 0

    def boom(url, cookies=None):
        raise dl.DownloadFailed("ERROR: nope")

    monkeypatch.setattr(dl, "probe", boom)
    r = post(client, "/api/probe", {"url": "https://x.test/v"})
    assert r.status_code == 422 and r.get_json()["error"] == "nope"


def test_probe_tiktok_photo_fallback(client, monkeypatch):
    def probe_fail(url, cookies=None):
        raise dl.DownloadFailed("ERROR: Unsupported URL")

    monkeypatch.setattr(dl, "probe", probe_fail)
    monkeypatch.setattr(
        dl, "probe_photo",
        lambda url, cookies=None: dl.MediaInfo(
            "Foto lucu", "Uqi", 17, [], "https://x.test/foto.jpg", photo_count=1
        ),
    )
    r = post(client, "/api/probe", {
        "url": "https://www.tiktok.com/@kujounime/photo/123",
    })
    assert r.status_code == 200
    data = r.get_json()
    assert data["photo_count"] == 1 and data["heights"] == []
    assert data["thumbnail"] == "https://x.test/foto.jpg" and data["duration"] == 17


def test_rejects_bad_input(client, tmp_path):
    assert post(client, "/api/probe", {"url": "ftp://x"}).status_code == 400
    assert client.post("/api/probe", data="url=x").status_code == 415
    assert post(client, "/api/download", {"url": "https://x.test", "kind": "zip"}).status_code == 400
    assert post(client, "/api/download", {"url": "https://x.test", "kind": "video", "height": "abc"}).status_code == 400
    strict = create_app(tmp_path).test_client()  # only the 3 supported sites
    assert post(strict, "/api/probe", {"url": "https://example.com/v"}).status_code == 400
    assert post(strict, "/api/probe", {"url": "http://127.0.0.1/x"}).status_code == 400


def test_host_guard(tmp_path):
    app = create_app(tmp_path, allowed_hosts={"localhost:8000"})
    c = app.test_client()
    assert c.get("/", headers={"Host": "evil.test:8000"}).status_code == 403
    assert c.get("/", headers={"Host": "localhost:8000"}).status_code == 200


def test_download_flow(client, tmp_path, monkeypatch):
    def fake(url, outdir, *, kind, height, abr, on_progress, cookies=None):
        on_progress(5, 10)
        f = outdir / "clip.mp4"
        f.write_bytes(b"hello")
        return f

    monkeypatch.setattr(dl, "download_media", fake)
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "video", "height": 720, "abr": 128})
    assert r.status_code == 202
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done" and j["files"] == [
        {"name": "clip.mp4", "size": 5, "mime": "video/mp4"}
    ]
    f = client.get(f"/api/jobs/{j['id']}/files/0")
    assert f.data == b"hello" and "attachment" in f.headers["Content-Disposition"]
    assert client.get(f"/api/jobs/{j['id']}/files/9").status_code == 404
    assert client.get("/api/jobs/unknown").status_code == 404


def test_download_error_is_reported(client, monkeypatch):
    def fail(*a, **k):
        raise dl.DownloadFailed("ERROR: private video")

    monkeypatch.setattr(dl, "download_media", fail)
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "audio"})
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "error" and j["message"] == "private video"


def test_image_job_collects_new_files(client, tmp_path, monkeypatch):
    def fake_images(url, outdir, cookies=None):
        d = outdir / "instagram" / "user"
        d.mkdir(parents=True)
        (d / "a.jpg").write_bytes(b"1")
        (d / "b.jpg").write_bytes(b"22")
        return 0

    monkeypatch.setattr(dl, "download_images", fake_images)
    r = post(client, "/api/download", {"url": "https://x.test/p", "kind": "image"})
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done" and [f["name"] for f in j["files"]] == ["a.jpg", "b.jpg"]


COOKIES_TXT = (
    "# Netscape HTTP Cookie File\n"
    ".instagram.com\tTRUE\t/\tTRUE\t0\tsessionid\tabc\n"
)


def test_upload_and_clear_cookies(client, tmp_path, monkeypatch):
    store = tmp_path / "store-cookies.txt"
    r = post(client, "/api/cookies", {"cookies": COOKIES_TXT})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "cookies": True}
    assert store.read_text(encoding="utf-8") == COOKIES_TXT
    assert store.stat().st_mode & 0o777 == 0o600
    assert client.get("/api/config").get_json()["cookies"] is True

    seen = {}

    def fake_probe(url, cookies=None):
        seen["cookies"] = cookies
        return dl.MediaInfo("T", "U", 1, [])

    monkeypatch.setattr(dl, "probe", fake_probe)
    assert post(client, "/api/probe", {"url": "https://x.test/v"}).status_code == 200
    assert seen["cookies"] == store

    r = client.delete("/api/cookies", headers={"Content-Type": "application/json"})
    assert r.status_code == 200 and r.get_json() == {"ok": True, "cookies": False}
    assert not store.exists()
    assert client.get("/api/config").get_json()["cookies"] is False


def test_download_job_passes_cookies(client, tmp_path, monkeypatch):
    store = tmp_path / "store-cookies.txt"
    post(client, "/api/cookies", {"cookies": COOKIES_TXT})
    seen = {}

    def fake(url, outdir, *, kind, height, abr, on_progress, cookies=None):
        seen["cookies"] = cookies
        return None

    monkeypatch.setattr(dl, "download_media", fake)
    r = post(client, "/api/download", {"url": "https://x.test/v", "kind": "video"})
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done" and seen["cookies"] == store


def test_cookies_validation(client, tmp_path):
    store = tmp_path / "store-cookies.txt"
    assert post(client, "/api/cookies", {"cookies": "bukan cookies"}).status_code == 400
    assert post(client, "/api/cookies", {"cookies": ""}).status_code == 400
    assert post(client, "/api/cookies", {"cookies": "x" * (512 * 1024 + 1)}).status_code == 400
    assert client.post("/api/cookies", data="cookies=x").status_code == 415
    assert client.delete("/api/cookies").status_code == 415
    assert not store.exists()


def test_existing_cookie_store_is_loaded(tmp_path):
    store = tmp_path / "cookies.txt"
    store.write_text(COOKIES_TXT, encoding="utf-8")
    c = create_app(tmp_path, cookie_store=store).test_client()
    assert c.get("/api/config").get_json()["cookies"] is True

    cli = tmp_path / "cli-cookies.txt"
    cli.write_text(COOKIES_TXT, encoding="utf-8")
    c = create_app(tmp_path, cookies=cli, cookie_store=tmp_path / "missing.txt").test_client()
    assert c.get("/api/config").get_json()["cookies"] is True


def test_image_job_without_new_files_is_error(client, monkeypatch):
    monkeypatch.setattr(dl, "download_images", lambda url, outdir, cookies=None: 0)
    r = post(client, "/api/download", {"url": "https://x.test/p", "kind": "image"})
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "error" and "Tidak ada gambar" in j["message"]


def test_history_records_serves_persists_and_clears(tmp_path, monkeypatch):
    outdir = tmp_path / "out"
    history_store = tmp_path / "history.json"

    def fake(url, outdir, *, kind, height, abr, on_progress, cookies=None):
        outdir.mkdir(parents=True, exist_ok=True)
        f = outdir / "clip.mp4"
        f.write_bytes(b"hello")
        return f

    monkeypatch.setattr(dl, "download_media", fake)
    app = create_app(
        outdir,
        allow_any_url=True,
        cookie_store=tmp_path / "cookies.txt",
        history_store=history_store,
    )
    client = app.test_client()
    r = post(client, "/api/download", {
        "url": "https://www.youtube.com/watch?v=abc",
        "kind": "video", "height": 720, "abr": 128, "title": "Test Clip",
        "thumbnail": "https://x.test/thumb.jpg",
    })
    assert r.status_code == 202
    wait_done(client, r.get_json()["id"])

    entries = client.get("/api/history").get_json()["history"]
    assert len(entries) == 1
    entry = entries[0]
    assert entry["title"] == "Test Clip"
    assert entry["site"] == "youtube" and entry["site_label"] == "YouTube"
    assert entry["kind"] == "video" and entry["height"] == 720 and entry["abr"] == 128
    assert entry["thumbnail"] == "https://x.test/thumb.jpg"
    assert entry["files"] == [{"name": "clip.mp4", "size": 5, "mime": "video/mp4"}]
    assert client.get("/api/history?scope=downloader").get_json()["history"][0]["id"] == entry["id"]
    assert client.get("/api/history?scope=anime").get_json()["history"] == []
    assert client.get("/api/history?scope=convert").get_json()["history"] == []
    assert history_store.stat().st_mode & 0o777 == 0o600

    f = client.get(f"/api/history/{entry['id']}/files/0")
    assert f.data == b"hello" and "attachment" in f.headers["Content-Disposition"]
    inline = client.get(f"/api/history/{entry['id']}/files/0?inline=1")
    assert inline.data == b"hello" and "attachment" not in inline.headers.get(
        "Content-Disposition", ""
    )
    assert client.get(f"/api/history/{entry['id']}/files/9").status_code == 404

    # Survives an app restart.
    restarted = create_app(
        outdir,
        allow_any_url=True,
        cookie_store=tmp_path / "cookies.txt",
        history_store=history_store,
    ).test_client()
    assert len(restarted.get("/api/history").get_json()["history"]) == 1

    r = restarted.delete(
        f"/api/history/{entry['id']}", headers={"Content-Type": "application/json"}
    )
    assert r.status_code == 200 and restarted.get("/api/history").get_json()["history"] == []


def test_slideshow_job_records_history(client, monkeypatch):
    def fake_slideshow(url, outdir, cookies=None):
        f = outdir / "slideshow.mp4"
        f.write_bytes(b"mp4")
        return f

    monkeypatch.setattr(dl, "download_slideshow", fake_slideshow)
    r = post(client, "/api/download", {
        "url": "https://www.tiktok.com/@kujounime/photo/123",
        "kind": "slideshow",
        "title": "Foto lucu",
        "thumbnail": "https://x.test/foto.jpg",
    })
    assert r.status_code == 202
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done" and j["files"] == [
        {"name": "slideshow.mp4", "size": 3, "mime": "video/mp4"}
    ]
    entries = client.get("/api/history").get_json()["history"]
    assert entries[0]["kind"] == "slideshow"
    assert entries[0]["title"] == "Foto lucu"
    assert entries[0]["thumbnail"] == "https://x.test/foto.jpg"


def test_convert_upload_and_validation(client, monkeypatch):
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 200, 100)).save(buf, format="PNG")
    png = buf.getvalue()

    # Missing custom header / non-multipart rejected.
    r = client.post("/api/convert", data={
        "op": "image_jpg",
        "files": (io.BytesIO(png), "a.png"),
    }, content_type="multipart/form-data")
    assert r.status_code == 415

    r = client.post("/api/convert", data={
        "op": "image_jpg",
        "files": (io.BytesIO(png), "a.png"),
    }, headers={"X-Scrapix-Request": "1"}, content_type="multipart/form-data")
    assert r.status_code == 202
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done"
    assert j["files"][0]["name"].endswith(".jpg")
    assert j["files"][0]["mime"] == "image/jpeg"
    f = client.get(f"/api/jobs/{j['id']}/files/0")
    assert f.data[:2] == b"\xff\xd8"
    hist = client.get("/api/history").get_json()["history"]
    assert hist[0]["kind"] == "convert" and hist[0]["site_label"] == "Konverter"
    assert [e["id"] for e in client.get("/api/history?scope=convert").get_json()["history"]] == [hist[0]["id"]]
    assert client.get("/api/history?scope=downloader").get_json()["history"] == []

    # Wrong extension for the chosen op.
    r = client.post("/api/convert", data={
        "op": "image_jpg",
        "files": (io.BytesIO(b"hello"), "a.txt"),
    }, headers={"X-Scrapix-Request": "1"}, content_type="multipart/form-data")
    assert r.status_code == 400

    # Unknown operation.
    r = client.post("/api/convert", data={
        "op": "nope",
        "files": (io.BytesIO(png), "a.png"),
    }, headers={"X-Scrapix-Request": "1"}, content_type="multipart/form-data")
    assert r.status_code == 400


def test_comic_endpoints_cache_and_image_proxy(client, monkeypatch):
    from scrapix import comic_shinigami as sg
    from scrapix import web as web_mod
    from scrapix.comic_base import ComicError

    calls = []

    def fake_home():
        calls.append(1)
        if len(calls) == 1:
            return {
                "provider": "Shinigami",
                "spotlight": [{
                    "id": "m1", "title": "Solo",
                    "cover": "https://cdn.shinigami.gg/cover.jpg",
                    "cover_small": "https://cdn.shinigami.gg/cover_small.jpg",
                }],
                "sections": [{"id": "trending", "title": "Lagi Ramai", "items": []}],
            }
        raise ComicError("down")

    monkeypatch.setattr(sg, "home", fake_home)
    r = client.get("/api/comic/home")
    assert r.status_code == 200 and r.get_json()["stale"] is False
    cover_url = r.get_json()["spotlight"][0]["cover"]
    assert cover_url.startswith("/api/comic/image/")
    assert r.get_json()["spotlight"][0]["cover_small"].startswith("/api/comic/image/")
    assert client.get("/api/comic/home").status_code == 200 and len(calls) == 1
    r = client.get("/api/comic/home?refresh=1")
    assert r.get_json()["stale"] is True and len(calls) == 2
    assert r.get_json()["spotlight"][0]["cover"].startswith("/api/comic/image/")

    monkeypatch.setattr(
        sg, "search",
        lambda q, kind="": [{
            "id": "m1", "title": "Solo", "kind": kind or "manga",
            "cover": "https://cdn.shinigami.gg/cover.jpg",
        }],
    )
    sr = client.get("/api/comic/search?q=solo&kind=manhwa").get_json()["results"][0]
    assert sr["kind"] == "manhwa" and sr["cover"].startswith("/api/comic/image/")
    assert client.get("/api/comic/search?kind=bad").status_code == 400
    monkeypatch.setattr(
        sg, "detail",
        lambda mid: {
            "id": mid, "title": "Solo",
            "cover": "https://cdn.shinigami.gg/cover.jpg",
        },
    )
    dr = client.get("/api/comic/detail/m1").get_json()["comic"]
    assert dr["cover"].startswith("/api/comic/image/")

    monkeypatch.setattr(sg, "chapters", lambda mid, lang="": {
        "manga_id": mid, "language": "id", "requested_language": "id",
        "languages": ["id"], "chapters": [{"id": "c1", "chapter": "1"}],
    })
    assert client.get("/api/comic/chapters/m1?lang=id").get_json()["chapters"][0]["id"] == "c1"

    monkeypatch.setattr(
        sg, "chapter_pages",
        lambda cid: {
            "chapter_id": cid,
            "pages": ["https://cdn.shinigami.gg/chapter/p1.jpg"],
            "headers": {"Referer": "https://shinigami.id/"},
        },
    )
    r = client.get("/api/comic/chapter/c1")
    assert r.status_code == 200
    page_url = r.get_json()["pages"][0]["url"]
    assert page_url.startswith("/api/comic/image/")

    class FakeImage:
        status_code = 200
        headers = {"Content-Type": "image/jpeg", "Content-Length": "5"}

        def iter_content(self, chunk_size=65536):
            yield b"jpeg!"

        def close(self):
            pass

    image_calls = []

    def fake_get(url, headers=None, **kwargs):
        image_calls.append((url, headers))
        return FakeImage()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    img = client.get(page_url)
    assert img.status_code == 200 and img.data == b"jpeg!"
    assert img.mimetype == "image/jpeg"
    assert image_calls[0][1]["Referer"] == "https://shinigami.id/"
    cover_img = client.get(cover_url)
    assert cover_img.status_code == 200 and cover_img.data == b"jpeg!"
    assert image_calls[-1][0] == "https://cdn.shinigami.gg/cover.jpg"
    assert image_calls[-1][1]["Referer"] == "https://shinigami.id/"
    assert client.get("/api/comic/image/unknown").status_code == 404

def test_anime_home_endpoint_caches_and_falls_back_to_stale(client, monkeypatch):
    from scrapix import anime as anime_mod

    calls = []

    def fake_home():
        calls.append(1)
        if len(calls) == 1:
            return {
                "provider": "Miruro test",
                "spotlight": [{"id": "a", "title": "A"}],
                "sections": [{"id": "trending", "title": "Lagi Ramai", "items": []}],
            }
        raise anime_mod.AnimeError("provider down")

    monkeypatch.setattr(anime_mod, "home", fake_home)
    r = client.get("/api/anime/home")
    assert r.status_code == 200
    data = r.get_json()
    assert data["stale"] is False and data["sections"][0]["id"] == "trending"
    assert client.get("/api/anime/home").status_code == 200
    assert len(calls) == 1
    r = client.get("/api/anime/home?refresh=1")
    assert r.status_code == 200
    assert r.get_json()["stale"] is True
    assert len(calls) == 2


def test_comic_multi_source_shinigami_proxy(client, monkeypatch):
    from scrapix.comic_base import ComicError
    from scrapix import comic_shinigami
    from scrapix import web as web_mod

    item = {
        "id": "caf1c938-7512-4850-9b60-9c15f9dca173",
        "title": "The Beginning After The End",
        "cover": "https://cdn.shinigami.gg/assets/cover/test.jpg",
        "cover_small": "https://cdn.shinigami.gg/assets/cover/test.jpg",
        "languages": ["id"],
    }
    monkeypatch.setattr(comic_shinigami, "search", lambda q, kind="": [item])
    monkeypatch.setattr(comic_shinigami, "home", lambda: {
        "provider": "Shinigami", "spotlight": [item],
        "sections": [{"id": "trending", "title": "Lagi Ramai", "items": [item]}],
    })
    monkeypatch.setattr(comic_shinigami, "detail", lambda mid: item)
    monkeypatch.setattr(comic_shinigami, "chapters", lambda mid, lang="": {
        "manga_id": mid, "language": "id", "requested_language": lang or "id",
        "languages": ["id"], "chapters": [
            {"id": "ch-1", "chapter": "1", "title": "", "volume": "", "language": "id",
             "pages": 0, "published_at": "2025-01-01", "external": False, "group": ""},
        ],
    })
    monkeypatch.setattr(comic_shinigami, "chapter_pages", lambda cid: {
        "chapter_id": cid,
        "pages": ["https://cdn.shinigami.gg/chapter/page1.jpg"],
        "headers": dict(comic_shinigami.IMAGE_HEADERS),
    })

    home = client.get("/api/comic/home?source=shinigami").get_json()
    assert home["provider"] == "Shinigami"
    assert home["spotlight"][0]["cover"].startswith("/api/comic/image/")
    found = client.get("/api/comic/search?q=tbate&source=shinigami").get_json()["results"][0]
    assert found["title"] == "The Beginning After The End"
    chapters = client.get("/api/comic/chapters/x?lang=id&source=shinigami").get_json()
    assert chapters["language"] == "id" and chapters["chapters"][0]["id"] == "ch-1"
    page = client.get("/api/comic/chapter/ch-1?source=shinigami").get_json()["pages"][0]["url"]

    class FakeImage:
        status_code = 200
        headers = {"Content-Type": "image/jpeg", "Content-Length": "4"}

        def iter_content(self, chunk_size=65536):
            yield b"img!"

        def close(self):
            pass

    calls = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, headers))
        return FakeImage()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    assert client.get(found["cover"]).data == b"img!"
    assert calls[-1][0] == "https://cdn.shinigami.gg/assets/cover/test.jpg"
    assert calls[-1][1]["Referer"] == "https://shinigami.id/"
    assert client.get(page).data == b"img!"
    assert calls[-1][0] == "https://cdn.shinigami.gg/chapter/page1.jpg"
    assert calls[-1][1]["Origin"] == "https://shinigami.id"

    monkeypatch.setattr(
        comic_shinigami, "chapter_pages",
        lambda cid: (_ for _ in ()).throw(ComicError("Shinigami tidak punya gambar untuk chapter ini.")),
    )
    assert client.get("/api/comic/chapter/ch-1?source=shinigami").status_code == 400


def test_comic_sources_komikindo_komikcast_proxy(client, monkeypatch):
    from scrapix import comic_komikcast as kc
    from scrapix import comic_komikindo as ki
    from scrapix import web as web_mod
    from scrapix.comic_base import ComicError

    ki_item = {
        "id": "solo-leveling", "title": "Solo Leveling",
        "cover": "https://komikindo.sh/wp-content/cover.jpg",
        "cover_small": "https://komikindo.sh/wp-content/cover.jpg",
    }
    kc_item = {
        "id": "magic-emperor", "title": "Magic Emperor",
        "cover": "https://cvr.voratoon.me/cover.webp",
        "cover_small": "https://cvr.voratoon.me/cover.webp",
    }
    monkeypatch.setattr(ki, "search", lambda q, kind="": [ki_item])
    monkeypatch.setattr(ki, "detail", lambda mid: ki_item)
    monkeypatch.setattr(ki, "chapters", lambda mid, lang="": {
        "manga_id": mid, "language": "id", "requested_language": "id",
        "languages": ["id"], "chapters": [{"id": "solo-leveling-chapter-1", "chapter": "1"}],
    })
    monkeypatch.setattr(ki, "chapter_pages", lambda cid: {
        "chapter_id": cid,
        "pages": ["https://bukansiapasiapa.lol/media/p1.jpg"],
        "headers": dict(ki.IMAGE_HEADERS),
    })
    monkeypatch.setattr(kc, "search", lambda q, kind="": [kc_item])
    monkeypatch.setattr(kc, "detail", lambda mid: kc_item)
    monkeypatch.setattr(kc, "chapters", lambda mid, lang="": {
        "manga_id": mid, "language": "id", "requested_language": "id",
        "languages": ["id"], "chapters": [{"id": "magic-emperor::1", "chapter": "1"}],
    })
    monkeypatch.setattr(kc, "chapter_pages", lambda cid: {
        "chapter_id": cid,
        "pages": ["https://cdn.voratoon.com/wp-content/img/p1.jpg"],
        "headers": dict(kc.IMAGE_HEADERS),
    })

    r = client.get("/api/comic/search?q=solo&source=komikindo")
    assert r.status_code == 200
    found = r.get_json()["results"][0]
    assert found["title"] == "Solo Leveling"
    assert found["cover"].startswith("/api/comic/image/")
    detail = client.get("/api/comic/detail/solo-leveling?source=komikindo").get_json()["comic"]
    assert detail["cover"].startswith("/api/comic/image/")
    chapters = client.get("/api/comic/chapters/solo-leveling?source=komikindo").get_json()
    assert chapters["chapters"][0]["id"] == "solo-leveling-chapter-1"
    page = client.get("/api/comic/chapter/solo-leveling-chapter-1?source=komikindo").get_json()["pages"][0]["url"]
    assert page.startswith("/api/comic/image/")

    r = client.get("/api/comic/search?q=magic&source=komikcast")
    assert r.status_code == 200
    kc_found = r.get_json()["results"][0]
    assert kc_found["title"] == "Magic Emperor"
    assert kc_found["cover"].startswith("/api/comic/image/")
    kc_page = client.get("/api/comic/chapter/magic-emperor::1?source=komikcast").get_json()["pages"][0]["url"]
    assert kc_page.startswith("/api/comic/image/")

    assert client.get("/api/comic/search?source=mangadex").status_code == 400
    assert client.get("/api/comic/search?source=comick").status_code == 400

    class FakeImage:
        status_code = 200
        headers = {"Content-Type": "image/jpeg", "Content-Length": "4"}

        def iter_content(self, chunk_size=65536):
            yield b"img!"

        def close(self):
            pass

    calls = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, headers))
        return FakeImage()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    img = client.get(found["cover"])
    assert img.status_code == 200 and img.data == b"img!"
    assert calls[0][0] == "https://komikindo.sh/wp-content/cover.jpg"
    assert calls[0][1]["Referer"] == "https://komikindo.sh/"
    kc_cover = client.get(kc_found["cover"])
    assert kc_cover.status_code == 200 and kc_cover.data == b"img!"
    assert calls[-1][0] == "https://cvr.voratoon.me/cover.webp"
    assert calls[-1][1]["Referer"] == "https://14.voratoon.com/"

    def empty_pages(cid):
        raise ComicError("KomikCast tidak punya gambar untuk chapter ini.")
    monkeypatch.setattr(kc, "chapter_pages", empty_pages)
    r = client.get("/api/comic/chapter/magic-emperor::1?source=komikcast")
    assert r.status_code == 400 and "tidak punya gambar" in r.get_json()["error"]

def test_anime_search_play_proxy_and_download(client, monkeypatch):
    from scrapix import anime as anime_mod
    from scrapix import web as web_mod

    monkeypatch.setattr(
        anime_mod, "search",
        lambda q: [{"id": "abc123", "title": "Naruto", "anilist": 20}],
    )
    monkeypatch.setattr(anime_mod, "episodes", lambda show: ["1", "2"])
    monkeypatch.setattr(
        anime_mod, "resolve_stream",
        lambda show, ep, mode="sub": {
            "url": "https://cdn.test/master.m3u8",
            "headers": {"Origin": "https://cdn.test", "Referer": "https://cdn.test/"},
            "track": "ssub",
            "server": "srv1",
            "subtitles": [{
                "language": "en",
                "label": "English",
                "url": "https://cdn.test/sub.srt",
            }],
        },
    )
    r = client.get("/api/anime/search?q=naruto")
    assert r.status_code == 200 and r.get_json()["results"][0]["id"] == "abc123"
    r = client.get("/api/anime/episodes?show=abc123")
    assert r.get_json()["episodes"] == ["1", "2"]

    r = post(client, "/api/anime/play", {"show": "abc123", "episode": "1", "mode": "sub"})
    assert r.status_code == 200
    play = r.get_json()
    assert play["url"].startswith("/api/anime/hls/")
    assert play["subtitles"][0]["label"] == "English"
    sub_url = play["subtitles"][0]["url"]
    token = play["url"].rsplit("/", 1)[1]

    playlist = (
        "#EXTM3U\n"
        "#EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n"
        "#EXT-X-STREAM-INF:BANDWIDTH=1000\n"
        "seg-1.jpg\n"
    )

    class FakeUpstream:
        status_code = 200
        url = "https://cdn.test/master.m3u8"
        headers = {"Content-Type": "application/vnd.apple.mpegurl"}

        def __init__(self, text=playlist):
            self.text = text

        def close(self):
            pass

    class FakeSubtitle:
        status_code = 200
        headers = {"Content-Type": "application/x-subrip"}
        content = b"1\n00:00:01,000 --> 00:00:02,000\nHalo\n"

        def close(self):
            pass

    calls = []

    def fake_get(url, headers=None, **kwargs):
        calls.append((url, headers))
        if url.endswith(".srt"):
            return FakeSubtitle()
        return FakeUpstream()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    p = client.get(f"/api/anime/hls/{token}")
    assert p.status_code == 200
    body = p.get_data(as_text=True)
    assert body.startswith("#EXTM3U")
    assert "key.bin" not in body and "seg-1.jpg" not in body
    assert body.count("/api/anime/hls/") >= 2
    assert calls[0][1]["Referer"] == "https://cdn.test/"
    assert client.get("/api/anime/hls/unknown").status_code == 404

    sp = client.get(sub_url)
    assert sp.status_code == 200
    assert sp.headers["Content-Type"].startswith("text/vtt")
    assert sp.get_data(as_text=True).startswith("WEBVTT\n\n1\n00:00:01.000 --> 00:00:02.000")
    assert calls[-1][1]["Referer"] == "https://cdn.test/"

    seen_streams = []

    def fake_download(stream, outdir, title):
        seen_streams.append(stream)
        outdir.mkdir(parents=True, exist_ok=True)
        f = outdir / "anime.mp4"
        f.write_bytes(b"mp4")
        return f

    monkeypatch.setattr(anime_mod, "download_episode", fake_download)
    r = post(client, "/api/anime/download", {
        "show": "abc123", "episode": "1", "mode": "sub", "title": "Naruto - E1",
        "show_title": "Naruto", "thumbnail": "https://cdn.test/cover.jpg",
    })
    assert r.status_code == 202
    j = wait_done(client, r.get_json()["id"])
    assert j["status"] == "done" and j["files"][0]["mime"] == "video/mp4"
    # ffmpeg must read from the local HTTP HLS proxy, not remote HTTPS directly.
    assert seen_streams[0]["url"].startswith("http://localhost/api/anime/hls/")
    assert seen_streams[0]["headers"] == {}
    hist = client.get("/api/history").get_json()["history"]
    assert hist[0]["kind"] == "anime" and hist[0]["site_label"] == "Anime"
    assert hist[0]["show_id"] == "abc123" and hist[0]["episode"] == "1"
    assert hist[0]["show_title"] == "Naruto" and hist[0]["thumbnail"] == "https://cdn.test/cover.jpg"
    assert client.get("/api/history?scope=anime").get_json()["history"][0]["id"] == hist[0]["id"]
    assert client.get("/api/history?scope=downloader").get_json()["history"] == []


def test_anime_ass_subtitle_proxy_returns_vtt(client, monkeypatch):
    from scrapix import anime as anime_mod
    from scrapix import web as web_mod

    monkeypatch.setattr(
        anime_mod, "resolve_stream",
        lambda show, ep, mode="sub": {
            "url": "https://cdn.test/master.m3u8",
            "headers": {"Referer": "https://cdn.test/"},
            "track": "ssub",
            "server": "srv1",
            "subtitles": [{
                "language": "en",
                "label": "English",
                "url": "https://cdn.test/sub.ass",
            }],
        },
    )
    play = post(client, "/api/anime/play", {
        "show": "abc123", "episode": "1", "mode": "sub",
    }).get_json()
    assert play["subtitles"][0]["label"] == "English"

    ass = (
        "[Script Info]\nScriptType: v4.00+\n[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        "Dialogue: 0,0:00:14.97,0:00:17.54,Default,,0,0,0,,Hello, world\\Nline two\n"
    ).encode("utf-8")

    class FakeAss:
        status_code = 200
        headers = {"Content-Type": "application/octet-stream"}
        content = ass

        def close(self):
            pass

    headers_seen = []

    def fake_get(url, headers=None, **kwargs):
        headers_seen.append(headers)
        return FakeAss()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    r = client.get(play["subtitles"][0]["url"])
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("text/vtt")
    body = r.get_data(as_text=True)
    assert body.startswith("WEBVTT\n\n")
    assert "00:00:14.970 --> 00:00:17.540\nHello, world\nline two" in body
    assert headers_seen[0]["Referer"] == "https://cdn.test/"


def test_pdf_library_import_list_thumb_and_delete(client):
    pdf = _pdf_bytes("Test PDF")
    r = client.post(
        "/api/pdf/import",
        data={"files": (io.BytesIO(pdf), "Panduan PKL.pdf")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200
    entry = r.get_json()["files"][0]
    assert entry["name"] == "Panduan PKL.pdf"
    assert entry["size"] == len(pdf) and entry["pages"] == 1
    assert entry["has_thumb"] is False
    entry_id = entry["id"]

    listed = client.get("/api/pdf/list").get_json()["files"]
    assert [e["id"] for e in listed] == [entry_id]
    file_resp = client.get(f"/api/pdf/file/{entry_id}")
    assert file_resp.status_code == 200 and file_resp.data == pdf
    assert file_resp.mimetype == "application/pdf"

    jpeg = b"\xff\xd8\xff\xd9"
    thumb_data = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    r = post(client, f"/api/pdf/thumb/{entry_id}", {"data": thumb_data})
    assert r.status_code == 200 and r.get_json()["file"]["has_thumb"] is True
    thumb = client.get(f"/api/pdf/thumb/{entry_id}")
    assert thumb.status_code == 200 and thumb.data == jpeg
    assert thumb.mimetype == "image/jpeg"
    assert client.get("/api/pdf/history").get_json()["files"] == []
    progressed = post(client, f"/api/pdf/{entry_id}/progress", {"page": 1})
    assert progressed.status_code == 200
    saved = progressed.get_json()["file"]
    assert saved["last_viewed_at"] > 0 and saved["last_page"] == 1
    viewed = client.get("/api/pdf/history").get_json()["files"]
    assert viewed[0]["id"] == entry_id and viewed[0]["last_page"] == 1

    bad = client.post(
        "/api/pdf/import",
        data={"files": (io.BytesIO(b"not a pdf"), "bad.pdf")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert bad.status_code == 400
    no_header = client.post(
        "/api/pdf/import",
        data={"files": (io.BytesIO(pdf), "x.pdf")},
        content_type="multipart/form-data",
    )
    assert no_header.status_code == 415

    assert client.delete(f"/api/pdf/{entry_id}", json={}).status_code == 200
    assert client.get("/api/pdf/list").get_json()["files"] == []
    assert client.get(f"/api/pdf/file/{entry_id}").status_code == 404


def test_pdf_library_sync_android_inbox(client, tmp_path):
    inbox = tmp_path / "pdf_inbox"
    inbox.mkdir()
    (inbox / "abc.pdf").write_bytes(_pdf_bytes("From Android"))
    (inbox / "abc.name").write_text("Dari HP.pdf", encoding="utf-8")
    r = post(client, "/api/pdf/sync-inbox", {})
    assert r.status_code == 200
    files = r.get_json()["files"]
    assert len(files) == 1 and files[0]["name"] == "Dari HP.pdf"
    assert files[0]["pages"] == 1
    assert not (inbox / "abc.pdf").exists()
    assert not (inbox / "abc.name").exists()

    (inbox / "bad.pdf").write_bytes(b"bukan pdf")
    r = post(client, "/api/pdf/sync-inbox", {})
    assert r.status_code == 400
    assert "Bukan file PDF" in r.get_json()["error"]
    assert not (inbox / "bad.pdf").exists()


def test_history_file_rejects_path_escape(tmp_path):
    import json

    outdir = tmp_path / "out"
    outdir.mkdir()
    (tmp_path / "secret.txt").write_text("nope", encoding="utf-8")
    history = tmp_path / "history.json"
    history.write_text(json.dumps([{
        "id": "x",
        "title": "x",
        "kind": "image",
        "files": [{"name": "secret.txt", "size": 4, "mime": "text/plain", "path": "../secret.txt"}],
    }]), encoding="utf-8")
    c = create_app(outdir, history_store=history).test_client()
    assert c.get("/api/history/x/files/0").status_code == 404


def test_history_and_cookie_delete_require_json(client):
    assert client.delete("/api/history").status_code == 415
    assert client.delete("/api/history/nope").status_code == 415


def test_pdf_annotations_save_copy_and_overwrite(client):
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(0, 10, "Original")
    pdf.add_page()
    pdf.cell(0, 10, "Second")
    raw = bytes(pdf.output())
    r = client.post(
        "/api/pdf/import",
        data={"files": (io.BytesIO(raw), "Edit Test.pdf")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    entry_id = r.get_json()["files"][0]["id"]
    sidecar = {
        "annotations": {
            "1": [
                {"type": "highlight", "color": "#facc15", "width": 0.04, "points": [[0.1, 0.2], [0.5, 0.3]]},
                {"type": "text", "text": "Catatan", "x": 0.2, "y": 0.7, "size": 0.04, "color": "#111827"},
            ]
        },
        "page_order": [2, 1, 1],
        "page_rotations": {"1": 90},
    }
    r = client.put(f"/api/pdf/{entry_id}/annotations", json={"sidecar": sidecar})
    assert r.status_code == 200 and r.get_json()["has_edits"] is True
    assert r.get_json()["sidecar"]["page_order"] == [2, 1, 1]
    listed = client.get("/api/pdf/list").get_json()["files"]
    assert listed[0]["id"] == entry_id and listed[0]["has_edits"] is True
    got = client.get(f"/api/pdf/{entry_id}/annotations").get_json()
    assert got["sidecar"]["annotations"]["1"][0]["type"] == "highlight"

    r = client.put(f"/api/pdf/{entry_id}/annotations", json={"sidecar": {"page_order": [99]}})
    assert r.status_code == 400

    r = post(client, f"/api/pdf/{entry_id}/save", {"mode": "copy"})
    assert r.status_code == 200
    copy_entry = r.get_json()["file"]
    assert copy_entry["name"] == "Edit Test (edit).pdf"
    assert copy_entry["pages"] == 3 and copy_entry["has_edits"] is False
    copy_data = client.get(f"/api/pdf/file/{copy_entry['id']}").data
    from pypdf import PdfReader

    out = PdfReader(io.BytesIO(copy_data))
    assert len(out.pages) == 3
    assert out.pages[0].rotation == 0 and out.pages[1].rotation == 90 and out.pages[2].rotation == 90
    assert "Catatan" in out.pages[1].extract_text()
    # Original sidecar stays editable after copy.
    assert client.get(f"/api/pdf/{entry_id}/annotations").get_json()["has_edits"] is True

    r = post(client, f"/api/pdf/{entry_id}/save", {"mode": "overwrite"})
    assert r.status_code == 200
    assert r.get_json()["file"]["pages"] == 3
    assert client.get(f"/api/pdf/{entry_id}/annotations").get_json()["has_edits"] is False
    assert client.delete(f"/api/pdf/{entry_id}/annotations", json={}).status_code == 200


def _docx_fixture_bytes():
    import zipfile

    buf = io.BytesIO()
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
        '<w:p><w:r><w:t>Halo DOCX</w:t></w:r></w:p>'
        '<w:p><w:r><w:t>Paragraf kedua</w:t></w:r></w:p>'
        '</w:body></w:document>'
    )
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>',
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>',
        )
        zf.writestr("word/document.xml", document)
    return buf.getvalue()


def test_docx_library_editor_save_and_storage(client):
    docx = _docx_fixture_bytes()
    # Multipart import requires the custom local header.
    r = client.post(
        "/api/docx/import",
        data={"files": (io.BytesIO(docx), "Laporan.docx")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200
    entry = r.get_json()["files"][0]
    assert entry["name"] == "Laporan.docx" and entry["paragraphs"] == 2
    assert client.get("/api/docx/list").get_json()["files"][0]["id"] == entry["id"]
    file_resp = client.get(f"/api/docx/file/{entry['id']}")
    assert file_resp.status_code == 200 and file_resp.data == docx
    assert "wordprocessingml" in file_resp.mimetype

    doc = client.get(f"/api/docx/document/{entry['id']}").get_json()
    blocks = doc["blocks"]
    assert blocks[0]["runs"][0]["text"] == "Halo DOCX"
    blocks[0]["runs"][0]["text"] = "Halo Baru"
    blocks.append({
        "type": "paragraph", "style": "h2", "align": "center", "list": "bullet",
        "runs": [{"text": "Tambahan", "bold": True, "italic": False, "underline": False, "size": 14, "color": "#ef4444"}],
    })
    r = post(client, f"/api/docx/{entry['id']}/save", {"mode": "copy", "blocks": blocks})
    assert r.status_code == 200
    copy_entry = r.get_json()["file"]
    assert copy_entry["name"] == "Laporan (edit).docx"
    copy_doc = client.get(f"/api/docx/document/{copy_entry['id']}").get_json()
    assert copy_doc["blocks"][0]["runs"][0]["text"] == "Halo Baru"
    assert copy_doc["blocks"][-1]["style"] == "h2" and copy_doc["blocks"][-1]["list"] == "bullet"

    # Save copy leaves original untouched; overwrite updates it.
    assert client.get(f"/api/docx/document/{entry['id']}").get_json()["blocks"][0]["runs"][0]["text"] == "Halo DOCX"
    r = post(client, f"/api/docx/{entry['id']}/save", {"mode": "overwrite", "blocks": blocks})
    assert r.status_code == 200
    updated = client.get(f"/api/docx/document/{entry['id']}").get_json()["blocks"]
    assert updated[0]["runs"][0]["text"] == "Halo Baru"
    assert post(client, f"/api/docx/{entry['id']}/save", {"mode": "copy", "blocks": {"bad": True}}).status_code == 400

    storage = client.get("/api/storage").get_json()
    assert storage["docx"]["count"] == 2 and storage["docx"]["bytes"] > 0
    assert client.delete(f"/api/docx/{copy_entry['id']}", json={}).status_code == 200
    assert client.delete("/api/docx", json={}).status_code == 200
    assert client.get("/api/docx/list").get_json()["files"] == []


def test_document_editor_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="docTabDocx"' in html
    assert 'id="pdfNewBtn"' in html
    assert 'id="docxNewBtn"' in html
    assert 'id="docCreateSheet"' in html
    assert 'id="pdfEditBar"' in html
    assert 'id="pdfToolReplace"' in html
    assert 'id="pdfReplaceSheet"' in html
    assert 'id="pdfReplaceFont"' in html
    assert 'id="pdfReplaceStrike"' in html
    assert 'id="pdfPagesPanel"' in html
    assert 'id="docxViewer"' in html
    assert 'id="docxToolbar"' in html
    assert 'id="docxFontFamily"' in html
    assert 'id="docxFontSize"' in html
    assert 'id="docxHighlightBtn"' in html


def test_create_blank_document_endpoints(client):
    from pypdf import PdfReader

    r = post(client, "/api/pdf/new", {"name": "Catatan Baru", "size": "letter", "orientation": "landscape"})
    assert r.status_code == 200
    pdf_entry = r.get_json()["file"]
    assert pdf_entry["name"] == "Catatan Baru.pdf" and pdf_entry["pages"] == 1
    pdf_bytes = client.get(f"/api/pdf/file/{pdf_entry['id']}").data
    page = PdfReader(io.BytesIO(pdf_bytes)).pages[0]
    assert float(page.mediabox.width) > float(page.mediabox.height)
    assert post(client, "/api/pdf/new", {"name": "x", "size": "b5"}).status_code == 400
    assert post(client, "/api/pdf/new", {"name": "x", "orientation": "diagonal"}).status_code == 400

    r = post(client, "/api/docx/new", {"name": "Surat Baru"})
    assert r.status_code == 200
    docx_entry = r.get_json()["file"]
    assert docx_entry["name"] == "Surat Baru.docx" and docx_entry["paragraphs"] == 1
    doc = client.get(f"/api/docx/document/{docx_entry['id']}").get_json()
    assert len(doc["blocks"]) == 1
    assert doc["blocks"][0]["type"] == "paragraph"
    assert doc["blocks"][0]["runs"] == []
    # Created DOCX can be edited and saved as a copy immediately.
    blocks = doc["blocks"]
    blocks[0]["runs"] = [{
        "text": "Halo", "bold": True, "italic": False, "underline": False,
        "strike": False, "font": "Arial", "size": 14, "color": "#dc2626", "highlight": "#fde047",
    }]
    r = post(client, f"/api/docx/{docx_entry['id']}/save", {"mode": "copy", "blocks": blocks})
    assert r.status_code == 200
    copy_doc = client.get(f"/api/docx/document/{r.get_json()['file']['id']}").get_json()["blocks"]
    run = copy_doc[0]["runs"][0]
    assert run["text"] == "Halo" and run["font"] == "Arial" and run["strike"] is False
    assert run["highlight"] == "#fde047" and run["color"] == "#dc2626" and run["bold"] is True

def test_toolkit_files_notes_network_and_music_routes(client):
    # File manager basic operations.
    assert post(client, "/api/files/mkdir", {"path": "", "name": "folder"}).status_code == 200
    r = client.post(
        "/api/files/upload",
        data={"path": "folder", "files": (io.BytesIO(b"hello world"), "a.txt")},
        headers={"X-Scrapix-Request": "1"},
        content_type="multipart/form-data",
    )
    assert r.status_code == 200 and r.get_json()["files"][0]["path"] == "folder/a.txt"
    listed = client.get("/api/files/list?path=folder").get_json()
    assert any(e["name"] == "a.txt" for e in listed["entries"])
    assert client.get("/api/files/text?path=folder/a.txt").get_json()["content"] == "hello world"
    r = post(client, "/api/files/write", {"path": "folder/b.txt", "content": "hello world"})
    assert r.status_code == 200
    assert client.get("/api/files/text?path=folder/b.txt").get_json()["content"] == "hello world"
    r = post(client, "/api/files/rename", {"path": "folder/b.txt", "new_name": "c.txt"})
    assert r.status_code == 200 and r.get_json()["name"] == "c.txt"
    found = client.get("/api/files/search?q=c.txt").get_json()["files"]
    assert len(found) == 1 and found[0]["path"] == "folder/c.txt"
    duplicates = client.get("/api/files/duplicates").get_json()["groups"]
    assert duplicates and len(duplicates[0]["files"]) == 2
    large = client.get("/api/files/large?min_mb=0.000001").get_json()["files"]
    assert large
    r = post(client, "/api/files/compress", {"paths": ["folder/a.txt", "folder/c.txt"], "name": "arsip.zip"})
    assert r.status_code == 200 and r.get_json()["path"].endswith("arsip.zip")
    zip_path = r.get_json()["path"]
    r = post(client, "/api/files/extract", {"path": zip_path})
    assert r.status_code == 200 and len(r.get_json()["files"]) == 2
    assert client.get("/api/files/download?path=folder/a.txt").data == b"hello world"
    assert client.get("/api/files/raw?path=folder/a.txt").status_code == 200
    assert client.get("/api/files/list?path=../").status_code == 400
    assert post(client, "/api/files/delete", {"paths": ["folder"]}).status_code == 200

    # Music library + lyrics.
    post(client, "/api/files/write", {"path": "Music/Artist - Song.mp3", "content": "abc"})
    post(client, "/api/files/write", {"path": "Music/Artist - Song.lrc", "content": "[00:01.00]Halo"})
    tracks = client.get("/api/music/list").get_json()["tracks"]
    assert len(tracks) == 1 and tracks[0]["title"] == "Song" and tracks[0]["has_lyrics"] is True
    assert tracks[0]["has_art"] is False and tracks[0]["album"] == ""
    assert "Halo" in client.get("/api/music/lyrics?path=Music/Artist%20-%20Song.mp3").get_json()["lyrics"]
    assert client.get("/api/music/art?path=Music/Artist%20-%20Song.mp3").status_code == 404
    assert client.get("/api/music/art?path=../bad").status_code == 400

    # Notes + reminders.
    note = post(client, "/api/notes", {"title": "Catatan", "body": "Isi", "tags": ["x"], "checklist": [{"text": "a", "done": False}]})
    assert note.status_code == 200 and note.get_json()["note"]["title"] == "Catatan"
    note_id = note.get_json()["note"]["id"]
    assert len(client.get("/api/notes").get_json()["notes"]) == 1
    rem = post(client, "/api/reminders", {"title": "Ingat", "due_at": 1790000000000, "repeat": "daily"})
    assert rem.status_code == 200 and rem.get_json()["reminder"]["repeat"] == "daily"
    rem_id = rem.get_json()["reminder"]["id"]
    assert len(client.get("/api/reminders").get_json()["reminders"]) == 1
    assert client.delete(f"/api/reminders/{rem_id}", json={}).status_code == 200
    assert client.delete(f"/api/notes/{note_id}", json={}).status_code == 200

    # Utilities/network + backup.
    assert post(client, "/api/tools/hash", {"text": "abc", "algo": "sha256"}).get_json()["hex"] == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    assert post(client, "/api/tools/base64", {"text": "abc", "mode": "encode"}).get_json()["output"] == "YWJj"
    assert post(client, "/api/tools/json", {"text": '{"a":1}', "mode": "format"}).get_json()["valid"] is True
    assert post(client, "/api/tools/wol", {"mac": "AA:BB:CC:DD:EE:FF"}).status_code == 200
    r = post(client, "/api/tools/ping", {"host": "127.0.0.1", "count": 1})
    assert r.status_code == 200 and "reachable" in r.get_json()
    r = post(client, "/api/tools/port", {"host": "127.0.0.1", "port": 1})
    assert r.status_code == 200 and r.get_json()["open"] is False
    backup = post(client, "/api/tools/backup", {})
    assert backup.status_code == 200 and backup.get_json()["size"] > 0

    # Nebeng start/status/stop through API.
    started = post(client, "/api/nebeng/start", {})
    assert started.status_code == 200 and started.get_json()["running"] is True
    assert started.get_json()["pin"].isdigit()
    status = client.get("/api/nebeng/status").get_json()
    assert status["running"] is True
    stopped = post(client, "/api/nebeng/stop", {})
    assert stopped.status_code == 200 and stopped.get_json()["running"] is False

def test_playlist_extra_args_and_job_logs(client, monkeypatch):
    from scrapix import downloader as dl

    monkeypatch.setattr(
        dl, "list_playlist",
        lambda url, cookies=None: [{"url": "https://www.youtube.com/watch?v=a", "title": "A"}],
    )
    r = post(client, "/api/playlist", {"url": "https://www.youtube.com/playlist?list=x"})
    assert r.status_code == 200 and r.get_json()["items"][0]["title"] == "A"

    def fail_playlist(url, cookies=None):
        raise dl.DownloadFailed("playlist gagal")
    monkeypatch.setattr(dl, "list_playlist", fail_playlist)
    assert post(client, "/api/playlist", {"url": "https://www.youtube.com/playlist?list=x"}).status_code == 422

    assert post(client, "/api/download", {
        "url": "https://www.youtube.com/watch?v=abc",
        "kind": "video", "extra_args": "--exec=echo hi",
    }).status_code == 400

    seen = {}

    def fake_media(url, outdir, *, kind, height, abr, on_progress=None, cookies=None, cancel=None, extra_args=None):
        seen["extra_args"] = extra_args
        target = outdir / "batch.mp4"
        target.write_bytes(b"video")
        return target

    monkeypatch.setattr(dl, "download_media", fake_media)
    r = post(client, "/api/download", {
        "url": "https://www.youtube.com/watch?v=abc",
        "kind": "video", "title": "Batch", "extra_args": "--limit-rate 1M --no-part",
    })
    assert r.status_code == 202
    job = wait_done(client, r.get_json()["id"])
    assert job["status"] == "done" and seen["extra_args"] == "--limit-rate 1M --no-part"
    assert any("Mulai video" in line for line in job["logs"])
    assert any("Selesai" in line for line in job["logs"])


def test_toolkit_qr_and_http_test(client):
    r = post(client, "/api/tools/qr", {"text": "https://example.com"})
    assert r.status_code == 200 and r.get_json()["data_url"].startswith("data:image/png;base64,")
    r = post(client, "/api/tools/http", {"url": "http://127.0.0.1:1/", "method": "GET"})
    # Port 1 tidak listening: request gagal -> 400 ToolkitError (bukan crash).
    assert r.status_code in (400, 200)

def test_toolkit_mini_api_and_extra_tools(client):
    r = post(client, "/api/tools/echo?page=1", {"name": "Scrapix"})
    assert r.status_code == 200
    data = r.get_json()
    assert data["method"] == "POST" and data["args"]["page"] == "1"
    assert data["json"]["name"] == "Scrapix"
    r = client.get("/api/tools/echo?x=1")
    assert r.status_code == 200 and r.get_json()["method"] == "GET" and r.get_json()["args"]["x"] == "1"
    r = client.delete("/api/tools/echo", json={})
    assert r.status_code == 200 and r.get_json()["method"] == "DELETE"
    assert post(client, "/api/tools/http", {"url": "https://example.test/", "method": "TRACE"}).status_code == 400
    assert post(client, "/api/tools/dns", {"host": "bad host!"}).status_code == 400
    assert post(client, "/api/tools/tls", {"url": "http://example.com"}).status_code == 400
    r = client.get("/api/tools/backups")
    assert r.status_code == 200 and isinstance(r.get_json()["backups"], list)


def test_downloader_v2_markup_and_categories(client):
    html = client.get("/").get_data(as_text=True)

    # Categorized sidebar groups and labels.
    assert "Ambil Konten" in html
    assert "Media &amp; Dokumen" in html
    assert "Produktivitas" in html
    assert "Sistem &amp; Jaringan" in html
    nav_groups = re.findall(r'class="[^"]*\bnav-group\b[^"]*"', html)
    assert len(nav_groups) >= 4
    for nav in (
        "downloader", "anime", "comic", "convert", "compress", "pdf", "notes",
        "files", "code", "toolkit", "nebeng", "storage", "sites", "cookies",
    ):
        assert f'data-nav="{nav}"' in html

    def tag_for(element_id):
        m = re.search(rf'<[^>]*\bid="{re.escape(element_id)}"[^>]*>', html)
        assert m, f"missing element id={element_id}"
        return m.group(0)

    # Downloader v2 topbar, panes, cards, preview, quality, progress, and batch.
    assert 'id="view-downloader"' in html
    assert re.search(r'class="[^"]*\bdl-topbar\b[^"]*"', html)
    assert 'data-dl-tab="single"' in tag_for("dlTabSingle")
    assert 'data-dl-tab="batch"' in tag_for("dlTabBatch")
    assert "dl-history-btn" in tag_for("historyDownloaderBtn")
    assert 'id="dlSinglePane"' in html and 'id="dlBatchPane"' in html
    assert re.search(r'<[^>]*\bid="dlBatchPane"[^>]*\bhidden\b', html)

    for element_id in (
        "linkCard", "url", "pasteLink", "copyLink", "check", "preview",
        "previewMedia", "previewThumb", "previewTitle", "previewMeta",
        "previewHint", "previewSite", "previewReadyPill",
        "kindCard", "siteBadge", "kinds",
        "qualCard", "qualHint", "heightWrap", "height", "abr", "abrLabel",
        "ytdlpExtraArgs", "go",
        "progCard", "progText", "bar", "progCancel", "downloadLogBox",
        "downloadLog", "copyDownloadLog", "files",
        "batchCard", "batchUrls", "batchKind", "batchPlaylistBtn",
        "batchStartBtn", "batchStatus", "batchList",
    ):
        assert f'id="{element_id}"' in html, f"missing id={element_id}"

    for card_id in ("linkCard", "kindCard", "qualCard", "progCard", "batchCard"):
        assert "dl-panel" in tag_for(card_id), f"{card_id} missing dl-panel class"
    assert "dl-preview" in tag_for("preview")
    assert "dl-kind-list" in tag_for("kinds")
    for hidden_id in ("preview", "kindCard", "qualCard", "progCard", "dlBatchPane"):
        assert re.search(rf'<[^>]*\bid="{hidden_id}"[^>]*\bhidden\b', html), (
            f"{hidden_id} should be hidden initially"
        )

    # Mobile burger menu hooks.
    for element_id in ("menuBtn", "sidebar", "backdrop", "menuClose"):
        assert f'id="{element_id}"' in html


def test_converter_v2_markup(client):
    html = client.get("/").get_data(as_text=True)

    assert 'id="view-convert"' in html

    def tag_for(element_id):
        m = re.search(rf'<[^>]*\bid="{re.escape(element_id)}"[^>]*>', html)
        assert m, f"missing element id={element_id}"
        return m.group(0)

    for element_id in (
        "historyConvertBtn", "cvDropzone", "convertFile", "convertPick",
        "cvDzSelected", "cvDzEmpty", "cvFileExt", "convertSummary", "cvFileMeta",
        "convertOpts", "cvOptsEmpty", "cvOptsForm", "cvOptSub", "cvDetectPill",
        "convertOpGrid", "convertOp", "cvConvertNoteBox", "convertNote",
        "convertGo", "cvConvertLabel", "convertProgCard", "cvResultTitle",
        "cvStatusChip", "convertBar", "convertProgCancel", "convertFiles",
    ):
        assert f'id="{element_id}"' in html, f"missing id={element_id}"

    assert "cv-history-btn" in tag_for("historyConvertBtn")
    assert re.search(r'class="[^"]*\bcv-panel\b[^"]*"', html)
    assert re.search(r'class="[^"]*\bcv-wb-head\b[^"]*"', html)
    assert re.search(r'class="[^"]*\bcv-wb-body\b[^"]*"', html)
    assert "cv-dz" in tag_for("cvDropzone")
    assert "cv-format-grid" in tag_for("convertOpGrid")
    assert "cv-result-panel" in tag_for("convertProgCard")
    assert re.search(r'class="[^"]*\bcv-ops-panel\b[^"]*"', html)

    for text in (
        "Operasi yang didukung",
        "Mau jadi apa?",
        "Gambar",
        "Audio &amp; Video",
    ):
        assert text in html, f"missing text={text!r}"

    for hidden_id in ("convertProgCard", "cvOptsForm", "cvDzSelected"):
        assert re.search(r'\bhidden\b', tag_for(hidden_id)), (
            f"{hidden_id} should have hidden attribute"
        )
    assert not re.search(r'\bhidden\b', tag_for("cvOptsEmpty")), (
        "cvOptsEmpty should not have hidden attribute"
    )


def test_files_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-nav="files"' in html and 'href="#/files"' in html
    assert 'id="view-files"' in html
    assert 'id="fxRows"' in html and 'id="fxUploadInput"' in html
    assert 'id="fxPermGate"' in html and 'id="fxSheet"' in html
    assert 'data-toolkit-tab="files"' not in html
    assert 'id="toolkit-files"' not in html
    assert 'data-toolkit-tab="media"' not in html
    assert 'id="toolkit-media"' not in html
    assert 'data-toolkit-tab="notes"' not in html
    assert 'id="toolkit-notes"' not in html
    assert 'data-toolkit-tab="network"' not in html
    assert 'data-toolkit-tab="code"' not in html
    assert 'id="toolkit-code"' not in html
    assert 'id="tkSearch"' in html and 'id="tkTabs"' in html
    assert 'id="tkToolList"' in html and 'id="tkWorkbench"' in html
    assert "sticker_static" not in html and "Stiker WA" not in html
    assert "/api/fm/list" in html and "/api/fm/upload" in html
    assert "/api/fm/counts" in html and "/api/fm/thumb" in html
    assert "/api/fm/hash" in html and "/api/fm/locate" in html and "/api/fm/disk" in html
    assert 'id="fxLoadingBar"' in html and 'id="fx-fldr-base"' in html
    assert "fxEnterView" in html and "fxSuspendView" in html
    assert "__scrapixHandleBack" in html and "fxGoBackFolder" in html
    assert "canStartMenuSwipe" in html and "hasHorizontalScrollAncestor" in html


def test_notes_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-nav="notes"' in html and 'href="#/notes"' in html
    assert 'id="view-notes"' in html and 'id="ntShell"' in html
    assert 'id="ntFolders"' in html and 'id="ntNoteList"' in html
    assert 'id="ntTitle"' in html and 'id="ntBody"' in html
    assert 'id="ntChecklist"' in html and 'id="ntAddCheckBtn"' in html
    assert 'id="ntReminderWrap"' in html and 'id="ntReminderOverlay"' in html
    assert 'id="ntReminderDate"' in html and 'id="ntReminderTime"' in html
    assert 'data-nt-folder="all"' in html and 'data-nt-folder="reminders"' in html
    assert 'id="toolkit-notes"' not in html and 'data-toolkit-tab="notes"' not in html
    assert "notesEnterView" in html and "notesSuspendView" in html
    assert "note_id" in html and "reminderCheckDue" in html


def test_compress_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-nav="compress"' in html and 'href="#/compress"' in html
    assert 'id="view-compress"' in html
    assert 'id="cmpToolsFeatured"' in html and 'id="cmpToolsMedia"' in html
    assert 'id="cmpDropzone"' in html and 'id="cmpRunBtn"' in html
    assert 'id="cmpResultCard"' in html and 'id="cmpResultFiles"' in html
    assert 'id="cmpFileInput"' in html
    for tool in ("image_compress", "video_compress", "pdf_compress", "trim_media", "extract_audio", "video_gif", "strip_metadata"):
        assert f'data-cmp-tool="{tool}"' in html
    assert "sticker_static" not in html and "sticker_animated" not in html
    assert "Stiker" not in html
    assert "compressEnterView" in html and "compressBindEvents" in html
    assert 'data-toolkit-tab="media"' not in html and 'id="toolkit-media"' not in html


def test_code_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-nav="code"' in html and 'href="#/code"' in html
    assert 'id="view-code"' in html and 'id="codeShell"' in html
    assert 'id="codeExplorer"' in html and 'id="codeTree"' in html
    assert 'id="codeRootSelect"' in html and 'id="codeEditor"' in html
    assert 'id="codeTabScroll"' in html and 'id="codeSaveBtn"' in html
    assert 'id="codeSearchBar"' in html and 'id="codeFindInput"' in html
    assert 'id="codeTermuxBtn"' in html and 'id="codeTermuxOverlay"' in html
    assert 'id="codePreviewOverlay"' in html and 'id="codeQuickOverlay"' in html
    assert "/vendor/codemirror/codemirror.min.js" in html
    assert "/vendor/codemirror/mode/python/python.min.js" in html
    assert "/vendor/codemirror/addon/searchcursor.min.js" in html
    assert "/api/fm/text" in html
    assert "codeEnterView" in html and "codeSuspendView" in html
    assert 'id="toolkit-code"' not in html and 'id="codeArea"' not in html
    assert "tkHttpTemplate" in html and "tkHashTemplate" in html and "Mini API Client" in html
    assert "/api/tools/echo" in html and "/api/tools/backups" in html
    assert "codeRunInTermux" in html and "termuxRunCommand" in html
    assert "termuxPermissionGranted" in html and "termuxRequestPermission" in html
    assert "termuxLastError" in html and "__scrapixTermuxPermission" in html
    assert "Hentikan paksa" in html and "RUN_COMMAND" in html
    assert "__scrapix_sc=$?" in html and "[Scrapix] selesai (kode %s)" in html


def test_nebeng_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'data-nav="nebeng"' in html
    assert 'href="#/nebeng"' in html
    assert 'id="view-nebeng"' in html
    assert 'id="nebengOffState"' in html and 'id="nebengActiveState"' in html
    assert 'id="nebengStartBtn"' in html and 'id="nebengStopBtn"' in html
    assert 'id="nebengQr"' in html and 'id="nebengMembersList"' in html
    assert 'id="nebengShareBtn"' in html and 'id="nebengOpenBtn"' in html
    assert 'data-toolkit-tab="share"' not in html
    assert 'id="toolkit-share"' not in html
    assert 'data-toolkit-tab="files"' not in html
    assert 'data-toolkit-tab="media"' not in html
    assert 'data-toolkit-tab="notes"' not in html
    assert 'data-toolkit-tab="code"' not in html
    assert 'nebengEnterView' in html and 'nebengSuspendView' in html


def test_music_section_markup(client):
    html = client.get("/").get_data(as_text=True)
    assert 'id="view-music"' in html
    assert 'data-nav="music"' in html
    assert 'data-toolkit-tab="music"' not in html
    assert 'id="musicDlInput"' in html
    assert 'id="musicLibraryView"' in html
    assert 'id="musicMini"' in html
    assert 'id="musicNowSheet"' in html
    assert 'id="musicPlaylistSheet"' in html
    assert 'id="musicCover"' in html
    assert 'id="musicPlayAllBtn"' in html
    assert "musicPlayQueue" in html
    music_view = html[html.index('id="view-music"'):html.index('id="view-toolkit"')]
    for emoji in ("▶", "⏸", "★", "☆", "♪", "🎵", "🎶", "🔀", "🔁", "❤️", "📁"):
        assert emoji not in music_view
    assert "/api/music/search" in html and "/api/music/playlists" in html


def test_music_store_api_favorites_and_playlists(client):
    assert client.get("/api/music/favorites").get_json()["favorites"] == []
    r = post(client, "/api/music/favorites", {"favorites": ["Music/A.mp3", "Music/A.mp3", "Music/B.mp3"]})
    assert r.status_code == 200
    assert r.get_json()["favorites"] == ["Music/A.mp3", "Music/B.mp3"]
    lib = client.get("/api/music/list").get_json()
    assert lib["favorites"] == ["Music/A.mp3", "Music/B.mp3"]

    r = post(client, "/api/music/playlists", {"name": "Chill", "description": "Santai", "tracks": ["Music/A.mp3"]})
    assert r.status_code == 200
    playlist = r.get_json()["playlist"]
    assert playlist["name"] == "Chill" and playlist["tracks"] == ["Music/A.mp3"]
    playlist_id = playlist["id"]

    r = post(client, "/api/music/playlists", {"id": playlist_id, "name": "Chill Malam", "tracks": ["Music/A.mp3", "Music/B.mp3"]})
    updated = r.get_json()["playlist"]
    assert updated["id"] == playlist_id and updated["name"] == "Chill Malam"
    assert updated["tracks"] == ["Music/A.mp3", "Music/B.mp3"]
    assert updated["created_at"] == playlist["created_at"]
    assert len(client.get("/api/music/playlists").get_json()["playlists"]) == 1

    assert client.delete(f"/api/music/playlists/{playlist_id}", json={}).status_code == 200
    assert client.delete(f"/api/music/playlists/{playlist_id}", json={}).status_code == 404
    assert post(client, "/api/music/playlists", {"name": "x" * 121}).status_code == 400


def test_music_search_and_download_api(client, monkeypatch):
    calls = {}

    def fake_search(query, limit=12):
        calls["search"] = (query, limit)
        return [{"url": "https://www.youtube.com/watch?v=abc12345678", "title": "Lagu",
                 "uploader": "Artis", "duration": 200, "thumbnail": "https://i.ytimg.com/x.jpg"}]

    monkeypatch.setattr(dl, "search_music", fake_search)
    r = post(client, "/api/music/search", {"query": "lagu", "limit": 20})
    assert r.status_code == 200 and r.get_json()["results"][0]["title"] == "Lagu"
    assert calls["search"] == ("lagu", 20)
    assert post(client, "/api/music/search", {"query": "  "}).status_code == 400

    def fake_download(url, stage, **kwargs):
        calls["download"] = (url, stage, kwargs)
        (stage / "Lagu.mp3").write_bytes(b"mp3")

    monkeypatch.setattr(dl, "download_media", fake_download)
    assert post(client, "/api/music/download", {"url": "https://example.com/v"}).status_code == 400
    assert post(client, "/api/music/download", {"url": "ftp://youtube.com/v"}).status_code == 400
    r = post(client, "/api/music/download", {
        "url": "https://youtube.com/watch?v=abc12345678", "abr": 192,
        "title": "Lagu", "thumbnail": "https://i.ytimg.com/x.jpg",
    })
    assert r.status_code == 202
    job = wait_done(client, r.get_json()["id"])
    assert job["status"] == "done"
    download = calls["download"]
    assert download[0].endswith("abc12345678") and download[2]["kind"] == "audio" and download[2]["abr"] == 192
    lib = client.get("/api/music/list").get_json()
    assert lib["tracks"][0]["path"] == "Music/Lagu.mp3"


def test_update_check_route(client, monkeypatch):
    import scrapix.web as web_mod

    release_commit = "a" * 40
    old_commit = "b" * 40
    calls = []

    class FakeResp:
        status_code = 200

        def json(self):
            return {
                "body": f"APK debug arm64 otomatis dari commit {release_commit}.",
                "html_url": "https://github.com/cielvontheodore/Scrapix/releases/tag/android-latest",
                "published_at": "2026-12-24T08:00:00Z",
                "assets": [
                    {
                        "name": "Scrapix-android.apk",
                        "browser_download_url": "https://example.test/Scrapix-android.apk",
                        "size": 42000000,
                        "updated_at": "2026-12-24T08:01:00Z",
                        "digest": "sha256:" + "c" * 64,
                    }
                ],
            }

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, headers, timeout))
        return FakeResp()

    monkeypatch.setattr(web_mod.requests, "get", fake_get)
    monkeypatch.setenv("SCRAPIX_BUILD_COMMIT", old_commit)
    r = client.get("/api/update/check")
    assert r.status_code == 200
    data = r.get_json()
    assert data["latest_commit"] == release_commit
    assert data["current_commit"] == old_commit
    assert data["update_available"] is True
    assert data["download_url"] == "https://example.test/Scrapix-android.apk"
    assert data["size"] == 42000000
    assert data["digest"] == "sha256:" + "c" * 64
    assert data["current_version"] == "0.2.0"
    assert len(calls) == 1 and calls[0][2] == 8

    # Second call uses the cache and recomputes availability from env.
    monkeypatch.setenv("SCRAPIX_BUILD_COMMIT", release_commit)
    r2 = client.get("/api/update/check")
    data2 = r2.get_json()
    assert data2["update_available"] is False
    assert data2["current_commit"] == release_commit
    assert len(calls) == 1

    # Explicit refresh bypasses the cache.
    r3 = client.get("/api/update/check?refresh=1")
    assert r3.status_code == 200 and len(calls) == 2


def test_update_check_route_errors(client, monkeypatch):
    import requests as req_mod
    import scrapix.web as web_mod

    def fail_get(*args, **kwargs):
        raise req_mod.RequestException("network down")

    monkeypatch.setattr(web_mod.requests, "get", fail_get)
    r = client.get("/api/update/check")
    assert r.status_code == 502
    assert "Gagal cek update" in r.get_json()["error"]

    class BadStatus:
        status_code = 403

    monkeypatch.setattr(web_mod.requests, "get", lambda *a, **k: BadStatus())
    r2 = client.get("/api/update/check")
    assert r2.status_code == 502 and "GitHub API error HTTP 403" in r2.get_json()["error"]


def test_documents_v2_markup(client):
    html = client.get("/").get_data(as_text=True)

    assert 'id="view-pdf"' in html

    old_ids = (
        "docTabPdf",
        "docTabDocx",
        "historyPdfBtn",
        "pdfLibraryCard",
        "pdfFile",
        "pdfNewBtn",
        "pdfPick",
        "pdfSummary",
        "pdfList",
        "docxLibraryCard",
        "docxFile",
        "docxNewBtn",
        "docxPick",
        "docxSummary",
        "docxList",
        "docxViewer",
    )
    for element_id in old_ids:
        assert f'id="{element_id}"' in html

    for cls in (
        "doc-topbar",
        "doc-top-right",
        "doc-view-meta",
        "doc-history-btn",
        "doc-primary-btn",
        "doc-ghost-btn",
        "doc-btn-label",
        "doc-count-pill",
        "doc-grid",
        "doc-tip",
    ):
        assert cls in html
    assert 'id="docPdfTabCount"' in html
    assert 'id="docDocxTabCount"' in html

    for text in ("Tersimpan lokal", "Tips:", "Dokumen PDF", "Dokumen DOCX"):
        assert text in html

    pdf_tag = re.search(r'<[^>]*id="pdfLibraryCard"[^>]*>', html)
    docx_tag = re.search(r'<[^>]*id="docxLibraryCard"[^>]*>', html)
    assert pdf_tag and "doc-panel" in pdf_tag.group(0)
    assert not re.search(r"\bhidden\b", pdf_tag.group(0))
    assert docx_tag and "doc-panel" in docx_tag.group(0)
    assert re.search(r"\bhidden\b", docx_tag.group(0))

    for button_id in ("pdfNewBtn", "pdfPick"):
        match = re.search(
            rf'<button[^>]*id="{button_id}"[^>]*>(.*?)</button>', html, re.S
        )
        assert match and "doc-btn-label" in match.group(1)
