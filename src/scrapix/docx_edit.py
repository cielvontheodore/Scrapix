from __future__ import annotations

import copy
import io
import re
import zipfile
from typing import Any
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
XML_NS = "http://www.w3.org/XML/1998/namespace"
MAX_DOCX_BYTES = 200 * 1024 * 1024
MAX_ZIP_ENTRIES = 5000
MAX_UNCOMPRESSED = 300 * 1024 * 1024
MAX_BLOCKS = 5000
MAX_RUNS = 1500
MAX_TABLE_ROWS = 300
MAX_TABLE_CELLS = 80
MAX_TEXT_TOTAL = 1_000_000
COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
HEX6_RE = re.compile(r"^[0-9a-fA-F]{6}$")
CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_FONT_LEN = 80
HIGHLIGHT_COLORS = {
    "yellow": "#ffff00",
    "green": "#00ff00",
    "cyan": "#00ffff",
    "magenta": "#ff00ff",
    "blue": "#0000ff",
    "red": "#ff0000",
    "darkBlue": "#00008b",
    "darkRed": "#8b0000",
    "darkGreen": "#008000",
    "darkYellow": "#808000",
    "darkGray": "#808080",
    "lightGray": "#c0c0c0",
    "black": "#000000",
    "white": "#ffffff",
}
HIGHLIGHT_COLORS_LOWER = {k.lower(): v for k, v in HIGHLIGHT_COLORS.items()}

ET.register_namespace("w", W_NS)
ET.register_namespace("r", R_NS)
ET.register_namespace(
    "wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"
)
ET.register_namespace("a", "http://schemas.openxmlformats.org/drawingml/2006/main")
ET.register_namespace(
    "pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"
)
ET.register_namespace(
    "mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"
)


class DocxEditError(ValueError):
    """User-facing DOCX open/edit/save error."""


def _q(tag: str) -> str:
    return f"{{{W_NS}}}{tag}"


def _val(el) -> str:
    if el is None:
        return ""
    return str(el.get(_q("val")) or "").strip()


def _on(el) -> bool:
    if el is None:
        return False
    value = _val(el).lower()
    return value not in ("0", "false", "off", "none")


def _hex_color(value: Any, default: str = "#111827") -> str:
    text = str(value or "").strip()
    if not text:
        return default
    if not text.startswith("#"):
        text = "#" + text
    if not COLOR_RE.fullmatch(text):
        return default
    return text.lower()


def _clean_font(value: Any) -> str:
    text = CONTROL_RE.sub("", str(value or "")).strip()
    return text[:MAX_FONT_LEN]


def _highlight_value(value: Any) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    cleaned = text.lstrip("#")
    if not HEX6_RE.fullmatch(cleaned):
        return None
    return "#" + cleaned.lower()


def _validate_package(data: bytes) -> None:
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise DocxEditError("File DOCX kosong atau tidak valid.")
    data = bytes(data)
    if len(data) > MAX_DOCX_BYTES:
        raise DocxEditError("File DOCX terlalu besar (maks 200 MB).")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > MAX_ZIP_ENTRIES:
                raise DocxEditError("Struktur DOCX terlalu banyak entri.")
            total = 0
            names = set()
            for info in infos:
                name = info.filename.replace("\\", "/")
                if name.startswith("/") or ".." in name.split("/"):
                    raise DocxEditError("Struktur path DOCX tidak aman.")
                total += max(0, int(info.file_size or 0))
                if total > MAX_UNCOMPRESSED:
                    raise DocxEditError("Isi DOCX terlalu besar setelah diekstrak.")
                names.add(name)
            if "word/document.xml" not in names:
                raise DocxEditError("File DOCX tidak valid (word/document.xml tidak ada).")
            ET.fromstring(zf.read("word/document.xml"))
    except DocxEditError:
        raise
    except (zipfile.BadZipFile, KeyError, ET.ParseError, OSError) as exc:
        raise DocxEditError("File DOCX tidak valid.") from exc


