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
        if self.capture is not None:
            self.capture["called_url"] = url
            self.capture["download"] = download
        if self.error is not None:
            raise self.error
        return self.info


def test_search_music_normalizes_results_and_opts(monkeypatch):
    captured = {}
    info = {
        "entries": [
            {
                "webpage_url": "https://www.youtube.com/watch?v=abcdefghijk",
                "title": "Lagu Pertama",
                "uploader": "Artis A",
                "duration": 125,
                "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hq.jpg",
            },
            {
                "id": "12345678901",
                "ie_key": "Youtube",
                "title": "Id Saja",
                "channel": "Channel B",
                "duration": 42.5,
                "thumbnails": [
                    {"url": "https://img.test/small.jpg"},
                    {"url": "https://img.test/large.jpg"},
                ],
            },
            {
                "url": "https://example.test/stream/1",
                "uploader": "Artis C",
            },
            {
                "id": "short",
                "url": "not-a-url",
                "title": "Tanpa URL",
            },
            "bukan dict",
        ]
    }

    class FakeYDL(_FakeYDL):
        def __init__(self, opts):
            super().__init__(opts, info=info, capture=captured)

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    results = dl.search_music("  lagu  ", limit=4)

    assert results == [
        {
            "url": "https://www.youtube.com/watch?v=abcdefghijk",
            "title": "Lagu Pertama",
            "uploader": "Artis A",
            "duration": 125,
            "thumbnail": "https://i.ytimg.com/vi/abcdefghijk/hq.jpg",
        },
        {
            "url": "https://www.youtube.com/watch?v=12345678901",
            "title": "Id Saja",
            "uploader": "Channel B",
            "duration": 42.5,
            "thumbnail": "https://img.test/large.jpg",
        },
        {
            "url": "https://example.test/stream/1",
            "title": "Tanpa judul",
            "uploader": "Artis C",
            "duration": 0,
            "thumbnail": "",
        },
    ]
    assert captured["called_url"] == "ytsearch4:lagu"
    assert captured["download"] is False
    assert captured["skip_download"] is True
    assert captured["extract_flat"] is True
    assert captured["noplaylist"] is False
    assert captured["quiet"] is True
    assert captured["logger"].__class__.__name__ == "_QuietLogger"


def test_search_music_defaults_and_limit(monkeypatch):
    info = {
        "entries": [
            {"id": "abcdefghijk", "ie_key": "Youtube", "title": "Satu"},
            {"id": "abcdefghijk", "ie_key": "Youtube", "title": "Dua"},
        ]
    }

    class FakeYDL(_FakeYDL):
        def __init__(self, opts):
            super().__init__(opts, info=info)

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    results = dl.search_music("q", limit=1)
    assert len(results) == 1
    assert results[0]["uploader"] == "YouTube"
    assert results[0]["duration"] == 0
    assert results[0]["thumbnail"] == ""


@pytest.mark.parametrize(
    "query,limit",
    [
        ("", 12),
        ("   ", 12),
        ("x" * 121, 12),
        (None, 12),
        ("lagu", 0),
        ("lagu", 31),
        ("lagu", "12"),
        ("lagu", True),
    ],
)
def test_search_music_rejects_invalid_query_or_limit(query, limit):
    with pytest.raises(DownloadFailed):
        dl.search_music(query, limit=limit)


@pytest.mark.parametrize(
    "error",
    [dl.DownloadError("boom"), dl.DownloadCancelled("stop")],
)
def test_search_music_errors_become_download_failed(monkeypatch, error):
    class FakeYDL(_FakeYDL):
        def __init__(self, opts):
            super().__init__(opts, error=error)

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    with pytest.raises(DownloadFailed, match="boom|stop"):
        dl.search_music("lagu")


def test_search_music_no_entries_returns_empty(monkeypatch):
    for info in (None, {}, {"entries": None}, {"entries": []}):
        class FakeYDL(_FakeYDL):
            def __init__(self, opts, _info=info):
                super().__init__(opts, info=_info)

        monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
        assert dl.search_music("lagu") == []


def test_download_media_audio_includes_metadata_postprocessor(tmp_path, monkeypatch):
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
            work = out.parent / "private"
            work.mkdir(parents=True, exist_ok=True)
            f = work / "clip.mp3"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    path = dl.download_media(
        "https://x.test/audio",
        out,
        kind="audio",
        extra_args="--limit-rate 1M",
    )
    assert path == out / "clip.mp3"
    keys = [pp["key"] for pp in captured["postprocessors"]]
    assert keys == ["FFmpegExtractAudio", "FFmpegMetadata"]
    assert captured["postprocessors"][0]["preferredcodec"] == "mp3"
    assert captured["noplaylist"] is True
    assert captured["outtmpl"].startswith(str(out))


