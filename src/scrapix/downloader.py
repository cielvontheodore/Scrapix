from __future__ import annotations

import contextlib
import functools
import io
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import yt_dlp
from yt_dlp.utils import DownloadCancelled, DownloadError

from .cancel import JobCancelled, check_cancel, run_process

AUDIO_BITRATES = (320, 192, 128)
VIDEO_AUDIO_BITRATES = (192, 128)

# on_progress(downloaded_bytes, total_bytes_or_None)
ProgressFn = Callable[[int, "int | None"], None]

# gallery-dl keeps its options in a process-wide config dict, so calls have to
# be serialized (the web app also holds this lock around its folder snapshot).
GALLERY_LOCK = threading.RLock()


class _QuietLogger:
    """Stop yt-dlp from printing over our own UI."""

    def debug(self, msg): pass
    def info(self, msg): pass
    def warning(self, msg): pass
    def error(self, msg): pass


class DownloadFailed(Exception):
    """Any error we want to show to the user as plain text."""


@dataclass
class MediaInfo:
    title: str
    uploader: str | None
    duration: int | None
    heights: list[int]  # available video heights, high to low
    thumbnail: str | None = None
    photo_count: int = 0  # >0 for TikTok photo posts


def ffmpeg_path() -> str | None:
    """FFmpeg executable from SCRAPIX_FFMPEG (Android) or PATH."""
    path = os.environ.get("SCRAPIX_FFMPEG") or shutil.which("ffmpeg")
    if path and Path(path).is_file():
        return path
    return None


def has_ffmpeg() -> bool:
    return ffmpeg_path() is not None


