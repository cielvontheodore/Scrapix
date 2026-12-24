import io

import pytest
from fpdf import FPDF
from pypdf import PdfReader

from scrapix.pdf_edit import (
    PdfEditError,
    flatten_pdf,
    normalize_annotation,
    normalize_sidecar,
    sidecar_has_edits,
)


def _pdf(pages=2) -> bytes:
    pdf = FPDF()
    for index in range(1, pages + 1):
        pdf.add_page()
        pdf.set_font("Helvetica", size=12)
        pdf.cell(0, 10, f"Page {index}")
    return bytes(pdf.output())


def test_normalize_sidecar_validates_and_cleans():
    data = normalize_sidecar({
        "annotations": {
            "1": [
                {"type": "pen", "color": "#EF4444", "width": 0.01, "points": [[0.1, 0.2], [0.3, 0.4]]},
                {"type": "highlight", "points": [[0.1, 0.1], [0.2, 0.2]]},
                {"type": "text", "text": "Catatan", "x": 0.2, "y": 0.3},
            ],
            "2": [],
        },
        "page_order": [1, 2],
        "page_rotations": {"1": 90, "2": 0},
        "_ignored": True,
    }, page_count=2)
    assert data["annotations"]["1"][0]["color"] == "#ef4444"
    assert data["annotations"]["1"][0]["width"] == 0.01
    assert data["annotations"]["1"][1]["color"] == "#facc15"
    assert data["annotations"]["1"][1]["width"] == 0.035
    assert data["annotations"]["1"][2]["size"] == 0.04
    assert "2" not in data["annotations"]
    assert data["page_order"] == [1, 2]
    assert data["page_rotations"] == {"1": 90}
    assert sidecar_has_edits(data) is True
    assert sidecar_has_edits(normalize_sidecar({"page_order": [1, 2]}, page_count=2)) is False
    assert sidecar_has_edits(normalize_sidecar({"page_order": [2, 1]}, page_count=2)) is True
    assert sidecar_has_edits(normalize_sidecar(None)) is False


@pytest.mark.parametrize("payload", [
    {"annotations": {"1": [{"type": "unknown"}]}},
    {"annotations": {"1": [{"type": "pen", "points": [[0.1, 0.2]]}]}},
    {"annotations": {"1": [{"type": "pen", "points": [[1.2, 0.2], [0.3, 0.4]]}]}},
    {"annotations": {"1": [{"type": "pen", "points": [[0.1, 0.2], [0.3, 0.4]], "color": "red"}]}},
    {"annotations": {"1": [{"type": "text", "text": "", "x": 0.1, "y": 0.1}]}},
    {"annotations": {"9": [{"type": "pen", "points": [[0.1, 0.2], [0.3, 0.4]]}]}},
    {"page_order": []},
    {"page_order": [1, 9]},
    {"page_rotations": {"1": 45}},
    {"annotations": []},
])
def test_normalize_sidecar_rejects_bad_data(payload):
    with pytest.raises(PdfEditError):
        normalize_sidecar(payload, page_count=2)


def test_flatten_pdf_applies_annotations_rotation_order_and_duplicates():
    original = _pdf(2)
    sidecar = {
        "annotations": {
            "1": [
                {"type": "highlight", "color": "#facc15", "width": 0.05, "points": [[0.1, 0.2], [0.6, 0.4]]},
                {"type": "text", "text": "Catatan tes", "x": 0.2, "y": 0.7, "size": 0.05, "color": "#111827"},
            ],
        },
        "page_order": [2, 1, 1],
        "page_rotations": {"1": 90},
    }
    out = flatten_pdf(original, sidecar)
    assert out.startswith(b"%PDF")
    reader = PdfReader(io.BytesIO(out))
    assert len(reader.pages) == 3
    assert "Page 2" in reader.pages[0].extract_text()
    assert reader.pages[0].rotation == 0
    assert "Page 1" in reader.pages[1].extract_text()
    assert reader.pages[1].rotation == 90
    assert "Catatan tes" in reader.pages[1].extract_text()
    assert reader.pages[2].rotation == 90
    # A page that is only reordered/duplicated without annotations still keeps content.
    plain = PdfReader(io.BytesIO(flatten_pdf(original, {"page_order": [1, 2]})))
    assert [page.extract_text() for page in plain.pages] == ["Page 1", "Page 2"]


def test_flatten_pdf_noop_and_invalid_input():
    original = _pdf(1)
    assert flatten_pdf(original, None) == original
    with pytest.raises(PdfEditError):
        flatten_pdf(b"not a pdf", None)
    with pytest.raises(PdfEditError):
        flatten_pdf(original, {"page_order": [99]})


def test_normalize_replace_defaults_and_valid():
    ann = normalize_annotation({
        "type": "replace",
        "x": 0.1,
        "y": 0.2,
        "w": 0.3,
        "h": 0.05,
        "text": "  New text  ",
    })
    assert ann == {
        "type": "replace",
        "x": 0.1,
        "y": 0.2,
        "w": 0.3,
        "h": 0.05,
        "text": "New text",
        "size": 0.04,
        "color": "#111827",
        "bg": "#ffffff",
        "bold": False,
        "italic": False,
    }
    # Empty/whitespace text is valid (erase old text), slight overflow allowed.
    erase = normalize_annotation({
        "type": "replace",
        "x": 0.98,
        "y": 0.98,
        "w": 0.05,
        "h": 0.05,
        "text": "   ",
        "bg": "FFFFFF",
        "color": "#FF0000",
        "size": 0.005,
        "bold": True,
        "italic": True,
    })
    assert erase["text"] == ""
    assert erase["bg"] == "#ffffff"
    assert erase["color"] == "#ff0000"
    assert erase["size"] == 0.005
    assert erase["bold"] is True
    assert erase["italic"] is True


@pytest.mark.parametrize("raw", [
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.0, "h": 0.1},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.1, "h": 1.5},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 1.1, "h": 0.1},
    {"type": "replace", "x": 0.95, "y": 0.1, "w": 0.2, "h": 0.1},
    {"type": "replace", "x": 0.1, "y": 0.95, "w": 0.1, "h": 0.2},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "bg": "nope"},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "color": "#12345"},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "size": 0.4},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "size": 0.001},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "bold": "yes"},
    {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.1, "text": "x" * 801},
])
def test_normalize_replace_rejects_bad_data(raw):
    with pytest.raises(PdfEditError):
        normalize_annotation(raw)


def test_flatten_pdf_replace_annotation():
    original = _pdf(1)
    sidecar = {
        "annotations": {
            "1": [
                {"type": "replace", "x": 0.1, "y": 0.1, "w": 0.5, "h": 0.12,
                 "text": "Replaced\nTwo lines", "size": 0.05, "bg": "#ffffff", "bold": True},
                {"type": "replace", "x": 0.1, "y": 0.4, "w": 0.4, "h": 0.08, "text": ""},
            ],
        },
    }
    out = flatten_pdf(original, sidecar)
    assert out.startswith(b"%PDF")
    reader = PdfReader(io.BytesIO(out))
    assert len(reader.pages) == 1
    text = reader.pages[0].extract_text()
    assert "Page 1" in text
    assert "Replaced" in text
    assert "Two lines" in text
    contents = reader.pages[0].get_contents().get_data()
    assert b" re" in contents
    assert b"f" in contents
    # Original content remains recoverable in the merged page resources.
    assert flatten_pdf(original, {"annotations": {"1": []}}) == original
