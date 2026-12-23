from scrapix import downloader as dl
from scrapix.downloader import DownloadFailed, _to_media_info, video_format
from scrapix.sites import detect_site

import pytest


def test_detect_site():
    assert detect_site("https://www.youtube.com/watch?v=abc").key == "youtube"
    assert detect_site("https://youtu.be/abc").key == "youtube"
    assert detect_site("https://www.instagram.com/reel/abc/").key == "instagram"
    assert detect_site("https://vm.tiktok.com/abc/").key == "tiktok"
    assert detect_site("https://x.com/user/status/123").key == "twitter"
    assert detect_site("https://www.reddit.com/r/x/comments/abc/").key == "reddit"
    assert detect_site("https://v.redd.it/abc").key == "reddit"
    assert detect_site("https://fb.watch/abc/").key == "facebook"
    assert detect_site("https://pin.it/abc").key == "pinterest"
    assert detect_site("https://example.com/x") is None
    assert detect_site("https://notyoutube.com/x") is None


def test_video_format_with_ffmpeg():
    assert video_format(720, 192, True) == (
        "bv*[height<=720]+ba[abr<=192]/bv*[height<=720]+ba/b[height<=720]/b"
    )


def test_video_format_best_and_no_ffmpeg():
    assert video_format(None, None, True) == "bv*+ba/b"
    assert video_format(1080, None, False) == "b[height<=1080]/b"


def test_media_info_heights():
    info = {
        "title": "t",
        "thumbnail": "https://x.test/thumb.jpg",
        "formats": [
            {"height": 360, "vcodec": "avc1"},
            {"height": 1080, "vcodec": "avc1"},
            {"height": 1080, "vcodec": "vp9"},
            {"height": None, "vcodec": "none"},  # audio only
            {"height": 720, "vcodec": "none"},   # not real video
        ],
    }
    media = _to_media_info(info)
    assert media.heights == [1080, 360]
    assert media.thumbnail == "https://x.test/thumb.jpg"


def test_playlist_rejected():
    with pytest.raises(DownloadFailed):
        _to_media_info({"_type": "playlist", "entries": []})


def test_missing_cookie_file_rejected(tmp_path):
    with pytest.raises(DownloadFailed):
        dl.probe("https://x.test/v", cookies=tmp_path / "nope.txt")


def test_ffmpeg_path_uses_env_override(tmp_path, monkeypatch):
    fake = tmp_path / "libffmpeg.so"
    fake.write_bytes(b"x")
    monkeypatch.setenv("SCRAPIX_FFMPEG", str(fake))
    assert dl.has_ffmpeg() is True
    assert dl.ffmpeg_path() == str(fake)

    monkeypatch.setenv("SCRAPIX_FFMPEG", str(tmp_path / "missing"))
    assert dl.has_ffmpeg() is False


def test_probe_photo_metadata(monkeypatch):
    from gallery_dl import job

    class FakeDataJob:
        def __init__(self, url, file=None):
            self.url = url
            self.data = [
                (2, {
                    "id": "123",
                    "post_type": "image",
                    "desc": "Foto mantap",
                    "author": {"nickname": "Uqi"},
                    "music": {"duration": 17},
                    "imagePost": {"images": [{
                        "imageURL": {"urlList": ["https://x.test/a.jpg"]},
                    }]},
                }),
                (3, "https://x.test/a.jpg", {"type": "image"}),
                (3, "https://x.test/a.mp3", {"type": "audio"}),
            ]
            self.data_meta = []

        def run(self):
            return 0

    monkeypatch.setattr(job, "DataJob", FakeDataJob)
    info = dl.probe_photo("https://www.tiktok.com/@u/photo/123")
    assert info is not None
    assert info.title == "Foto mantap" and info.uploader == "Uqi"
    assert info.duration == 17 and info.photo_count == 1
    assert info.thumbnail == "https://x.test/a.jpg" and info.heights == []


def test_download_media_passes_ffmpeg_location(tmp_path, monkeypatch):
    fake_ffmpeg = tmp_path / "libffmpeg.so"
    fake_ffmpeg.write_bytes(b"x")
    monkeypatch.setenv("SCRAPIX_FFMPEG", str(fake_ffmpeg))
    captured = {}
    out = tmp_path / "out"

    class FakeYDL:
        def __init__(self, opts):
            captured.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            out.mkdir(parents=True, exist_ok=True)
            f = out / "clip.mp4"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    assert dl.download_media("https://x.test/v", out, kind="video") is not None
    assert captured["ffmpeg_location"] == str(fake_ffmpeg)


def test_probe_and_media_pass_cookiefile(tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    captured = {}
    out = tmp_path / "out"

    class FakeYDL:
        def __init__(self, opts):
            captured.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            if not download:
                return {"title": "t", "formats": []}
            out.mkdir(parents=True, exist_ok=True)
            f = out / "clip.mp4"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    assert dl.probe("https://x.test/v", cookies=cookies).title == "t"
    assert captured["cookiefile"] == str(cookies)

    path = dl.download_media("https://x.test/v", out, kind="video", cookies=cookies)
    assert path is not None and captured["cookiefile"] == str(cookies)


def test_images_pass_cookies_to_gallery_dl(tmp_path, monkeypatch):
    from gallery_dl import config, job

    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    seen = {}

    class FakeJob:
        def __init__(self, url):
            seen["url"] = url
            seen["cookies"] = config.get((), "cookies")
            seen["update"] = config.get((), "cookies-update")

        def run(self):
            return 0

    monkeypatch.setattr(job, "DownloadJob", FakeJob)
    assert dl.download_images("https://x.test/p", tmp_path / "out", cookies=cookies) == 0
    assert seen["cookies"] == str(cookies)
    assert seen["update"] is False
    config.clear()