@functools.lru_cache(maxsize=8)
def _ffmpeg_encoder_set(binary: str) -> frozenset[str] | None:
    """Return available FFmpeg encoder names, or None if probing fails."""
    try:
        proc = subprocess.run(
            [binary, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    stdout = proc.stdout or ""
    if proc.returncode != 0 or "Encoders:" not in stdout:
        return None
    names: set[str] = set()
    for line in stdout.splitlines():
        match = re.match(r"^\s*[VAS][.A-Z]{5}\s+([^\s=]\S*)", line)
        if match:
            names.add(match.group(1))
    return frozenset(names) if names else None


def audio_output_codec(ffmpeg_bin: str | None = None) -> str:
    """Prefer MP3 when FFmpeg supports it, otherwise fall back to AAC/M4A.

    If encoder probing fails (fake binary in tests, broken install), keep the
    historical MP3 default and let the actual conversion report the error.
    """
    binary = ffmpeg_bin or ffmpeg_path()
    if not binary:
        return "mp3"
    encoders = _ffmpeg_encoder_set(binary)
    if encoders is None:
        return "mp3"
    if "libmp3lame" in encoders or "libshine" in encoders:
        return "mp3"
    return "m4a"


def quickjs_path() -> str | None:
    """Bundled QuickJS runtime for yt-dlp EJS challenge solving (Android)."""
    path = os.environ.get("SCRAPIX_QUICKJS")
    if path and Path(path).is_file():
        return path
    return None


def _js_runtime_opts() -> dict:
    path = quickjs_path()
    if path:
        return {"js_runtimes": {"quickjs": {"path": path}}}
    return {}


def _is_youtube_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def _is_youtube_403(message: str) -> bool:
    text = str(message or "").lower()
    return "403" in text and ("forbidden" in text or "unable to download video data" in text)


def _with_youtube_client(base_opts: dict, clients: list[str]) -> dict:
    alt = dict(base_opts)
    existing = base_opts.get("extractor_args")
    merged: dict = {}
    if isinstance(existing, dict):
        for key, value in existing.items():
            if isinstance(value, dict):
                merged[key] = {
                    k: (list(v) if isinstance(v, (list, tuple)) else v)
                    for k, v in value.items()
                }
            else:
                merged[key] = value
    youtube = merged.get("youtube")
    if not isinstance(youtube, dict):
        youtube = {}
    youtube["player_client"] = list(clients)
    merged["youtube"] = youtube
    alt["extractor_args"] = merged
    return alt


def _retry_opts_for_403(
    base_opts: dict, attempt: int, kind: str
) -> dict | None:
    """Alternate YouTube extraction/download profiles for HTTP 403 retries."""
    if attempt == 1:
        # Avoid clients whose media URLs may be rejected; ios_producer still
        # exposes audio-only m4a formats.
        return _with_youtube_client(base_opts, ["ios_producer"])
    if attempt == 2:
        ipv4 = dict(base_opts)
        ipv4["source_address"] = "0.0.0.0"
        return ipv4
    if attempt == 3:
        combo = _with_youtube_client(base_opts, ["ios_producer"])
        combo["source_address"] = "0.0.0.0"
        return combo
    if attempt == 4:
        combo = _with_youtube_client(base_opts, ["android_vr"])
        combo["source_address"] = "0.0.0.0"
        return combo
    return None


def _clear_audio_workdir(work: Path) -> None:
    try:
        for child in work.iterdir():
            if child.is_file() or child.is_symlink():
                child.unlink(missing_ok=True)
            elif child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
    except OSError:
        pass


def _to_media_info(info: dict) -> MediaInfo:
    if info.get("_type") == "playlist":
        raise DownloadFailed("Link playlist belum didukung. Pakai link satu video.")
    heights = sorted(
        {
            f["height"]
            for f in info.get("formats") or []
            if f.get("height") and f.get("vcodec") != "none"
        },
        reverse=True,
    )
    return MediaInfo(
        title=info.get("title") or "untitled",
        uploader=info.get("uploader"),
        duration=info.get("duration"),
        heights=heights,
        thumbnail=info.get("thumbnail"),
    )


def _cookie_path(cookies: str | Path | None) -> str | None:
    if cookies is None:
        return None
    path = Path(cookies).expanduser()
    if not path.is_file():
        raise DownloadFailed(f"File cookies tidak ditemukan: {path}")
    return str(path)


def _gallery_config(cookie: str | None, outdir: Path | None = None) -> None:
    from gallery_dl import config

    config.clear()
    config.load()
    if outdir is not None:
        config.set(("extractor",), "base-directory", str(outdir))
    if cookie:
        config.set((), "cookies", cookie)
        # Don't let gallery-dl rewrite the cookie file with looser perms.
        config.set((), "cookies-update", False)


def _resolve_short_url(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    if host not in ("vt.tiktok.com", "vm.tiktok.com", "www.tiktok.com"):
        return url
    if host == "www.tiktok.com" and "/t/" not in urlparse(url).path:
        return url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
        )
    }
    for method in ("HEAD", "GET"):
        try:
            req = urllib.request.Request(url, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.geturl()
        except Exception:
            continue
    return url


def probe_photo(
    url: str,
    cookies: str | Path | None = None,
) -> MediaInfo | None:
    """Probe a TikTok photo post through gallery-dl metadata.

    Returns None when the link is not a supported photo post.
    """
    cookie = _cookie_path(cookies)
    try:
        from gallery_dl import job
    except ImportError:
        return None

    target = _resolve_short_url(url)
    with GALLERY_LOCK:
        try:
            _gallery_config(cookie)
            sink = io.StringIO()
            djob = job.DataJob(target, file=sink)
            djob.run()
        except Exception:
            return None
    data = getattr(djob, "data", None) or []
    post = None
    urls: list[tuple[str, dict]] = []
    for entry in data:
        if not isinstance(entry, (list, tuple)) or not entry:
            continue
        if entry[0] == 2 and len(entry) >= 2 and isinstance(entry[1], dict):
            post = entry[1]
        elif entry[0] == 3 and len(entry) >= 2:
            meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
            urls.append((str(entry[1]), meta))
    if post is None:
        for meta in getattr(djob, "data_meta", None) or []:
            if isinstance(meta, dict):
                post = meta
                break
    if not isinstance(post, dict):
        return None

    image_post = post.get("imagePost")
    post_type = post.get("post_type")
    if post_type != "image" and not image_post:
        return None
    images = image_post.get("images") if isinstance(image_post, dict) else None
    if not isinstance(images, list):
        images = []
    image_count = sum(1 for _, meta in urls if meta.get("type") == "image")
    photo_count = max(len(images), image_count)
    if photo_count <= 0:
        return None

    music = post.get("music") if isinstance(post.get("music"), dict) else {}
    duration = music.get("duration")
    try:
        duration = int(duration) if duration else None
    except (TypeError, ValueError):
        duration = None

    author = post.get("author") if isinstance(post.get("author"), dict) else {}
    uploader = author.get("nickname") or author.get("uniqueId")
    if not uploader and isinstance(post.get("user"), str):
        uploader = post.get("user")
    title = str(
        post.get("desc")
        or post.get("title")
        or f"TikTok photo #{post.get('id') or ''}"
    ).strip()[:200]
    thumbnail = None
    if images and isinstance(images[0], dict):
        image_field = images[0].get("imageURL")
        url_list = image_field.get("urlList") if isinstance(image_field, dict) else None
        if isinstance(url_list, list) and url_list:
            thumbnail = str(url_list[0])
    if not thumbnail:
        for item_url, meta in urls:
            if meta.get("type") == "image":
                thumbnail = item_url
                break
    if not thumbnail and urls:
        thumbnail = urls[0][0]
    return MediaInfo(
        title=title,
        uploader=uploader,
        duration=duration,
        heights=[],
        thumbnail=thumbnail,
        photo_count=photo_count,
    )


_BLOCKED_EXTRA_FLAGS = frozenset({
    "--exec",
    "--exec-before-download",
    "--plugin-dirs",
    "--config-location",
    "--config-locations",
    "--netrc",
    "--netrc-location",
    "--cookies-from-browser",
    "--update",
    "--update-to",
    "--rm-cache-dir",
    "--paths",
    "-P",
    "--output",
    "-o",
    "--outtmpl",
    "--download-archive",
    # Other flags that can read/write arbitrary paths or launch programs.
    "--batch-file",
    "-a",
    "--load-info-json",
    "--cache-dir",
    "--ffmpeg-location",
    "--external-downloader",
    "--external-downloader-args",
    "--downloader",
    "--print-to-file",
})

_EXTRA_ARGS_MAX_TOKENS = 40
_EXTRA_ARG_MAX_CHARS = 200


def parse_extra_args(value: str | list[str] | tuple[str, ...] | None) -> list[str]:
    """Validate untrusted yt-dlp CLI options and return them as tokens."""
    if value is None:
        return []
    if isinstance(value, str):
        if any(ch in value for ch in ("\x00", "\n", "\r")):
            raise DownloadFailed("Opsi yt-dlp tidak diizinkan: mengandung baris baru/null.")
        try:
            tokens = shlex.split(value)
        except ValueError as exc:
            raise DownloadFailed(f"Opsi yt-dlp tidak valid: {exc}") from exc
    elif isinstance(value, (list, tuple)):
        tokens = []
        for item in value:
            if not isinstance(item, str):
                raise DownloadFailed("Opsi yt-dlp harus berupa teks.")
            tokens.append(item)
    else:
        raise DownloadFailed("Opsi yt-dlp harus berupa teks atau daftar.")

    if len(tokens) > _EXTRA_ARGS_MAX_TOKENS:
        raise DownloadFailed(
            f"Opsi yt-dlp tidak diizinkan: terlalu banyak argumen "
            f"(maksimal {_EXTRA_ARGS_MAX_TOKENS})."
        )
    for token in tokens:
        if any(ch in token for ch in ("\x00", "\n", "\r")):
            raise DownloadFailed("Opsi yt-dlp tidak diizinkan: mengandung baris baru/null.")
        if len(token) > _EXTRA_ARG_MAX_CHARS:
            raise DownloadFailed(
                f"Opsi yt-dlp tidak diizinkan: argumen terlalu panjang "
                f"(maksimal {_EXTRA_ARG_MAX_CHARS} karakter)."
            )
        flag = token.split("=", 1)[0]
        blocked = flag in _BLOCKED_EXTRA_FLAGS
        # Catch short options with their value attached, e.g. -o/tmp/x.
        if not token.startswith("--"):
            if token.startswith("-o") or token.startswith("-P") or token.startswith("-a"):
                blocked = True
        if blocked:
            raise DownloadFailed(f"Opsi yt-dlp tidak diizinkan: {token}")
    return tokens


_REAL_YOUTUBE_DL = yt_dlp.YoutubeDL
_PARSE_OPTIONS_LOCK = threading.Lock()


def _parse_extra_opts(extra_args: str | list[str] | None) -> dict:
    """Turn validated extra CLI args into an yt-dlp opts diff."""
    tokens = parse_extra_args(extra_args)
    if not tokens:
        return {}

    def _parse(argv: list[str]) -> dict:
        # yt_dlp.parse_options validates templates through yt_dlp.YoutubeDL.
        # If callers/tests swapped in a fake class, use the real one just here.
        current = yt_dlp.YoutubeDL
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            if current is _REAL_YOUTUBE_DL:
                return dict(yt_dlp.parse_options(argv).ydl_opts)
            with _PARSE_OPTIONS_LOCK:
                yt_dlp.YoutubeDL = _REAL_YOUTUBE_DL
                try:
                    return dict(yt_dlp.parse_options(argv).ydl_opts)
                finally:
                    yt_dlp.YoutubeDL = current

    try:
        defaults = _parse([])
        parsed = _parse(tokens)
    except (SystemExit, Exception) as exc:
        raise DownloadFailed(f"Opsi yt-dlp tidak valid: {exc}") from exc

    extra = {
        key: value
        for key, value in parsed.items()
        if key not in defaults or defaults[key] != value
    }
    flags = {tok.split("=", 1)[0] for tok in tokens}
    # This flag is already yt-dlp's default, so it does not show up in the diff.
    if "--geo-bypass" in flags:
        extra["geo_bypass"] = True
    return extra


def list_playlist(
    url: str,
    cookies: str | Path | None = None,
    limit: int = 100,
) -> list[dict]:
    """Expand a playlist URL into a list of {url, title} entries."""
    cookie = _cookie_path(cookies)
    target = _resolve_short_url(url)
    opts = {
        "logger": _QuietLogger(),
        "noplaylist": False,
        "extract_flat": True,
        "skip_download": True,
        "quiet": True,
    }
    if cookie:
        opts["cookiefile"] = cookie
    opts.update(_js_runtime_opts())
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(target, download=False)
    except DownloadError as e:
        raise DownloadFailed(str(e)) from e
    if not isinstance(info, dict):
        return []

    if info.get("_type") == "playlist" and isinstance(info.get("entries"), list):
        results: list[dict] = []
        for entry in info.get("entries") or []:
            if len(results) >= max(limit, 0):
                break
            if not isinstance(entry, dict):
                continue
            entry_url = entry.get("webpage_url")
            raw_url = entry.get("url")
            if not entry_url and isinstance(raw_url, str) and raw_url.startswith(("http://", "https://")):
                entry_url = raw_url
            if not entry_url:
                ie_key = str(entry.get("ie_key") or "").lower()
                entry_id = entry.get("id")
                if entry_id and ie_key in ("youtube", "youtubetab"):
                    entry_url = f"https://www.youtube.com/watch?v={entry_id}"
            if not entry_url:
                continue
            results.append({
                "url": entry_url,
                "title": entry.get("title") or entry_url,
            })
        return results

    webpage_url = info.get("webpage_url") or url
    return [{
        "url": webpage_url,
        "title": info.get("title") or url,
    }]


def search_music(query: str, limit: int = 12) -> list[dict]:
    """Search YouTube music results without downloading anything."""
    if not isinstance(query, str):
        raise DownloadFailed("Kata kunci pencarian harus berupa teks.")
    query = query.strip()
    if not query:
        raise DownloadFailed("Kata kunci pencarian tidak boleh kosong.")
    if len(query) > 120:
        raise DownloadFailed("Kata kunci pencarian terlalu panjang (maksimal 120 karakter).")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 30:
        raise DownloadFailed("Batas pencarian harus antara 1 dan 30.")

    opts = {
        "logger": _QuietLogger(),
        "quiet": True,
        "skip_download": True,
        "extract_flat": True,
        "noplaylist": False,
    }
    opts.update(_js_runtime_opts())
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
    except (DownloadError, DownloadCancelled) as e:
        raise DownloadFailed(str(e)) from e

    if not isinstance(info, dict):
        return []
    entries = info.get("entries")
    if not isinstance(entries, list):
        return []

    results: list[dict] = []
    for entry in entries:
        if len(results) >= limit:
            break
        if not isinstance(entry, dict):
            continue

        entry_id = entry.get("id")
        entry_id = str(entry_id) if entry_id else ""
        ie_key = str(entry.get("ie_key") or "").lower()
        raw_url = entry.get("url")
        raw_url = raw_url if isinstance(raw_url, str) else ""
        webpage_url = entry.get("webpage_url")
        if isinstance(webpage_url, str) and webpage_url.startswith(("http://", "https://")):
            url = webpage_url
        elif entry_id and (
            ie_key in ("youtube", "youtubetab") or not raw_url or len(entry_id) == 11
        ):
            url = f"https://www.youtube.com/watch?v={entry_id}"
        elif raw_url.startswith(("http://", "https://")):
            url = raw_url
        else:
            continue

        title = entry.get("title") or "Tanpa judul"
        uploader = entry.get("uploader") or entry.get("channel") or "YouTube"

        duration = entry.get("duration")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)):
            duration = 0

        thumbnail = entry.get("thumbnail")
        if not thumbnail:
            thumbnail = ""
            thumbnails = entry.get("thumbnails")
            if isinstance(thumbnails, list):
                for thumb in thumbnails:
                    if isinstance(thumb, dict) and thumb.get("url"):
                        thumbnail = str(thumb["url"])
        else:
            thumbnail = str(thumbnail)

        results.append({
            "url": url,
            "title": str(title),
            "uploader": str(uploader),
            "duration": duration,
            "thumbnail": thumbnail,
        })
    return results