def _numbering_map(zf: zipfile.ZipFile) -> dict[str, str]:
    try:
        root = ET.fromstring(zf.read("word/numbering.xml"))
    except (KeyError, ET.ParseError):
        return {}
    abstract: dict[str, str] = {}
    for an in root.findall(_q("abstractNum")):
        aid = str(an.get(_q("abstractNumId")) or "")
        level = an.find(_q("lvl"))
        fmt = _val(level.find(_q("numFmt"))) if level is not None else ""
        abstract[aid] = "number" if fmt and fmt.lower() != "bullet" else "bullet"
    numbers: dict[str, str] = {}
    for num in root.findall(_q("num")):
        nid = str(num.get(_q("numId")) or "")
        aid = _val(num.find(_q("abstractNumId")))
        numbers[nid] = abstract.get(aid, "bullet")
    return numbers


def _run_text(run) -> str:
    parts: list[str] = []
    for child in list(run):
        if child.tag == _q("t"):
            parts.append(child.text or "")
        elif child.tag == _q("tab"):
            parts.append("\t")
        elif child.tag == _q("br"):
            parts.append("\n")
    return "".join(parts)


def _run_model(run) -> dict:
    rpr = run.find(_q("rPr"))
    bold = False
    italic = False
    underline = False
    strike = False
    size = 11.0
    color = "#111827"
    font = ""
    highlight: str | None = None
    if rpr is not None:
        bold = _on(rpr.find(_q("b")))
        italic = _on(rpr.find(_q("i")))
        underline = _on(rpr.find(_q("u")))
        strike = _on(rpr.find(_q("strike")))
        rfonts = rpr.find(_q("rFonts"))
        if rfonts is not None:
            for attr in ("ascii", "hAnsi", "cs"):
                candidate = _clean_font(rfonts.get(_q(attr)))
                if candidate:
                    font = candidate
                    break
        sz = _val(rpr.find(_q("sz")))
        if sz:
            try:
                number = float(sz) / 2.0
                if 4 <= number <= 144:
                    size = number
            except ValueError:
                pass
        raw_color = _val(rpr.find(_q("color")))
        if raw_color and raw_color.lower() not in ("auto",):
            cleaned = raw_color.lstrip("#")
            if HEX6_RE.fullmatch(cleaned):
                color = "#" + cleaned.lower()
        shd = rpr.find(_q("shd"))
        if shd is not None:
            fill = str(shd.get(_q("fill")) or "").strip()
            if HEX6_RE.fullmatch(fill):
                highlight = "#" + fill.lower()
        if highlight is None:
            hl = rpr.find(_q("highlight"))
            if hl is not None:
                name = _val(hl)
                highlight = HIGHLIGHT_COLORS.get(name) or HIGHLIGHT_COLORS_LOWER.get(name.lower())
    return {
        "text": _run_text(run),
        "bold": bool(bold),
        "italic": bool(italic),
        "underline": bool(underline),
        "strike": bool(strike),
        "size": round(size, 1),
        "font": font,
        "color": color,
        "highlight": highlight,
    }


def _heading_style(value: str) -> str:
    key = re.sub(r"[\s_-]+", "", (value or "").lower())
    if key in ("heading1", "title", "h1"):
        return "h1"
    if key in ("heading2", "subtitle", "h2"):
        return "h2"
    if key in ("heading3", "h3"):
        return "h3"
    return "normal"


def _paragraph_model(paragraph, numbering: dict[str, str]) -> dict:
    style = "normal"
    align = "left"
    list_kind = "none"
    ppr = paragraph.find(_q("pPr"))
    if ppr is not None:
        style = _heading_style(_val(ppr.find(_q("pStyle"))))
        jc = _val(ppr.find(_q("jc"))).lower()
        if jc in ("center", "right"):
            align = jc
        elif jc in ("both", "justify", "distribute"):
            align = "justify"
        numpr = ppr.find(_q("numPr"))
        if numpr is not None:
            nid = _val(numpr.find(_q("numId")))
            list_kind = "number" if numbering.get(nid) == "number" else "bullet"
    runs: list[dict] = []
    for run in paragraph.iter(_q("r")):
        model = _run_model(run)
        text = model.get("text") or ""
        if text:
            runs.append(model)
    total_chars = 0
    for run in runs:
        if not run["text"]:
            continue
        total_chars += len(run["text"])
        if total_chars > 50000:
            raise DocxEditError("Paragraf terlalu panjang.")
    return {
        "type": "paragraph",
        "style": style,
        "align": align,
        "list": list_kind,
        "runs": runs,
    }


