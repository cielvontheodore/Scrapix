import io
import zipfile

import pytest

from scrapix.docx_edit import (
    DocxEditError,
    docx_stats,
    new_docx,
    normalize_blocks,
    read_blocks,
    rebuild_docx,
)

DOCUMENT = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri"/><w:b/><w:strike/><w:color w:val="EF4444"/><w:sz w:val="28"/><w:shd w:val="clear" w:color="auto" w:fill="FFF2CC"/></w:rPr><w:t>Judul</w:t></w:r></w:p>
<w:p><w:pPr><w:jc w:val="center"/></w:pPr><w:r><w:rPr><w:i/><w:u w:val="single"/></w:rPr><w:t>Isi miring</w:t></w:r></w:p>
<w:tbl><w:tr><w:tc><w:p><w:r><w:t>A1</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>B1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr>
</w:body></w:document>'''


def make_docx(document_xml=DOCUMENT) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            '</Types>',
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>',
        )
        zf.writestr(
            "word/_rels/document.xml.rels",
            '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"></Relationships>',
        )
        zf.writestr("word/document.xml", document_xml)
    return buf.getvalue()


def test_read_blocks_parses_formatting_and_table():
    blocks = read_blocks(make_docx())
    assert len(blocks) == 3
    heading = blocks[0]
    assert heading["type"] == "paragraph"
    assert heading["style"] == "h1"
    assert heading["runs"][0]["text"] == "Judul"
    assert heading["runs"][0]["bold"] is True
    assert heading["runs"][0]["size"] == 14
    assert heading["runs"][0]["color"] == "#ef4444"
    assert heading["runs"][0]["font"] == "Calibri"
    assert heading["runs"][0]["strike"] is True
    assert heading["runs"][0]["highlight"] == "#fff2cc"
    body = blocks[1]
    assert body["align"] == "center"
    assert body["runs"][0]["italic"] is True and body["runs"][0]["underline"] is True
    # Defaults for old runs without new formatting.
    assert body["runs"][0]["font"] == ""
    assert body["runs"][0]["strike"] is False
    assert body["runs"][0]["highlight"] is None
    table = blocks[2]
    assert table == {"type": "table", "rows": [[{"text": "A1"}, {"text": "B1"}]]}
    assert docx_stats(make_docx()) == (2, 1)


def test_rebuild_adds_lists_numbering_and_roundtrips():
    original = make_docx()
    blocks = read_blocks(original)
    blocks.extend([
        {
            "type": "paragraph", "style": "h2", "align": "right", "list": "bullet",
            "runs": [{
                "text": "Poin", "bold": True, "italic": True, "underline": True,
                "strike": True, "size": 13, "font": "Arial", "color": "#3b82f6",
                "highlight": "#FFFF00",
            }],
        },
        {
            "type": "paragraph", "style": "normal", "align": "left", "list": "number",
            "runs": [{"text": "Nomor", "bold": False, "italic": False, "underline": False, "size": 11, "color": "#111827"}],
        },
        {
            "type": "paragraph", "style": "normal", "align": "left", "list": "none",
            "runs": [{"text": "Baris satu\nBaris dua", "bold": False, "italic": False, "underline": False, "size": 11, "color": "#111827"}],
        },
    ])
    out = rebuild_docx(original, blocks)
    assert out.startswith(b"PK")
    result = read_blocks(out)
    assert [b["style"] for b in result if b["type"] == "paragraph"] == ["h1", "normal", "h2", "normal", "normal"]
    assert [b["list"] for b in result if b["type"] == "paragraph"] == ["none", "none", "bullet", "number", "none"]
    bullet = next(b for b in result if b.get("list") == "bullet")
    assert bullet["align"] == "right"
    assert bullet["runs"][0]["text"] == "Poin"
    assert bullet["runs"][0]["bold"] and bullet["runs"][0]["italic"] and bullet["runs"][0]["underline"]
    assert bullet["runs"][0]["color"] == "#3b82f6"
    assert bullet["runs"][0]["size"] == 13
    assert bullet["runs"][0]["font"] == "Arial"
    assert bullet["runs"][0]["strike"] is True
    assert bullet["runs"][0]["highlight"] == "#ffff00"
    heading_run = result[0]["runs"][0]
    assert heading_run["font"] == "Calibri"
    assert heading_run["strike"] is True
    assert heading_run["highlight"] == "#fff2cc"
    assert "".join(run["text"] for run in result[-1]["runs"]) == "Baris satu\nBaris dua"
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = set(zf.namelist())
        assert "word/numbering.xml" in names
        assert "numbering.xml" in zf.read("word/_rels/document.xml.rels").decode()
        assert b"/word/numbering.xml" in zf.read("[Content_Types].xml")
        document_xml = zf.read("word/document.xml")
        assert b"<w:numPr>" in document_xml
        assert b"<w:rFonts" in document_xml
        assert b"<w:strike" in document_xml
        assert b"<w:shd" in document_xml
        assert b'w:fill="FFFF00"' in document_xml


def test_highlight_named_color_parsing():
    named = DOCUMENT.replace(
        '<w:shd w:val="clear" w:color="auto" w:fill="FFF2CC"/>',
        '<w:highlight w:val="yellow"/>',
    )
    blocks = read_blocks(make_docx(named))
    assert blocks[0]["runs"][0]["highlight"] == "#ffff00"
    dark = DOCUMENT.replace(
        '<w:shd w:val="clear" w:color="auto" w:fill="FFF2CC"/>',
        '<w:highlight w:val="darkBlue"/>',
    )
    assert read_blocks(make_docx(dark))[0]["runs"][0]["highlight"] == "#00008b"
    # Invalid shd fill falls back to named highlight.
    fallback = DOCUMENT.replace(
        'w:fill="FFF2CC"',
        'w:fill="auto"',
    ).replace("<w:shd w:val=\"clear\" w:color=\"auto\" w:fill=\"auto\"/>", '<w:shd w:val="clear" w:color="auto" w:fill="auto"/><w:highlight w:val="green"/>')
    assert read_blocks(make_docx(fallback))[0]["runs"][0]["highlight"] == "#00ff00"
    normalized = normalize_blocks([{
        "type": "paragraph",
        "runs": [{"text": "x", "font": "  Arial\x00  ", "highlight": "#ABCDEF", "strike": 1}],
    }])[0]["runs"][0]
    assert normalized["font"] == "Arial"
    assert normalized["highlight"] == "#abcdef"
    assert normalized["strike"] is True
    assert normalize_blocks([{
        "type": "paragraph",
        "runs": [{"text": "x", "highlight": "not-a-color"}],
    }])[0]["runs"][0]["highlight"] is None


def test_new_docx():
    data = new_docx()
    assert data.startswith(b"PK")
    assert docx_stats(data) == (1, 0)
    blocks = read_blocks(data)
    assert blocks == [{
        "type": "paragraph",
        "style": "normal",
        "align": "left",
        "list": "none",
        "runs": [],
    }]
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names = set(zf.namelist())
        assert {
            "[Content_Types].xml",
            "_rels/.rels",
            "word/_rels/document.xml.rels",
            "word/document.xml",
        } <= names
        xml = zf.read("word/document.xml").decode()
        assert "wordprocessingml/2006/main" in xml
        assert "<w:body>" in xml
        assert "w:pgSz" in xml and 'w:w="11906"' in xml
        assert "w:pgMar" in xml
        assert b"officeDocument" in zf.read("_rels/.rels")
        assert b"document.main+xml" in zf.read("[Content_Types].xml")
    # The blank document can be edited and rebuilt.
    rebuilt = rebuild_docx(data, [{
        "type": "paragraph",
        "runs": [{"text": "Halo", "font": "Calibri", "strike": True, "highlight": "#00ff00"}],
    }])
    run = read_blocks(rebuilt)[0]["runs"][0]
    assert run["text"] == "Halo"
    assert run["font"] == "Calibri"
    assert run["strike"] is True
    assert run["highlight"] == "#00ff00"


def test_invalid_docx_and_blocks():
    with pytest.raises(DocxEditError):
        read_blocks(b"not-a-zip")
    safe = make_docx()
    with pytest.raises(DocxEditError):
        make_docx_bad = io.BytesIO()
        with zipfile.ZipFile(make_docx_bad, "w") as zf:
            zf.writestr("../evil.xml", "<x/>")
            zf.writestr("word/document.xml", DOCUMENT)
        read_blocks(make_docx_bad.getvalue())
    with pytest.raises(DocxEditError):
        normalize_blocks([{"type": "paragraph", "runs": [{"text": "x", "size": 11}] * 2000}])
    with pytest.raises(DocxEditError):
        normalize_blocks([{"type": "nope"}])
    with pytest.raises(DocxEditError):
        normalize_blocks([{"type": "table", "rows": [[{"text": "x" * 25000}]]}])
    # Large but valid payload still works through rebuild.
    out = rebuild_docx(safe, [{"type": "paragraph", "style": "normal", "align": "left", "list": "none", "runs": []}])
    assert docx_stats(out) == (1, 0)
    assert read_blocks(out)[0]["runs"] == []
