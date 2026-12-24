from __future__ import annotations

import io
import re
import subprocess
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from .cancel import JobCancelled, check_cancel, run_process
from .downloader import audio_output_codec, ffmpeg_path

IMAGE_EXTS = ("jpg", "jpeg", "png", "webp", "bmp", "gif")
AUDIO_EXTS = ("mp3", "m4a", "aac", "wav", "ogg", "flac", "opus")
VIDEO_EXTS = ("mp4", "mov", "mkv", "webm", "avi", "m4v", "3gp", "ts")

OPERATIONS: tuple[dict, ...] = (
    {
        "id": "image_jpg", "label": "Gambar → JPG", "input": IMAGE_EXTS,
        "output": "jpg", "multiple": False, "min_files": 1, "multi_output": False,
    },
    {
        "id": "image_png", "label": "Gambar → PNG", "input": IMAGE_EXTS,
        "output": "png", "multiple": False, "min_files": 1, "multi_output": False,
    },
    {
        "id": "image_webp", "label": "Gambar → WEBP", "input": IMAGE_EXTS,
        "output": "webp", "multiple": False, "min_files": 1, "multi_output": False,
    },
    {
        "id": "image_pdf", "label": "Gambar → PDF", "input": IMAGE_EXTS,
        "output": "pdf", "multiple": True, "min_files": 1,
        "note": "Satu atau beberapa gambar digabung jadi satu PDF.",
    },
    {
        "id": "audio_mp3", "label": "Audio / Video → MP3",
        "input": AUDIO_EXTS + VIDEO_EXTS, "output": "mp3",
        "multiple": False, "min_files": 1,
    },
    {
        "id": "audio_m4a", "label": "Audio / Video → M4A (AAC)",
        "input": AUDIO_EXTS + VIDEO_EXTS, "output": "m4a",
        "multiple": False, "min_files": 1,
    },
    {
        "id": "audio_wav", "label": "Audio / Video → WAV",
        "input": AUDIO_EXTS + VIDEO_EXTS, "output": "wav",
        "multiple": False, "min_files": 1,
    },
    {
        "id": "audio_flac", "label": "Audio / Video → FLAC",
        "input": AUDIO_EXTS + VIDEO_EXTS, "output": "flac",
        "multiple": False, "min_files": 1,
    },
    {
        "id": "video_mp4", "label": "Video → MP4 (MPEG-4)",
        "input": VIDEO_EXTS, "output": "mp4", "multiple": False, "min_files": 1,
    },
    {
        "id": "video_gif", "label": "Video → GIF", "input": VIDEO_EXTS,
        "output": "gif", "multiple": False, "min_files": 1,
    },
    {
        "id": "pdf_merge", "label": "Gabung PDF (merge)", "input": ("pdf",),
        "output": "pdf", "multiple": True, "min_files": 2,
        "note": "Pilih 2 file PDF atau lebih; urutan sesuai pilihan.",
    },
    {
        "id": "pdf_split", "label": "Pisah PDF per halaman", "input": ("pdf",),
        "output": "pdf", "multiple": False, "min_files": 1, "multi_output": True,
    },
    {
        "id": "pdf_rotate", "label": "Putar PDF 90°", "input": ("pdf",),
        "output": "pdf", "multiple": False, "min_files": 1,
    },
    {
        "id": "pdf_to_txt", "label": "PDF → TXT", "input": ("pdf",),
        "output": "txt", "multiple": False, "min_files": 1,
    },
    {
        "id": "pdf_to_docx", "label": "PDF → DOCX (teks dasar)", "input": ("pdf",),
        "output": "docx", "multiple": False, "min_files": 1,
        "note": "Best-effort: teks per halaman; layout/gambar tidak dipindah. "
                "PDF hasil scan butuh OCR (belum didukung).",
    },
    {
        "id": "docx_to_pdf", "label": "DOCX → PDF (sederhana)", "input": ("docx",),
        "output": "pdf", "multiple": False, "min_files": 1,
        "note": "Best-effort: paragraf, bold/italic, ukuran font, gambar dasar; "
                "tabel/layout kompleks disederhanakan.",
    },
)

_OPS = {op["id"]: op for op in OPERATIONS}