def _table_model(table, numbering: dict[str, str]) -> dict:
    rows = []
    for tr in table.findall(_q("tr")):
        cells = []
        for tc in tr.findall(_q("tc")):
            lines = []
            for p in tc.findall(_q("p")):
                model = _paragraph_model(p, numbering)
                lines.append("".join(run.get("text") or "" for run in model["runs"]))
            cells.append({"text": "\n".join(lines)})
        rows.append(cells)
    return {"type": "table", "rows": rows}


def read_blocks(data: bytes) -> list[dict]:
    _validate_package(data)
    try:
        with zipfile.ZipFile(io.BytesIO(bytes(data))) as zf:
            numbering = _numbering_map(zf)
            root = ET.fromstring(zf.read("word/document.xml"))
    except (zipfile.BadZipFile, KeyError, ET.ParseError) as exc:
        raise DocxEditError("File DOCX tidak valid.") from exc
    body = root.find(_q("body"))
    if body is None:
        raise DocxEditError("Isi DOCX tidak ditemukan.")
    blocks: list[dict] = []
    for child in list(body):
        if child.tag == _q("p"):
            blocks.append(_paragraph_model(child, numbering))
        elif child.tag == _q("tbl"):
            blocks.append(_table_model(child, numbering))
    return blocks


def _normalize_run(raw: Any) -> dict:
    if not isinstance(raw, dict):
        raise DocxEditError("Format teks DOCX tidak valid.")
    text = str(raw.get("text") or "")
    if len(text) > 50000:
        raise DocxEditError("Teks terlalu panjang.")
    try:
        size = float(raw.get("size", 11))
    except (TypeError, ValueError):
        size = 11.0
    size = min(144.0, max(4.0, size))
    return {
        "text": text,
        "bold": bool(raw.get("bold")),
        "italic": bool(raw.get("italic")),
        "underline": bool(raw.get("underline")),
        "strike": bool(raw.get("strike")),
        "size": round(size, 1),
        "font": _clean_font(raw.get("font")),
        "color": _hex_color(raw.get("color"), "#111827"),
        "highlight": _highlight_value(raw.get("highlight")),
    }


def normalize_blocks(blocks: Any) -> list[dict]:
    if not isinstance(blocks, list):
        raise DocxEditError("Isi dokumen tidak valid.")
    if len(blocks) > MAX_BLOCKS:
        raise DocxEditError("Dokumen terlalu banyak blok.")
    normalized: list[dict] = []
    total_text = 0
    for raw in blocks:
        if not isinstance(raw, dict):
            raise DocxEditError("Blok dokumen tidak valid.")
        kind = str(raw.get("type") or "paragraph").lower()
        if kind == "paragraph":
            style = str(raw.get("style") or "normal").lower()
            if style not in ("normal", "h1", "h2", "h3"):
                style = "normal"
            align = str(raw.get("align") or "left").lower()
            if align not in ("left", "center", "right", "justify"):
                align = "left"
            list_kind = str(raw.get("list") or "none").lower()
            if list_kind not in ("none", "bullet", "number"):
                list_kind = "none"
            runs_in = raw.get("runs")
            if runs_in is None:
                runs_in = []
            if not isinstance(runs_in, list) or len(runs_in) > MAX_RUNS:
                raise DocxEditError("Format teks paragraf tidak valid.")
            runs = [_normalize_run(run) for run in runs_in]
            total_text += sum(len(run["text"]) for run in runs)
            if total_text > MAX_TEXT_TOTAL:
                raise DocxEditError("Teks dokumen terlalu panjang.")
            normalized.append({
                "type": "paragraph",
                "style": style,
                "align": align,
                "list": list_kind,
                "runs": runs,
            })
        elif kind == "table":
            rows_in = raw.get("rows")
            if not isinstance(rows_in, list) or len(rows_in) > MAX_TABLE_ROWS:
                raise DocxEditError("Tabel terlalu besar.")
            rows = []
            for row_in in rows_in:
                if not isinstance(row_in, list) or len(row_in) > MAX_TABLE_CELLS:
                    raise DocxEditError("Baris tabel tidak valid.")
                cells = []
                for cell in row_in:
                    text = cell.get("text") if isinstance(cell, dict) else cell
                    text = str(text or "")
                    if len(text) > 20000:
                        raise DocxEditError("Isi sel tabel terlalu panjang.")
                    total_text += len(text)
                    if total_text > MAX_TEXT_TOTAL:
                        raise DocxEditError("Teks dokumen terlalu panjang.")
                    cells.append({"text": text})
                rows.append(cells)
            normalized.append({"type": "table", "rows": rows})
        else:
            raise DocxEditError("Jenis blok dokumen tidak dikenal.")
    return normalized