def probe(
    url: str,
    cookies: str | Path | None = None,
    extra_args: str | list[str] | None = None,
) -> MediaInfo:
    """Read info about the link without downloading anything."""
    opts: dict = {"logger": _QuietLogger(), "noplaylist": True, "skip_download": True}
    cookie = _cookie_path(cookies)
    if cookie:
        opts["cookiefile"] = cookie
    if extra_args:
        opts.update(_parse_extra_opts(extra_args))
    # Re-force safety-critical options so extras cannot change them.
    opts["logger"] = _QuietLogger()
    opts["noplaylist"] = True
    opts["skip_download"] = True
    opts["outtmpl"] = {}
    opts["paths"] = {}
    if cookie:
        opts["cookiefile"] = cookie
    opts.update(_js_runtime_opts())
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as e:
        raise DownloadFailed(str(e)) from e
    return _to_media_info(info)


def video_format(height: int | None, abr: int | None, ffmpeg: bool) -> str:
    h = f"[height<={height}]" if height else ""
    a = f"[abr<={abr}]" if abr else ""
    if ffmpeg:
        parts = [f"bv*{h}+ba{a}", f"bv*{h}+ba", f"b{h}", "b"]
    else:
        parts = [f"b{h}", "b"]
    return "/".join(dict.fromkeys(parts))  # drop duplicates, keep order


