import pytest

from scrapix import downloader as dl
from scrapix.downloader import DownloadFailed


class _FakeYDL:
    def __init__(self, opts, info=None, error=None, capture=None):
        self.opts = opts
        self.info = info
        self.error = error
        self.capture = capture

    def __enter__(self):
        if self.capture is not None:
            self.capture.update(self.opts)
        return self

    def __exit__(self, *args):
        return False

    def extract_info(self, url, download=False):
        if self.error is not None:
            raise self.error
        return self.info


def test_parse_extra_args_accepts_string_and_sequence():
    assert dl.parse_extra_args("--limit-rate 1M --no-part") == [
        "--limit-rate",
        "1M",
        "--no-part",
    ]
    assert dl.parse_extra_args(["--retries", "3"]) == ["--retries", "3"]
    assert dl.parse_extra_args(("--force-ipv4",)) == ["--force-ipv4"]
    assert dl.parse_extra_args(None) == []
    assert dl.parse_extra_args("") == []


@pytest.mark.parametrize(
    "value",
    [
        "--exec=echo pwned",
        "--exec rm -rf /",
        "--exec-before-download=id",
        "-o /tmp/out",
        "-o/tmp/out",
        "-P /tmp/out",
        "--output=/tmp/out",
        "--outtmpl=/tmp/out",
        "--paths=/tmp/out",
        "--config-location=/tmp/cfg",
        "--plugin-dirs=/tmp/plugins",
        "--download-archive /tmp/a.txt",
        "--cookies-from-browser chrome",
        "--update",
    ],
)
def test_parse_extra_args_rejects_dangerous_flags(value):
    with pytest.raises(DownloadFailed, match="Opsi yt-dlp tidak diizinkan"):
        dl.parse_extra_args(value)


def test_parse_extra_args_rejects_newlines_null_long_and_too_many():
    with pytest.raises(DownloadFailed):
        dl.parse_extra_args("--no-part\n--exec id")
    with pytest.raises(DownloadFailed):
        dl.parse_extra_args(["--user-agent", "a\x00b"])
    with pytest.raises(DownloadFailed):
        dl.parse_extra_args(["--user-agent", "x" * 201])
    with pytest.raises(DownloadFailed):
        dl.parse_extra_args(["--no-part"] * 41)
    with pytest.raises(DownloadFailed):
        dl.parse_extra_args("'unterminated")


def test_download_media_applies_safe_extra_args_and_keeps_safety_opts(tmp_path, monkeypatch):
    captured = {}
    out = tmp_path / "out"

    class FakeYDL(_FakeYDL):
        def __init__(self, opts):
            super().__init__(opts, capture=captured)

        def extract_info(self, url, download=False):
            out.mkdir(parents=True, exist_ok=True)
            f = out / "clip.mp4"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    result = dl.download_media(
        "https://x.test/v",
        out,
        kind="video",
        extra_args="--limit-rate 1M --no-part",
    )
    assert result == out / "clip.mp4"
    assert captured.get("ratelimit") == 1024 * 1024 or captured.get("limit_rate") == 1024 * 1024
    assert captured.get("nopart") is True
    assert captured["noplaylist"] is True
    assert captured["paths"] == {}
    assert captured["outtmpl"].startswith(str(out))
    assert captured["progress_hooks"]
    assert captured["logger"].__class__.__name__ == "_QuietLogger"
    assert captured["format"]


def test_probe_applies_safe_extra_args_and_keeps_safety_opts(monkeypatch):
    captured = {}
    fake_info = {"title": "t", "formats": []}

    class FakeYDL(_FakeYDL):
        def __init__(self, opts):
            super().__init__(opts, info=fake_info, capture=captured)

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    media = dl.probe(
        "https://x.test/v",
        extra_args=["--limit-rate", "1M", "--no-part"],
    )
    assert media.title == "t"
    assert captured.get("ratelimit") == 1024 * 1024 or captured.get("limit_rate") == 1024 * 1024
    assert captured.get("nopart") is True
    assert captured["skip_download"] is True
    assert captured["noplaylist"] is True
    assert captured["outtmpl"] == {}
    assert captured["paths"] == {}


def test_download_media_rejects_dangerous_extra_args_before_download(tmp_path, monkeypatch):
    out = tmp_path / "out"
    called = False

    class FakeYDL:
        def __init__(self, opts):
            nonlocal called
            called = True

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    with pytest.raises(DownloadFailed):
        dl.download_media("https://x.test/v", out, kind="video", extra_args="--exec=id")
    assert called is False
    assert not out.exists()


def test_list_playlist_expands_entries_and_limit(tmp_path, monkeypatch):
    cookies = tmp_path / "cookies.txt"
    cookies.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    captured = {}
    info = {
        "_type": "playlist",
        "entries": [
            {"webpage_url": "https://www.youtube.com/watch?v=a", "title": "A"},
            {"url": "https://www.youtube.com/watch?v=b", "title": "B"},
            {"url": "c", "id": "c", "ie_key": "Youtube", "title": "C"},
            {"id": "d", "ie_key": "Youtube"},
            {"title": "no url"},
        ],
    }

    class FakeYDL:
        def __init__(self, opts):
            captured.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            captured["called_url"] = url
            captured["download"] = download
            return info

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    entries = dl.list_playlist("https://www.youtube.com/playlist?list=x", cookies=cookies, limit=4)
    assert entries == [
        {"url": "https://www.youtube.com/watch?v=a", "title": "A"},
        {"url": "https://www.youtube.com/watch?v=b", "title": "B"},
        {"url": "https://www.youtube.com/watch?v=c", "title": "C"},
        {"url": "https://www.youtube.com/watch?v=d", "title": "https://www.youtube.com/watch?v=d"},
    ]
    assert captured["noplaylist"] is False
    assert captured["extract_flat"] is True
    assert captured["skip_download"] is True
    assert captured["quiet"] is True
    assert captured["cookiefile"] == str(cookies)
    assert captured["logger"].__class__.__name__ == "_QuietLogger"
    assert captured["download"] is False

    entries = dl.list_playlist("https://www.youtube.com/playlist?list=x", limit=2)
    assert len(entries) == 2


def test_list_playlist_single_video(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return {"webpage_url": "https://x.test/watch?v=1", "title": "One"}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    assert dl.list_playlist("https://x.test/watch?v=1") == [
        {"url": "https://x.test/watch?v=1", "title": "One"}
    ]


def test_list_playlist_single_video_falls_back_to_input_url(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return {}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    assert dl.list_playlist("https://x.test/watch?v=1") == [
        {"url": "https://x.test/watch?v=1", "title": "https://x.test/watch?v=1"}
    ]


def test_list_playlist_download_error_raises_download_failed(monkeypatch):
    class FakeYDL:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            raise dl.DownloadError("boom")

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    with pytest.raises(DownloadFailed, match="boom"):
        dl.list_playlist("https://x.test/playlist")