class ConversionError(Exception):
    """User-facing conversion failure."""


def public_operations() -> list[dict]:
    return [
        {
            "id": op["id"],
            "label": op["label"],
            "input": list(op["input"]),
            "output": op["output"],
            "multiple": bool(op.get("multiple", False)),
            "min_files": int(op.get("min_files", 1)),
            "multi_output": bool(op.get("multi_output", False)),
            "note": op.get("note", ""),
        }
        for op in OPERATIONS
    ]


def _ext(path: Path) -> str:
    return path.suffix.lower().lstrip(".")


def _unique_path(dest_dir: Path, filename: str) -> Path:
    target = dest_dir / filename
    stem, suffix = target.stem, target.suffix
    n = 1
    while target.exists():
        target = dest_dir / f"{stem} ({n}){suffix}"
        n += 1
    return target


def _stem(path: Path) -> str:
    return re.sub(r"[^\w.\-() ]+", "_", path.stem).strip() or "file"


def _flatten_image(im):
    from PIL import Image

    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    if im.mode != "RGB":
        return im.convert("RGB")
    return im


def _convert_image(op_id: str, files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    from PIL import Image

    check_cancel(cancel)
    src = files[0]
    suffix = op_id.split("_", 1)[1]
    target = _unique_path(outdir, f"{_stem(src)}.{suffix}")
    try:
        with Image.open(src) as im:
            im.load()
            if suffix == "jpg":
                _flatten_image(im).save(target, format="JPEG", quality=90, optimize=True)
            elif suffix == "png":
                out = im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im
                out.save(target, format="PNG", optimize=True)
            else:
                out = im.convert("RGBA") if im.mode in ("P", "LA", "RGBA") else im.convert("RGB")
                out.save(target, format="WEBP", quality=90, method=4)
    except JobCancelled:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:
        raise ConversionError(f"Gagal konversi gambar: {exc}") from exc
    check_cancel(cancel)
    return [target]


def _images_to_pdf(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    from PIL import Image

    images = []
    try:
        for path in files:
            check_cancel(cancel)
            im = Image.open(path)
            im.load()
            images.append(_flatten_image(im))
        target = _unique_path(outdir, f"{_stem(files[0])}.pdf")
        check_cancel(cancel)
        images[0].save(
            target, format="PDF", resolution=150.0,
            save_all=len(images) > 1, append_images=images[1:],
        )
        return [target]
    except JobCancelled:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:
        raise ConversionError(f"Gagal membuat PDF dari gambar: {exc}") from exc
    finally:
        for im in images:
            try:
                im.close()
            except Exception:
                pass


def _run_ffmpeg(args: list[str], cancel=None) -> None:
    ffmpeg = ffmpeg_path()
    if not ffmpeg:
        raise ConversionError("FFmpeg tidak tersedia (desktop: install ffmpeg di PATH).")
    check_cancel(cancel)
    try:
        proc = run_process(
            [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", *args],
            cancel=cancel,
            timeout=300,
        )
    except JobCancelled:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        raise ConversionError(f"FFmpeg gagal dijalankan: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        message = detail[-1] if detail else f"kode {proc.returncode}"
        raise ConversionError(f"FFmpeg gagal: {message[:260]}")


def _ffmpeg_convert(op_id: str, src: Path, outdir: Path, cancel=None) -> list[Path]:
    suffix = op_id.split("_", 1)[1]
    audio_fallback_m4a = op_id == "audio_mp3" and audio_output_codec() == "m4a"
    if audio_fallback_m4a:
        suffix = "m4a"
    target = _unique_path(outdir, f"{_stem(src)}.{suffix}")
    if op_id == "audio_mp3":
        if audio_fallback_m4a:
            args = ["-i", str(src), "-vn", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", str(target)]
        else:
            args = ["-i", str(src), "-vn", "-c:a", "libmp3lame", "-q:a", "2", str(target)]
    elif op_id == "audio_m4a":
        args = ["-i", str(src), "-vn", "-c:a", "aac", "-b:a", "192k",
                "-movflags", "+faststart", str(target)]
    elif op_id == "audio_wav":
        args = ["-i", str(src), "-vn", "-c:a", "pcm_s16le", str(target)]
    elif op_id == "audio_flac":
        args = ["-i", str(src), "-vn", "-c:a", "flac", str(target)]
    elif op_id == "video_mp4":
        args = [
            "-i", str(src), "-c:v", "mpeg4", "-q:v", "3",
            "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(target),
        ]
    elif op_id == "video_gif":
        args = [
            "-i", str(src), "-an", "-vf",
            "fps=12,scale=480:-1:flags=lanczos,split[s0][s1];"
            "[s0]palettegen[p];[s1][p]paletteuse",
            "-loop", "0", str(target),
        ]
    else:
        raise ConversionError("Operasi media tidak dikenal.")
    try:
        _run_ffmpeg(args, cancel=cancel)
        check_cancel(cancel)
    except JobCancelled:
        try:
            target.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    if not target.is_file():
        raise ConversionError("FFmpeg selesai tetapi file hasil tidak ditemukan.")
    return [target]


def _pdf_reader(path: Path):
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise ConversionError(f"Gagal membaca PDF: {exc}") from exc
    if len(reader.pages) == 0:
        raise ConversionError("PDF tidak memiliki halaman.")
    return reader


def _pdf_merge(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    from pypdf import PdfWriter

    writer = PdfWriter()
    for path in files:
        check_cancel(cancel)
        reader = _pdf_reader(path)
        for page in reader.pages:
            check_cancel(cancel)
            writer.add_page(page)
    target = _unique_path(outdir, "merge.pdf")
    try:
        with target.open("wb") as fh:
            writer.write(fh)
    except Exception as exc:
        raise ConversionError(f"Gagal menulis PDF merge: {exc}") from exc
    finally:
        writer.close()
    return [target]


def _pdf_split(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    from pypdf import PdfWriter

    src = files[0]
    reader = _pdf_reader(src)
    outputs: list[Path] = []
    for idx, page in enumerate(reader.pages, 1):
        check_cancel(cancel)
        writer = PdfWriter()
        writer.add_page(page)
        target = _unique_path(outdir, f"{_stem(src)}-hal-{idx}.pdf")
        try:
            with target.open("wb") as fh:
                writer.write(fh)
        except Exception as exc:
            raise ConversionError(f"Gagal menulis PDF halaman {idx}: {exc}") from exc
        finally:
            writer.close()
        outputs.append(target)
    return outputs


def _pdf_rotate(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    from pypdf import PdfWriter

    check_cancel(cancel)
    src = files[0]
    reader = _pdf_reader(src)
    writer = PdfWriter()
    for page in reader.pages:
        page.rotate(90)
        writer.add_page(page)
    target = _unique_path(outdir, f"{_stem(src)}-rotate.pdf")
    try:
        with target.open("wb") as fh:
            writer.write(fh)
    except Exception as exc:
        raise ConversionError(f"Gagal menulis PDF: {exc}") from exc
    finally:
        writer.close()
    return [target]


def _pdf_texts(files: list[Path], cancel=None) -> list[str]:
    reader = _pdf_reader(files[0])
    texts: list[str] = []
    for page in reader.pages:
        check_cancel(cancel)
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        texts.append(text.strip())
    if not any(texts):
        raise ConversionError(
            "PDF tidak berisi teks yang bisa diambil (mungkin hasil scan). OCR belum didukung."
        )
    return texts


def _pdf_to_txt(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    texts = _pdf_texts(files, cancel=cancel)
    target = _unique_path(outdir, f"{_stem(files[0])}.txt")
    target.write_text(
        "\n\n".join(f"--- Halaman {i} ---\n{text}" for i, text in enumerate(texts, 1)) + "\n",
        encoding="utf-8",
    )
    return [target]


_DOC_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def _pdf_to_docx(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    texts = _pdf_texts(files, cancel=cancel)
    paragraphs: list[str] = []
    for page_idx, text in enumerate(texts, 1):
        for line in text.splitlines():
            t = line.rstrip()
            if t:
                paragraphs.append(
                    '<w:p><w:r><w:t xml:space="preserve">'
                    + xml_escape(t) + "</w:t></w:r></w:p>"
                )
        if page_idx < len(texts):
            paragraphs.append('<w:p><w:r><w:br w:type="page"/></w:r></w:p>')
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_DOC_NS}"><w:body>'
        + "".join(paragraphs)
        + '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>'
        "</w:body></w:document>"
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/></Relationships>'
    )
    doc_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>'
    )
    target = _unique_path(outdir, f"{_stem(files[0])}.docx")
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", rels)
            zf.writestr("word/document.xml", document)
            zf.writestr("word/_rels/document.xml.rels", doc_rels)
    except Exception as exc:
        raise ConversionError(f"Gagal membuat DOCX: {exc}") from exc
    return [target]


def _docx_blocks(docx_path: Path) -> tuple[list[dict], dict[str, bytes]]:
    """Read basic paragraphs/tables/images from a DOCX (stdlib only)."""
    W = f"{{{_DOC_NS}}}"
    A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
    try:
        with zipfile.ZipFile(docx_path) as zf:
            names = set(zf.namelist())
            if "word/document.xml" not in names:
                raise ConversionError("File DOCX tidak valid (document.xml tidak ada).")
            root = ET.fromstring(zf.read("word/document.xml"))
            rels: dict[str, str] = {}
            rel_name = "word/_rels/document.xml.rels"
            if rel_name in names:
                rel_root = ET.fromstring(zf.read(rel_name))
                for rel in rel_root:
                    rid = rel.get("Id")
                    target = rel.get("Target")
                    if rid and target:
                        rels[rid] = target
            media: dict[str, bytes] = {}
            for name in names:
                if name.startswith("word/media/"):
                    media[name[len("word/media/"):]] = zf.read(name)
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"Gagal membaca DOCX: {exc}") from exc

    body = root.find(f"{W}body")
    if body is None:
        raise ConversionError("File DOCX kosong.")

    blocks: list[dict] = []

    def paragraph_info(p) -> dict:
        text_parts: list[str] = []
        bold = False
        italic = False
        size = None
        for run in p.findall(f".//{W}r"):
            rpr = run.find(f"{W}rPr")
            if rpr is not None:
                if rpr.find(f"{W}b") is not None:
                    bold = True
                if rpr.find(f"{W}i") is not None:
                    italic = True
                sz = rpr.find(f"{W}sz")
                if sz is not None:
                    try:
                        size = max(size or 0, int(sz.get(f"{W}val", "22")) / 2.0)
                    except ValueError:
                        pass
            for node in run:
                tag = node.tag
                if tag == f"{W}t":
                    text_parts.append(node.text or "")
                elif tag == f"{W}br":
                    text_parts.append("\n")
                elif tag == f"{W}tab":
                    text_parts.append("\t")
        align = "L"
        ppr = p.find(f"{W}pPr")
        if ppr is not None:
            jc = ppr.find(f"{W}jc")
            if jc is not None:
                val = jc.get(f"{W}val", "")
                align = {"center": "C", "right": "R", "both": "J", "justify": "J"}.get(val, "L")
            style = ppr.find(f"{W}pStyle")
            if style is not None:
                val = (style.get(f"{W}val") or "").lower()
                heading = re.search(r"heading\s*(\d)", val)
                if heading:
                    level = int(heading.group(1))
                    bold = True
                    size = max(size or 0, max(12, 26 - level * 2))
        images: list[bytes] = []
        for blip in p.findall(f".//{A}blip"):
            rid = blip.get(f"{R}embed")
            if not rid:
                continue
            target = rels.get(rid, "")
            if target.startswith("/"):
                media_path = target.lstrip("/")
                if media_path.startswith("word/"):
                    media_path = media_path[len("word/"):]
            else:
                media_path = target.replace("../", "")
                if media_path.startswith("media/"):
                    media_path = media_path[len("media/"):]
            if media_path in media:
                images.append(media[media_path])
        return {
            "text": "".join(text_parts), "bold": bold, "italic": italic,
            "size": size or 11.0, "align": align, "images": images,
        }

    for child in body:
        if child.tag == f"{W}p":
            info = paragraph_info(child)
            if info["text"].strip() or info["images"]:
                blocks.append(info)
        elif child.tag == f"{W}tbl":
            rows = []
            for tr in child.findall(f"{W}tr"):
                cells = []
                for tc in tr.findall(f"{W}tc"):
                    cell_text = " ".join(
                        "".join(t.text or "" for t in p.findall(f".//{W}t"))
                        for p in tc.findall(f"{W}p")
                    ).strip()
                    cells.append(cell_text)
                if any(cells):
                    rows.append(" | ".join(cells))
            if rows:
                blocks.append({
                    "text": "\n".join(rows), "bold": False, "italic": False,
                    "size": 10.0, "align": "L", "images": [],
                })
    return blocks, media


def _docx_to_pdf(files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    try:
        from fpdf import FPDF
    except Exception as exc:
        raise ConversionError(f"Library PDF tidak tersedia: {exc}") from exc

    blocks, _ = _docx_blocks(files[0])
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(15, 15, 15)
    pdf.add_page()
    usable_width = pdf.w - pdf.l_margin - pdf.r_margin
    for block in blocks:
        text = (block["text"] or "").replace("\r", "")
        size = float(block.get("size") or 11.0)
        # Core PDF fonts only cover Latin-1; make sure we never crash on emoji.
        safe = text.encode("latin-1", "replace").decode("latin-1")
        style = ("B" if block["bold"] else "") + ("I" if block["italic"] else "")
        try:
            pdf.set_font("helvetica", style, size=min(size, 28))
        except Exception:
            pdf.set_font("helvetica", "", size=11)
        for image in block.get("images") or []:
            try:
                data = io.BytesIO(image)
                pdf.image(data, w=min(usable_width, 160))
                pdf.ln(2)
            except Exception:
                continue
        if safe.strip():
            pdf.multi_cell(0, max(5.0, size * 0.55), safe, align=block.get("align", "L"))
            pdf.ln(1.2)
    target = _unique_path(outdir, f"{_stem(files[0])}.pdf")
    try:
        pdf.output(str(target))
    except Exception as exc:
        raise ConversionError(f"Gagal menulis PDF: {exc}") from exc
    return [target]


def convert(op_id: str, files: list[Path], outdir: Path, cancel=None) -> list[Path]:
    check_cancel(cancel)
    op = _OPS.get(op_id)
    if op is None:
        raise ConversionError("Operasi konversi tidak dikenal.")
    if not files:
        raise ConversionError("Tidak ada file yang dipilih.")
    if len(files) < int(op.get("min_files", 1)):
        raise ConversionError(f"Operasi ini butuh minimal {op.get('min_files', 1)} file.")
    if not op.get("multiple", False) and len(files) > 1:
        raise ConversionError("Operasi ini hanya menerima satu file.")
    allowed = set(op["input"])
    for path in files:
        if _ext(path) not in allowed:
            raise ConversionError(
                f"Tipe file .{_ext(path)} tidak didukung untuk {op['label']}."
            )
    outdir.mkdir(parents=True, exist_ok=True)
    try:
        if op_id in ("image_jpg", "image_png", "image_webp"):
            result = _convert_image(op_id, files, outdir, cancel=cancel)
        elif op_id == "image_pdf":
            result = _images_to_pdf(files, outdir, cancel=cancel)
        elif op_id.startswith(("audio_", "video_")):
            result = _ffmpeg_convert(op_id, files[0], outdir, cancel=cancel)
        elif op_id == "pdf_merge":
            result = _pdf_merge(files, outdir, cancel=cancel)
        elif op_id == "pdf_split":
            result = _pdf_split(files, outdir, cancel=cancel)
        elif op_id == "pdf_rotate":
            result = _pdf_rotate(files, outdir, cancel=cancel)
        elif op_id == "pdf_to_txt":
            result = _pdf_to_txt(files, outdir, cancel=cancel)
        elif op_id == "pdf_to_docx":
            result = _pdf_to_docx(files, outdir, cancel=cancel)
        elif op_id == "docx_to_pdf":
            result = _docx_to_pdf(files, outdir, cancel=cancel)
        else:
            raise ConversionError("Operasi konversi tidak dikenal.")
        check_cancel(cancel)
        return result
    except (ConversionError, JobCancelled):
        raise
    except Exception as exc:
        raise ConversionError(f"Gagal konversi: {exc}") from exc
    raise ConversionError("Operasi konversi tidak dikenal.")
