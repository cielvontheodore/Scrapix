from __future__ import annotations

import io
import re
from pathlib import Path

import requests
from PIL import Image
from pypdf import PdfReader, PdfWriter

from . import comic as comic_mod
from .cancel import JobCancelled, check_cancel

MAX_PAGE_BYTES = 40 * 1024 * 1024


class ComicDownloadError(Exception):
    """User-facing comic PDF download failure."""


def safe_pdf_name(title: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", title or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        cleaned = "Komik"
    if len(cleaned) > 140:
        cleaned = cleaned[:137].rstrip(" .") + "..."
    return cleaned + ".pdf"


def _flatten_for_pdf(im: Image.Image) -> Image.Image:
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im.copy()


def _page_pdf_bytes(im: Image.Image) -> bytes:
    buf = io.BytesIO()
    im.save(buf, format="PDF", resolution=150.0)
    return buf.getvalue()


def download_chapter_pdf(
    provider,
    chapter_id: str,
    outdir: Path,
    filename: str,
    *,
    cancel=None,
    on_progress=None,
) -> Path:
    """Download a chapter's images through its provider and assemble one PDF."""
    check_cancel(cancel)
    try:
        data = provider.chapter_pages(chapter_id)
    except comic_mod.ComicError:
        raise
    urls = [
        url for url in (data.get("pages") or [])
        if isinstance(url, str) and url.startswith(("http://", "https://"))
    ]
    if not urls:
        raise comic_mod.ComicError("Chapter tidak punya halaman.")
    headers = {"User-Agent": comic_mod.UA, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
    headers.update(data.get("headers") or {})
    outdir.mkdir(parents=True, exist_ok=True)
    target = outdir / filename
    writer = PdfWriter()
    total = len(urls)
    if on_progress:
        on_progress(0, total)

    try:
        for index, url in enumerate(urls, 1):
            check_cancel(cancel)
            try:
                resp = requests.get(
                    url, headers=headers, stream=True, timeout=(10, 30)
                )
            except requests.RequestException as exc:
                raise ComicDownloadError(
                    f"Gagal mengunduh halaman {index}: {str(exc)[:160]}"
                ) from exc
            try:
                if resp.status_code >= 400:
                    raise ComicDownloadError(
                        f"Gagal mengunduh halaman {index}: HTTP {resp.status_code}"
                    )
                chunks: list[bytes] = []
                size = 0
                for chunk in resp.iter_content(chunk_size=65536):
                    check_cancel(cancel)
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > MAX_PAGE_BYTES:
                        raise ComicDownloadError(
                            f"Gambar halaman {index} terlalu besar (maks 40 MB)."
                        )
                    chunks.append(chunk)
                raw = b"".join(chunks)
            except JobCancelled:
                raise
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            if not raw:
                raise ComicDownloadError(f"Halaman {index} kosong.")
            check_cancel(cancel)
            try:
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    flat = _flatten_for_pdf(im)
                    try:
                        page_pdf = _page_pdf_bytes(flat)
                    finally:
                        flat.close()
                page_reader = PdfReader(io.BytesIO(page_pdf))
                if not page_reader.pages:
                    raise ValueError("PDF halaman kosong")
                writer.add_page(page_reader.pages[0])
            except ComicDownloadError:
                raise
            except Exception as exc:
                raise ComicDownloadError(
                    f"Gambar halaman {index} tidak bisa diproses."
                ) from exc
            if on_progress:
                on_progress(index, total)
            check_cancel(cancel)

        check_cancel(cancel)
        with target.open("wb") as handle:
            writer.write(handle)
        return target
    except JobCancelled:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        try:
            writer.close()
        except Exception:
            pass
