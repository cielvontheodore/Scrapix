from __future__ import annotations

import io
import math
import re
from typing import Any

from .cancel import JobCancelled


class PdfEditError(ValueError):
    """User-facing PDF editing/annotation error."""


MAX_ANNOTATIONS = 3000
MAX_POINTS = 1200
MAX_TEXT_LEN = 800
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
PAGE_KEY_RE = re.compile(r"^[1-9][0-9]{0,6}$")
DEFAULT_SIDECAR = {"version": 1, "annotations": {}, "page_order": None, "page_rotations": {}}


def empty_sidecar() -> dict:
    return {"version": 1, "annotations": {}, "page_order": None, "page_rotations": {}}


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    value = value.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _color(value: Any, default: str) -> str:
    text = str(value or "").strip()
    if not text:
        return default
    if not text.startswith("#"):
        text = "#" + text
    if not HEX_COLOR_RE.fullmatch(text):
        raise PdfEditError("Warna anotasi tidak valid.")
    return text.lower()


def _number(value: Any, label: str, lo: float, hi: float) -> float:
    if isinstance(value, bool):
        raise PdfEditError(f"{label} tidak valid.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise PdfEditError(f"{label} tidak valid.") from None
    if not math.isfinite(number) or not lo <= number <= hi:
        raise PdfEditError(f"{label} tidak valid.")
    return number


def _page_number(key: Any, page_count: int | None) -> int:
    text = str(key)
    if not PAGE_KEY_RE.fullmatch(text):
        raise PdfEditError("Nomor halaman anotasi tidak valid.")
    number = int(text)
    if number < 1 or (page_count is not None and number > page_count):
        raise PdfEditError("Nomor halaman anotasi di luar jangkauan.")
    return number


def normalize_annotation(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise PdfEditError("Format anotasi tidak valid.")
    kind = str(raw.get("type") or "").strip().lower()
    if kind in ("pen", "highlight"):
        points_raw = raw.get("points")
        if not isinstance(points_raw, list) or len(points_raw) < 2:
            raise PdfEditError("Coretan anotasi tidak valid.")
        if len(points_raw) > MAX_POINTS:
            raise PdfEditError("Coretan anotasi terlalu banyak.")
        points = []
        for point in points_raw:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise PdfEditError("Titik anotasi tidak valid.")
            points.append([
                _number(point[0], "Titik anotasi", 0.0, 1.0),
                _number(point[1], "Titik anotasi", 0.0, 1.0),
            ])
        default_color = "#facc15" if kind == "highlight" else "#ef4444"
        default_width = 0.035 if kind == "highlight" else 0.006
        return {
            "type": kind,
            "color": _color(raw.get("color"), default_color),
            "width": _number(raw.get("width", default_width), "Tebal anotasi", 0.001, 0.25),
            "points": points,
        }
    if kind == "text":
        text = str(raw.get("text") or "").strip()
        if not text:
            raise PdfEditError("Teks anotasi kosong.")
        if len(text) > MAX_TEXT_LEN:
            raise PdfEditError("Teks anotasi terlalu panjang.")
        return {
            "type": "text",
            "text": text,
            "x": _number(raw.get("x"), "Posisi teks", 0.0, 1.0),
            "y": _number(raw.get("y"), "Posisi teks", 0.0, 1.0),
            "size": _number(raw.get("size", 0.04), "Ukuran teks", 0.008, 0.3),
            "color": _color(raw.get("color"), "#111827"),
        }
    if kind == "replace":
        text = str(raw.get("text") or "").strip()
        if len(text) > MAX_TEXT_LEN:
            raise PdfEditError("Teks anotasi terlalu panjang.")
        x = _number(raw.get("x"), "Posisi teks", 0.0, 1.0)
        y = _number(raw.get("y"), "Posisi teks", 0.0, 1.0)
        w = _number(raw.get("w"), "Lebar kotak teks", 0.001, 1.0)
        h = _number(raw.get("h"), "Tinggi kotak teks", 0.001, 1.0)
        if x + w > 1.05 or y + h > 1.05:
            raise PdfEditError("Kotak teks berada di luar halaman.")
        bold = raw.get("bold", False)
        italic = raw.get("italic", False)
        strike = raw.get("strike", False)
        if not isinstance(bold, bool) or not isinstance(italic, bool) or not isinstance(strike, bool):
            raise PdfEditError("Gaya teks tidak valid.")
        highlight_raw = raw.get("highlight")
        if highlight_raw is None or str(highlight_raw).strip() == "":
            highlight = None
        else:
            highlight = _color(highlight_raw, "#facc15")
        font_raw = raw.get("font")
        font = str(font_raw or "").strip().lower()
        font_aliases = {
            "arial": "helvetica",
            "times new roman": "times",
            "courier new": "courier",
        }
        if not font:
            font = "helvetica"
        font = font_aliases.get(font, font)
        if font not in ("helvetica", "times", "courier"):
            raise PdfEditError("Font teks tidak didukung.")
        return {
            "type": "replace",
            "x": x,
            "y": y,
            "w": w,
            "h": h,
            "text": text,
            "size": _number(raw.get("size", 0.04), "Ukuran teks", 0.005, 0.3),
            "color": _color(raw.get("color"), "#111827"),
            "bg": _color(raw.get("bg"), "#ffffff"),
            "bold": bold,
            "italic": italic,
            "strike": strike,
            "highlight": highlight,
            "font": font,
        }
    raise PdfEditError("Jenis anotasi tidak dikenal.")


def normalize_sidecar(data: Any, page_count: int | None = None) -> dict:
    if data is None:
        return empty_sidecar()
    if not isinstance(data, dict):
        raise PdfEditError("Data edit PDF tidak valid.")
    annotations_in = data.get("annotations")
    if annotations_in is None:
        annotations_in = {}
    if not isinstance(annotations_in, dict):
        raise PdfEditError("Data anotasi tidak valid.")
    annotations: dict[str, list[dict]] = {}
    total = 0
    for key, items in annotations_in.items():
        page_num = _page_number(key, page_count)
        if not isinstance(items, list):
            raise PdfEditError("Daftar anotasi tidak valid.")
        cleaned: list[dict] = []
        for raw in items:
            cleaned.append(normalize_annotation(raw))
            total += 1
            if total > MAX_ANNOTATIONS:
                raise PdfEditError("Terlalu banyak anotasi.")
        if cleaned:
            annotations[str(page_num)] = cleaned

    order_in = data.get("page_order")
    page_order: list[int] | None = None
    if order_in is not None:
        if not isinstance(order_in, list) or not order_in:
            raise PdfEditError("Urutan halaman tidak valid.")
        if len(order_in) > 5000:
            raise PdfEditError("Urutan halaman terlalu panjang.")
        page_order = []
        for raw in order_in:
            if isinstance(raw, bool):
                raise PdfEditError("Urutan halaman tidak valid.")
            try:
                number = int(raw)
            except (TypeError, ValueError):
                raise PdfEditError("Urutan halaman tidak valid.") from None
            if number < 1 or (page_count is not None and number > page_count):
                raise PdfEditError("Urutan halaman di luar jangkauan.")
            page_order.append(number)

    rotations_in = data.get("page_rotations")
    if rotations_in is None:
        rotations_in = {}
    if not isinstance(rotations_in, dict):
        raise PdfEditError("Rotasi halaman tidak valid.")
    rotations: dict[str, int] = {}
    for key, value in rotations_in.items():
        page_num = _page_number(key, page_count)
        if isinstance(value, bool):
            raise PdfEditError("Rotasi halaman tidak valid.")
        try:
            angle = int(value) % 360
        except (TypeError, ValueError):
            raise PdfEditError("Rotasi halaman tidak valid.") from None
        if angle not in (0, 90, 180, 270):
            raise PdfEditError("Rotasi halaman tidak valid.")
        if angle:
            rotations[str(page_num)] = angle
    return {
        "version": 1,
        "annotations": annotations,
        "page_order": page_order,
        "page_rotations": rotations,
    }


def sidecar_has_edits(data: Any) -> bool:
    if not isinstance(data, dict):
        return False
    if data.get("annotations"):
        return True
    if data.get("page_rotations"):
        return True
    order = data.get("page_order")
    if isinstance(order, list) and order:
        if order != list(range(1, len(order) + 1)):
            return True
    return False


def _overlay_pdf(annotations: list[dict], width: float, height: float) -> bytes | None:
    if not annotations:
        return None
    from fpdf import FPDF
    from fpdf.drawing import DeviceRGB, PaintedPath

    pdf = FPDF(unit="pt", format=(width, height))
    pdf.set_auto_page_break(False)
    pdf.set_margins(0, 0, 0)
    pdf.add_page()
    replaces = [a for a in annotations if a["type"] == "replace"]
    strokes = [a for a in annotations if a["type"] in ("pen", "highlight")]
    texts = [a for a in annotations if a["type"] == "text"]
    font_families = {"helvetica": "Helvetica", "times": "Times", "courier": "Courier"}
    for ann in replaces:
        br, bg, bb = _hex_to_rgb(ann["bg"])
        pdf.set_fill_color(br, bg, bb)
        pdf.rect(ann["x"] * width, ann["y"] * height, ann["w"] * width, ann["h"] * height, style="F")
        if ann["text"]:
            r, g, b = _hex_to_rgb(ann["color"])
            font_size = max(4.0, ann["size"] * width)
            style = ("B" if ann["bold"] else "") + ("I" if ann["italic"] else "")
            font_family = font_families.get(ann.get("font", "helvetica"), "Helvetica")
            pdf.set_font(font_family, style=style, size=font_size)
            pdf.set_text_color(r, g, b)
            safe = ann["text"].encode("latin-1", "replace").decode("latin-1")
            x = ann["x"] * width + 1.0
            y = ann["y"] * height
            for index, line in enumerate(safe.splitlines() or [safe]):
                baseline_y = y + font_size * 0.82 + index * font_size * 1.2
                if ann.get("highlight") is not None:
                    hr, hg, hb = _hex_to_rgb(ann["highlight"])
                    line_width = float(pdf.get_string_width(line))
                    pdf.set_fill_color(hr, hg, hb)
                    pdf.rect(
                        x - 0.5,
                        baseline_y - font_size * 0.82,
                        line_width + 2.0,
                        font_size * 1.07,
                        style="F",
                    )
                pdf.text(x, baseline_y, line)
                if ann.get("strike"):
                    pdf.set_draw_color(r, g, b)
                    pdf.set_line_width(max(0.4, font_size * 0.06))
                    y_strike = baseline_y - font_size * 0.3
                    line_width = pdf.get_string_width(line)
                    pdf.line(x, y_strike, x + line_width, y_strike)
    if strokes:
        with pdf.drawing_context() as ctx:
            for ann in strokes:
                points = ann["points"]
                path = PaintedPath(points[0][0] * width, points[0][1] * height)
                for px, py in points[1:]:
                    path.line_to(px * width, py * height)
                r, g, b = _hex_to_rgb(ann["color"])
                alpha = 0.32 if ann["type"] == "highlight" else 0.95
                path.style.stroke_color = DeviceRGB(r / 255, g / 255, b / 255, a=alpha)
                path.style.stroke_width = max(0.5, ann["width"] * width)
                path.style.fill_color = None
                ctx.add_item(path)
    for ann in texts:
        r, g, b = _hex_to_rgb(ann["color"])
        font_size = max(4.0, ann["size"] * width)
        pdf.set_font("Helvetica", size=font_size)
        pdf.set_text_color(r, g, b)
        safe = ann["text"].encode("latin-1", "replace").decode("latin-1")
        x = ann["x"] * width
        y = ann["y"] * height
        for index, line in enumerate(safe.splitlines() or [safe]):
            pdf.text(x, y + font_size * (0.85 + index * 1.2), line)
    data = bytes(pdf.output())
    return data or None


def flatten_pdf(
    original: bytes,
    sidecar: Any = None,
    *,
    cancel=None,
) -> bytes:
    """Apply annotations + page order/rotations and return a new PDF byte string."""
    from pypdf import PdfReader, PdfWriter

    if not isinstance(original, (bytes, bytearray)) or not original:
        raise PdfEditError("File PDF tidak valid.")
    try:
        reader = PdfReader(io.BytesIO(bytes(original)))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                raise PdfEditError("PDF terenkripsi belum bisa diedit.") from None
        page_count = len(reader.pages)
    except PdfEditError:
        raise
    except Exception as exc:
        raise PdfEditError("PDF tidak bisa dibaca untuk diedit.") from exc
    if page_count < 1:
        raise PdfEditError("PDF tidak memiliki halaman.")

    if cancel:
        if cancel():
            raise JobCancelled()
    normalized = normalize_sidecar(sidecar, page_count=page_count)
    annotations = normalized["annotations"]
    order = normalized["page_order"] or list(range(1, page_count + 1))
    rotations = normalized["page_rotations"]

    if not annotations and not rotations and order == list(range(1, page_count + 1)):
        return bytes(original)

    overlay_cache: dict[str, bytes | None] = {}
    try:
        writer = PdfWriter()
        for src in order:
            if cancel:
                if cancel():
                    raise JobCancelled()
            source_page = reader.pages[src - 1]
            writer.add_page(source_page)
            page = writer.pages[-1]
            key = str(src)
            if key not in overlay_cache:
                overlay_cache[key] = _overlay_pdf(
                    annotations.get(key) or [],
                    float(page.mediabox.width),
                    float(page.mediabox.height),
                )
            overlay = overlay_cache[key]
            if overlay:
                overlay_reader = PdfReader(io.BytesIO(overlay))
                page.merge_page(overlay_reader.pages[0], over=True)
            extra = rotations.get(key, 0)
            if extra:
                page.rotation = (page.rotation + extra) % 360
        try:
            if reader.metadata:
                writer.add_metadata(reader.metadata)
        except Exception:
            pass
        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except JobCancelled:
        raise
    except PdfEditError:
        raise
    except Exception as exc:
        raise PdfEditError(f"Gagal menyimpan PDF hasil edit: {exc}") from exc