def _ensure_numbering(entries: dict[str, bytes], needs_bullet: bool, needs_number: bool) -> dict[str, str]:
    if not needs_bullet and not needs_number:
        return {}
    numbering_name = "word/numbering.xml"
    root = None
    if numbering_name in entries:
        try:
            root = ET.fromstring(entries[numbering_name])
        except ET.ParseError:
            root = None
    if root is None:
        root = ET.Element(_q("numbering"))
    existing: dict[str, str] = {}
    abstract: dict[str, str] = {}
    for an in root.findall(_q("abstractNum")):
        aid = str(an.get(_q("abstractNumId")) or "")
        lvl = an.find(_q("lvl"))
        fmt = _val(lvl.find(_q("numFmt"))) if lvl is not None else ""
        abstract[aid] = "number" if fmt and fmt.lower() != "bullet" else "bullet"
    for num in root.findall(_q("num")):
        nid = str(num.get(_q("numId")) or "")
        aid = _val(num.find(_q("abstractNumId")))
        kind = abstract.get(aid, "bullet")
        existing.setdefault(kind, nid)

    def next_id(tag: str, attr: str) -> int:
        values = []
        for item in root.findall(_q(tag)):
            raw = str(item.get(_q(attr)) or "")
            if raw.isdigit():
                values.append(int(raw))
        return (max(values) + 1) if values else 1

    ids: dict[str, str] = {}
    for kind, needed in (("bullet", needs_bullet), ("number", needs_number)):
        if not needed:
            continue
        if kind in existing:
            ids[kind] = existing[kind]
            continue
        aid = str(next_id("abstractNum", "abstractNumId"))
        an = ET.SubElement(root, _q("abstractNum"))
        an.set(_q("abstractNumId"), aid)
        ET.SubElement(an, _q("multiLevelType")).set(_q("val"), "singleLevel")
        lvl = ET.SubElement(an, _q("lvl"))
        lvl.set(_q("ilvl"), "0")
        ET.SubElement(lvl, _q("start")).set(_q("val"), "1")
        fmt = ET.SubElement(lvl, _q("numFmt"))
        fmt.set(_q("val"), "bullet" if kind == "bullet" else "decimal")
        text = ET.SubElement(lvl, _q("lvlText"))
        text.set(_q("val"), "•" if kind == "bullet" else "%1.")
        ET.SubElement(lvl, _q("lvlJc")).set(_q("val"), "left")
        nid = str(next_id("num", "numId"))
        num = ET.SubElement(root, _q("num"))
        num.set(_q("numId"), nid)
        ET.SubElement(num, _q("abstractNumId")).set(_q("val"), aid)
        existing[kind] = nid
        ids[kind] = nid
    entries[numbering_name] = ET.tostring(root, encoding="utf-8", xml_declaration=True)

    rels_name = "word/_rels/document.xml.rels"
    rels_xml = entries.get(rels_name)
    if rels_xml is not None:
        try:
            rels_root = ET.fromstring(rels_xml)
            has_numbering = any(
                "numbering" in str(rel.get("Type") or "")
                for rel in rels_root
            )
            if not has_numbering:
                rel_ns = "http://schemas.openxmlformats.org/package/2006/relationships"
                ET.register_namespace("", rel_ns)
                existing_ids = []
                for rel in rels_root:
                    rid = str(rel.get("Id") or "")
                    match = re.fullmatch(r"rId(\d+)", rid)
                    if match:
                        existing_ids.append(int(match.group(1)))
                new_id = "rId" + str((max(existing_ids) + 1) if existing_ids else 1)
                rel = ET.SubElement(rels_root, f"{{{rel_ns}}}Relationship")
                rel.set("Id", new_id)
                rel.set(
                    "Type",
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering",
                )
                rel.set("Target", "numbering.xml")
                entries[rels_name] = ET.tostring(
                    rels_root, encoding="utf-8", xml_declaration=True
                )
        except ET.ParseError:
            pass
    types_name = "[Content_Types].xml"
    types_xml = entries.get(types_name)
    if types_xml is not None:
        try:
            types_root = ET.fromstring(types_xml)
            ct_ns = "http://schemas.openxmlformats.org/package/2006/content-types"
            ET.register_namespace("", ct_ns)
            found = any(
                str(item.get("PartName") or "") == "/word/numbering.xml"
                for item in types_root
            )
            if not found:
                override = ET.SubElement(types_root, f"{{{ct_ns}}}Override")
                override.set("PartName", "/word/numbering.xml")
                override.set(
                    "ContentType",
                    "application/vnd.openxmlformats-officedocument.wordprocessingml.numbering+xml",
                )
                entries[types_name] = ET.tostring(
                    types_root, encoding="utf-8", xml_declaration=True
                )
        except ET.ParseError:
            pass
    return ids