def download_media(
    url: str,
    outdir: Path,
    *,
    kind: str,
    height: int | None = None,
    abr: int | None = None,
    on_progress: ProgressFn | None = None,
    cookies: str | Path | None = None,
    cancel=None,
    extra_args: str | list[str] | None = None,
) -> Path | None:
    """Download video (kind="video") or MP3 audio (kind="audio")."""
    check_cancel(cancel)
    extra_opts = _parse_extra_opts(extra_args) if extra_args else {}
    cookie = _cookie_path(cookies)
    outdir.mkdir(parents=True, exist_ok=True)
    ffmpeg_bin = ffmpeg_path()
    ffmpeg = ffmpeg_bin is not None
    if kind == "audio" and not ffmpeg:
        raise DownloadFailed("Audio MP3/M4A butuh ffmpeg.")
    audio_codec = audio_output_codec(ffmpeg_bin) if kind == "audio" else "mp3"

    # Audio is extracted in a private temp folder. yt-dlp deletes the source file
    # after extraction, and that source can share its name with a video the user
    # already downloaded.
    work = Path(tempfile.mkdtemp(prefix=".scrapix-", dir=outdir)) if kind == "audio" else outdir
    outtmpl = str(work / "%(title).150B [%(id)s].%(ext)s")

    def hook(d: dict) -> None:
        if cancel is not None and cancel():
            raise DownloadCancelled("Dibatalkan")
        if on_progress and d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            on_progress(d.get("downloaded_bytes") or 0, total)

    opts: dict = {
        "outtmpl": outtmpl,
        "noplaylist": True,
        "logger": _QuietLogger(),
        "noprogress": True,
        "progress_hooks": [hook],
    }
    opts.update(_js_runtime_opts())
    if cookie:
        opts["cookiefile"] = cookie
    if ffmpeg_bin:
        opts["ffmpeg_location"] = ffmpeg_bin
    if kind == "audio":
        q = abr or AUDIO_BITRATES[0]
        opts["format"] = f"ba[abr<={q}]/ba/b"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": audio_codec, "preferredquality": str(q)},
            {"key": "FFmpegMetadata"},
        ]
    else:
        opts["format"] = video_format(height, abr, ffmpeg)
        if ffmpeg:
            opts["merge_output_format"] = "mp4"

    if extra_opts:
        opts.update(extra_opts)
    # Re-force safety-critical options so extras cannot redirect output,
    # bypass staging, disable progress/cancel hooks, or override our format.
    opts["outtmpl"] = outtmpl
    opts["paths"] = {}
    opts["noplaylist"] = True
    opts["logger"] = _QuietLogger()
    opts["noprogress"] = True
    opts["progress_hooks"] = [hook]
    if cookie:
        opts["cookiefile"] = cookie
    if ffmpeg_bin:
        opts["ffmpeg_location"] = ffmpeg_bin
    else:
        opts.pop("ffmpeg_location", None)
    if kind == "audio":
        q = abr or AUDIO_BITRATES[0]
        opts["format"] = f"ba[abr<={q}]/ba/b"
        opts["postprocessors"] = [
            {"key": "FFmpegExtractAudio", "preferredcodec": audio_codec, "preferredquality": str(q)},
            {"key": "FFmpegMetadata"},
        ]
        opts.pop("merge_output_format", None)
    else:
        opts["format"] = video_format(height, abr, ffmpeg)
        opts.pop("postprocessors", None)
        if ffmpeg:
            opts["merge_output_format"] = "mp4"
        else:
            opts.pop("merge_output_format", None)

    try:
        is_youtube = _is_youtube_url(url)
        info = None
        last_error: DownloadError | None = None
        for attempt in range(5 if is_youtube else 1):
            attempt_opts = opts if attempt == 0 else _retry_opts_for_403(opts, attempt, kind)
            if attempt_opts is None:
                break
            if attempt > 0 and work != outdir:
                _clear_audio_workdir(work)
            try:
                with yt_dlp.YoutubeDL(attempt_opts) as ydl:
                    info = ydl.extract_info(url, download=True)
                last_error = None
                break
            except DownloadCancelled as e:
                raise JobCancelled() from e
            except DownloadError as e:
                if cancel is not None and cancel():
                    raise JobCancelled() from e
                last_error = e
                if is_youtube and _is_youtube_403(str(e)):
                    if attempt < 4:
                        continue
                    break
                raise DownloadFailed(str(e)) from e
        if last_error is not None:
            raise DownloadFailed(
                str(last_error)
                + " (YouTube menolak unduhan. Coba koneksi lain atau cookies YouTube.)"
            ) from last_error
        if cancel is not None and cancel():
            raise JobCancelled()

        done = (info or {}).get("requested_downloads") or []
        path = Path(done[0]["filepath"]) if done and done[0].get("filepath") else None
        if kind == "audio" and path is not None:
            path = _move_unique(path, outdir)
        return path
    finally:
        if work != outdir:
            shutil.rmtree(work, ignore_errors=True)