def test_audio_output_codec_falls_back_to_m4a_without_mp3_encoder(tmp_path, monkeypatch):
    fake_ffmpeg = tmp_path / "ffmpeg-no-mp3"
    fake_ffmpeg.write_text(
        "#!/bin/sh\n"
        "printf 'Encoders:\\n A....D aac                  AAC (Advanced Audio Coding)\\n'\n",
        encoding="utf-8",
    )
    fake_ffmpeg.chmod(0o755)
    monkeypatch.setenv("SCRAPIX_FFMPEG", str(fake_ffmpeg))
    assert dl.audio_output_codec() == "m4a"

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
            work = out.parent / "private-m4a"
            work.mkdir(parents=True, exist_ok=True)
            f = work / "clip.m4a"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    path = dl.download_media("https://x.test/audio", out, kind="audio", abr=192)
    assert path == out / "clip.m4a"
    assert captured["postprocessors"][0]["preferredcodec"] == "m4a"
    assert captured["postprocessors"][0]["preferredcodec"] != "mp3"


def test_js_runtime_opts_passed_to_ytdlp_when_quickjs_configured(tmp_path, monkeypatch):
    qjs = tmp_path / "libquickjs.so"
    qjs.write_bytes(b"x")
    monkeypatch.setenv("SCRAPIX_QUICKJS", str(qjs))
    captured = {}

    class FakeYDL:
        def __init__(self, opts):
            captured.update(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return {"title": "T", "uploader": "U", "duration": 1, "formats": []}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    info = dl.probe("https://example.test/v")
    assert info.title == "T"
    assert captured["js_runtimes"] == {"quickjs": {"path": str(qjs)}}


def test_download_media_retries_youtube_403_with_alt_clients(tmp_path, monkeypatch):
    from yt_dlp.utils import DownloadError

    out = tmp_path / "out"
    out.mkdir()
    attempts = []

    class FakeYDL:
        def __init__(self, opts):
            attempts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            if len(attempts) == 1:
                raise DownloadError("ERROR: unable to download video data: HTTP Error 403: Forbidden")
            f = out / "clip.mp4"
            f.write_bytes(b"x")
            return {"requested_downloads": [{"filepath": str(f)}]}

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    path = dl.download_media("https://youtu.be/abc12345678", out, kind="video")
    assert path == out / "clip.mp4"
    assert len(attempts) == 2
    assert "extractor_args" not in attempts[0]
    clients = attempts[1]["extractor_args"]["youtube"]["player_client"]
    assert clients == ["ios_producer"]
    assert attempts[1]["noplaylist"] is True
    assert attempts[1]["outtmpl"] == attempts[0]["outtmpl"]


def test_download_media_youtube_403_retries_ipv4_and_reports_hint(tmp_path, monkeypatch):
    from yt_dlp.utils import DownloadError

    out = tmp_path / "out"
    out.mkdir()
    attempts = []

    class FakeYDL:
        def __init__(self, opts):
            attempts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            raise DownloadError("ERROR: unable to download video data: HTTP Error 403: Forbidden")

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    with pytest.raises(DownloadFailed, match="YouTube menolak unduhan"):
        dl.download_media("https://www.youtube.com/watch?v=abc12345678", out, kind="video")
    assert len(attempts) == 5
    assert attempts[1]["extractor_args"]["youtube"]["player_client"] == ["ios_producer"]
    assert attempts[2].get("source_address") == "0.0.0.0"
    assert attempts[3]["extractor_args"]["youtube"]["player_client"] == ["ios_producer"]
    assert attempts[3].get("source_address") == "0.0.0.0"
    assert attempts[4]["extractor_args"]["youtube"]["player_client"] == ["android_vr"]
    assert attempts[4].get("source_address") == "0.0.0.0"


def test_download_media_non_youtube_error_not_retried(tmp_path, monkeypatch):
    from yt_dlp.utils import DownloadError

    out = tmp_path / "out"
    out.mkdir()
    attempts = []

    class FakeYDL:
        def __init__(self, opts):
            attempts.append(opts)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            raise DownloadError("ERROR: HTTP Error 403: Forbidden")

    monkeypatch.setattr(dl.yt_dlp, "YoutubeDL", FakeYDL)
    with pytest.raises(DownloadFailed):
        dl.download_media("https://example.test/v", out, kind="video")
    assert len(attempts) == 1