def _append_runs(paragraph, runs: list[dict]) -> None:
    for run in runs:
        text = run.get("text") or ""
        if not text:
            continue
        lines = text.split("\n")
        for index, line in enumerate(lines):
            if index > 0:
                br_run = ET.SubElement(paragraph, _q("r"))
                ET.SubElement(br_run, _q("br"))
            if not line:
                continue
            r = ET.SubElement(paragraph, _q("r"))
            rpr = ET.SubElement(r, _q("rPr"))
            font = _clean_font(run.get("font"))
            if font:
                rfonts = ET.SubElement(rpr, _q("rFonts"))
                rfonts.set(_q("ascii"), font)
                rfonts.set(_q("hAnsi"), font)
            if run.get("bold"):
                ET.SubElement(rpr, _q("b"))
            if run.get("italic"):
                ET.SubElement(rpr, _q("i"))
            if run.get("underline"):
                ET.SubElement(rpr, _q("u")).set(_q("val"), "single")
            if run.get("strike"):
                ET.SubElement(rpr, _q("strike"))
            ET.SubElement(rpr, _q("color")).set(
                _q("val"), str(run.get("color") or "#111827").lstrip("#").upper()
            )
            half_points = str(max(8, int(round(float(run.get("size") or 11) * 2))))
            ET.SubElement(rpr, _q("sz")).set(_q("val"), half_points)
            ET.SubElement(rpr, _q("szCs")).set(_q("val"), half_points)
            highlight = _highlight_value(run.get("highlight"))
            if highlight is not None:
                shd = ET.SubElement(rpr, _q("shd"))
                shd.set(_q("val"), "clear")
                shd.set(_q("color"), "auto")
                shd.set(_q("fill"), highlight.lstrip("#").upper())
            t = ET.SubElement(r, _q("t"))
            t.set(f"{{{XML_NS}}}space", "preserve")
            t.text = line


def _append_paragraph(body, block: dict, num_ids: dict[str, str]) -> None:
    p = ET.SubElement(body, _q("p"))
    style = block.get("style") or "normal"
    align = block.get("align") or "left"
    list_kind = block.get("list") or "none"
    ppr = None
    if style != "normal" or align != "left" or list_kind != "none":
        ppr = ET.SubElement(p, _q("pPr"))
        if style in ("h1", "h2", "h3"):
            ET.SubElement(ppr, _q("pStyle")).set(
                _q("val"), {"h1": "Heading1", "h2": "Heading2", "h3": "Heading3"}[style]
            )
        if align != "left":
            ET.SubElement(ppr, _q("jc")).set(
                _q("val"), {"center": "center", "right": "right", "justify": "both"}[align]
            )
        if list_kind in ("bullet", "number"):
            nid = num_ids.get(list_kind)
            if nid:
                numpr = ET.SubElement(ppr, _q("numPr"))
                ET.SubElement(numpr, _q("ilvl")).set(_q("val"), "0")
                ET.SubElement(numpr, _q("numId")).set(_q("val"), nid)
    _append_runs(p, block.get("runs") or [])