def _move_unique(src: Path, dest_dir: Path) -> Path:
    """Move src into dest_dir without overwriting: name.mp3, name (1).mp3, ..."""
    target = dest_dir / src.name
    n = 1
    while target.exists():
        target = dest_dir / f"{src.stem} ({n}){src.suffix}"
        n += 1
    shutil.move(str(src), str(target))
    return target


class _CancellableDownloadJob:
    """Build a gallery-dl DownloadJob that stops between files when cancelled."""

    @staticmethod
    def build(url: str, cancel):
        from gallery_dl import exception, job

        class _Job(job.DownloadJob):
            def handle_url(self, item_url, kwdict):
                if cancel is not None and cancel():
                    raise exception.StopExtraction("Dibatalkan")
                return super().handle_url(item_url, kwdict)

        return _Job(url)


def download_images(
    url: str,
    outdir: Path,
    cookies: str | Path | None = None,
    cancel=None,
) -> int:
    """Download pictures with gallery-dl. Returns its status code (0 = ok)."""
    check_cancel(cancel)
    cookie = _cookie_path(cookies)
    outdir.mkdir(parents=True, exist_ok=True)
    with GALLERY_LOCK:
        _gallery_config(cookie, outdir)
        if cancel is None:
            from gallery_dl import job
            dl_job = job.DownloadJob(url)
        else:
            dl_job = _CancellableDownloadJob.build(url, cancel)
        code = dl_job.run()
        check_cancel(cancel)
        return code


