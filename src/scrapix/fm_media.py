from __future__ import annotations

import hashlib
import os
import subprocess
import uuid
from pathlib import Path

from . import downloader as dl

IMAGE_EXTS = {"jpg", "jpeg", "png", "webp", "gif", "bmp", "heic", "heif", "avif"}
VIDEO_EXTS = {"mp4", "webm", "mkv", "mov", "avi", "m4v", "3gp"}
THUMB_MIN = 128
THUMB_MAX = 2560


class MediaError(ValueError):
    """Thumbnail/poster generation failed."""


def _cache_key(src: Path, width: int) -> str:
    st = src.stat()
    raw = f"{src}|{st.st_mtime_ns}|{st.st_size}|{width}".encode("utf-8", "surrogateescape")
    return hashlib.sha1(raw).hexdigest()


def _image_thumbnail(src: Path, tmp: Path, width: int) -> None:
    from PIL import Image, ImageOps

    with Image.open(src) as opened:
        try:
            opened.seek(0)
        except Exception:
            pass
        try:
            opened.draft("RGB", (width, width))
        except Exception:
            pass
        image = ImageOps.exif_transpose(opened)
        if image.mode in ("RGBA", "LA", "P"):
            rgba = image.convert("RGBA")
            background = Image.new("RGB", rgba.size, (255, 255, 255))
            background.paste(rgba, mask=rgba.getchannel("A"))
            image = background
        elif image.mode != "RGB":
            image = image.convert("RGB")
        image.thumbnail((width, width), Image.Resampling.LANCZOS)
        image.save(tmp, "JPEG", quality=82, optimize=True)


def _video_poster(src: Path, tmp: Path, width: int) -> None:
    ffmpeg = dl.ffmpeg_path()
    if not ffmpeg:
        raise MediaError("FFmpeg tidak tersedia untuk poster video.")
    last_err = ""
    for seek in ("1", "0"):
        target = tmp.with_name(tmp.name + f".{seek}.jpg")
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            seek,
            "-i",
            str(src),
            "-frames:v",
            "1",
            "-vf",
            f"scale='min({width},iw)':-2",
            "-q:v",
            "4",
            "-y",
            str(target),
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=25, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            last_err = str(exc)
            continue
        try:
            if proc.returncode == 0 and target.is_file() and target.stat().st_size > 0:
                os.replace(target, tmp)
                return
            last_err = (proc.stderr or "").strip()[-300:]
        finally:
            try:
                target.unlink()
            except OSError:
                pass
    raise MediaError(last_err or "Gagal membuat poster video.")


def get_thumbnail(src: Path, cache_dir: Path, width: int = 1600) -> Path:
    if not src.is_file():
        raise MediaError("File tidak ditemukan.")
    try:
        width = int(width)
    except (TypeError, ValueError):
        width = 1600
    width = max(THUMB_MIN, min(width, THUMB_MAX))
    ext = src.suffix.lstrip(".").lower()
    if ext in IMAGE_EXTS:
        kind = "image"
    elif ext in VIDEO_EXTS:
        kind = "video"
    else:
        raise MediaError("Preview belum didukung untuk tipe ini.")
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        dest = cache_dir / (_cache_key(src, width) + ".jpg")
    except OSError as exc:
        raise MediaError("Cache thumbnail tidak bisa dibuat.") from exc
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    tmp = cache_dir / f".{dest.stem}.{uuid.uuid4().hex}.jpg"
    try:
        if kind == "image":
            try:
                _image_thumbnail(src, tmp, width)
            except MediaError:
                raise
            except Exception as exc:
                raise MediaError("Gagal membuat thumbnail gambar.") from exc
        else:
            _video_poster(src, tmp, width)
        if not tmp.is_file() or tmp.stat().st_size <= 0:
            raise MediaError("Thumbnail kosong.")
        os.replace(tmp, dest)
        return dest
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass
