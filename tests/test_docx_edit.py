import io
import zipfile

import pytest

from scrapix.docx_edit import (
    DocxEditError,
    docx_stats,
    normalize_blocks,
    read_blocks,
    rebuild_docx,
)

DOCUMENT = '''<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
<w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:rPr><w:b/><w:color w:val="EF4444"/><w:sz w:val="28"/></w:rPr><w:t>Judul</w:t></w:r></w:p>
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
    body = blocks[1]
    assert body["align"] == "center"
    assert body["runs"][0]["italic"] is True and body["runs"][0]["underline"] is True
    table = blocks[2]
    assert table == {"type": "table", "rows": [[{"text": "A1"}, {"text": "B1"}]]}
    assert docx_stats(make_docx()) == (2, 1)


def test_rebuild_adds_lists_numbering_and_roundtrips():
    original = make_docx()
    blocks = read_blocks(original)
    blocks.extend([
        {
            "type": "paragraph", "style": "h2", "align": "right", "list": "bullet",
            "runs": [{"text": "Poin", "bold": True, "italic": True, "underline": True, "size": 13, "color": "#3b82f6"}],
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
    assert "".join(run["text"] for run in result[-1]["runs"]) == "Baris satu\nBaris dua"
    with zipfile.ZipFile(io.BytesIO(out)) as zf:
        names = set(zf.namelist())
        assert "word/numbering.xml" in names
        assert "numbering.xml" in zf.read("word/_rels/document.xml.rels").decode()
        assert b"/word/numbering.xml" in zf.read("[Content_Types].xml")
        assert b"<w:numPr>" in zf.read("word/document.xml")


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