_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
_AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".ogg", ".wav", ".opus"}


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned or "scrapix-slideshow")[:100]


def _unique_path(dest_dir: Path, filename: str) -> Path:
    target = dest_dir / filename
    stem, suffix = target.stem, target.suffix
    n = 1
    while target.exists():
        target = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    return target


def _concat_path(path: Path) -> str:
    return str(path.resolve()).replace("'", r"'\''")


def _audio_duration(ffmpeg: str, audio: Path) -> float:
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(audio)],
            capture_output=True, text=True, timeout=15,
        )
        match = re.search(
            r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or ""
        )
        if match:
            return (
                int(match.group(1)) * 3600
                + int(match.group(2)) * 60
                + float(match.group(3))
            )
    except (OSError, subprocess.SubprocessError):
        pass
    return 0.0


def download_slideshow(
    url: str,
    outdir: Path,
    cookies: str | Path | None = None,
    cancel=None,
) -> Path:
    """Compose a TikTok photo post + music into an MP4 slideshow."""
    check_cancel(cancel)
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise DownloadFailed("Video dari foto butuh ffmpeg.")
    photo = probe_photo(url, cookies=cookies)
    if photo is None:
        raise DownloadFailed(
            "Bukan post foto yang didukung, atau metadata fotonya tidak bisa dibaca."
        )
    outdir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".scrapix-slides-", dir=outdir))
    try:
        if cancel is None:
            code = download_images(url, work, cookies=cookies)
        else:
            code = download_images(url, work, cookies=cookies, cancel=cancel)
        check_cancel(cancel)
        images: list[Path] = []
        audios: list[Path] = []
        for path in sorted(work.rglob("*")):
            if not path.is_file():
                continue
            suffix = path.suffix.lower()
            if suffix in _IMAGE_EXTS:
                images.append(path)
            elif suffix in _AUDIO_EXTS:
                audios.append(path)
        if not images:
            raise DownloadFailed(
                f"Tidak ada foto yang bisa diunduh (gallery-dl kode {code})."
            )
        images.sort(key=lambda p: p.name)
        audio = audios[0] if audios else None
        total = float(photo.duration or 0)
        if total <= 0 and audio is not None:
            total = _audio_duration(ffmpeg, audio)
        if total <= 0:
            total = 3.0 * len(images)
        per = total / len(images)

        lines: list[str] = []
        for image in images:
            lines.append(f"file '{_concat_path(image)}'")
            lines.append(f"duration {per:.3f}")
        lines.append(f"file '{_concat_path(images[-1])}'")
        concat = work / "images.txt"
        concat.write_text("\n".join(lines) + "\n", encoding="utf-8")

        out_tmp = work / "slideshow.mp4"
        base_cmd = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat),
        ]
        if audio is not None:
            base_cmd += ["-i", str(audio)]
        base_cmd += [
            "-vf",
            "scale=1080:1920:force_original_aspect_ratio=decrease,"
            "pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=black,setsar=1,fps=30",
        ]
        if audio is not None:
            audio_args = ["-c:a", "aac", "-b:a", "192k", "-shortest"]
        else:
            audio_args = ["-t", f"{total:.3f}"]

        last_error = "unknown error"
        for video_args in (
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23"],
            ["-c:v", "mpeg4", "-q:v", "3"],
        ):
            try:
                out_tmp.unlink(missing_ok=True)
            except OSError:
                pass
            cmd = (
                base_cmd + video_args
                + ["-pix_fmt", "yuv420p"] + audio_args
                + ["-movflags", "+faststart", str(out_tmp)]
            )
            try:
                proc = run_process(cmd, cancel=cancel, timeout=180)
            except JobCancelled:
                raise
            except (OSError, subprocess.SubprocessError) as exc:
                last_error = str(exc)
                break
            if proc.returncode == 0 and out_tmp.is_file():
                break
            detail = (proc.stderr or "").strip().splitlines()
            last_error = detail[-1] if detail else f"kode {proc.returncode}"
        else:
            raise DownloadFailed(f"Gagal membuat video slideshow: {last_error[:300]}")
        if not out_tmp.is_file():
            raise DownloadFailed(f"Gagal membuat video slideshow: {last_error[:300]}")
        check_cancel(cancel)
        target = _unique_path(outdir, f"{_safe_filename(photo.title)}.mp4")
        shutil.move(str(out_tmp), str(target))
        return target
    finally:
        shutil.rmtree(work, ignore_errors=True)