def _append_table(body, block: dict) -> None:
    tbl = ET.SubElement(body, _q("tbl"))
    tblpr = ET.SubElement(tbl, _q("tblPr"))
    width = ET.SubElement(tblpr, _q("tblW"))
    width.set(_q("w"), "0")
    width.set(_q("type"), "auto")
    borders = ET.SubElement(tblpr, _q("tblBorders"))
    for side in ("top", "left", "bottom", "right", "insideH", "insideV"):
        edge = ET.SubElement(borders, _q(side))
        edge.set(_q("val"), "single")
        edge.set(_q("sz"), "4")
        edge.set(_q("space"), "0")
        edge.set(_q("color"), "B7C0BA")
    for row in block.get("rows") or []:
        tr = ET.SubElement(tbl, _q("tr"))
        for cell in row:
            tc = ET.SubElement(tr, _q("tc"))
            lines = str(cell.get("text") or "").split("\n")
            for line in lines or [""]:
                p = ET.SubElement(tc, _q("p"))
                if line:
                    _append_runs(p, [{
                        "text": line,
                        "bold": False,
                        "italic": False,
                        "underline": False,
                        "size": 11,
                        "color": "#111827",
                    }])


def rebuild_docx(original: bytes, blocks: Any) -> bytes:
    _validate_package(original)
    normalized = normalize_blocks(blocks)
    try:
        with zipfile.ZipFile(io.BytesIO(bytes(original))) as zf:
            entries = {info.filename: zf.read(info.filename) for info in zf.infolist()}
    except (zipfile.BadZipFile, KeyError) as exc:
        raise DocxEditError("File DOCX tidak valid.") from exc
    try:
        original_root = ET.fromstring(entries["word/document.xml"])
    except (KeyError, ET.ParseError) as exc:
        raise DocxEditError("Isi DOCX tidak valid.") from exc
    original_body = original_root.find(_q("body"))
    sect_pr = None
    if original_body is not None:
        found = original_body.find(_q("sectPr"))
        if found is not None:
            sect_pr = copy.deepcopy(found)

    needs_bullet = any(
        block.get("type") == "paragraph" and block.get("list") == "bullet"
        for block in normalized
    )
    needs_number = any(
        block.get("type") == "paragraph" and block.get("list") == "number"
        for block in normalized
    )
    num_ids = _ensure_numbering(entries, needs_bullet, needs_number)

    root = ET.Element(_q("document"))
    body = ET.SubElement(root, _q("body"))
    for block in normalized:
        if block["type"] == "paragraph":
            _append_paragraph(body, block, num_ids)
        elif block["type"] == "table":
            _append_table(body, block)
    if sect_pr is not None:
        body.append(sect_pr)
    entries["word/document.xml"] = ET.tostring(
        root, encoding="utf-8", xml_declaration=True
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    result = out.getvalue()
    if len(result) > MAX_DOCX_BYTES:
        raise DocxEditError("DOCX hasil edit terlalu besar.")
    return result


def new_docx() -> bytes:
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    document_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>'
    )
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W_NS}"><w:body>'
        "<w:p/>"
        '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/>'
        '<w:pgMar w:top="1440" w:right="1440" w:bottom="1440" w:left="1440" '
        'w:header="708" w:footer="708" w:gutter="0"/></w:sectPr>'
        "</w:body></w:document>"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/_rels/document.xml.rels", document_rels)
        zf.writestr("word/document.xml", document)
    return out.getvalue()


def docx_stats(data: bytes) -> tuple[int, int]:
    blocks = read_blocks(data)
    paragraphs = sum(1 for b in blocks if b.get("type") == "paragraph")
    tables = sum(1 for b in blocks if b.get("type") == "table")
    return paragraphs, tables
