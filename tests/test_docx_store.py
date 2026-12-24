import pytest

from scrapix.docx_store import DocxStore, DocxStoreError
from tests.test_docx_edit import make_docx


def test_docx_store_import_replace_delete_clear(tmp_path):
    store = DocxStore(tmp_path / "docx")
    entry = store.import_bytes("Laporan.docx", make_docx())
    assert entry["name"] == "Laporan.docx"
    assert entry["paragraphs"] == 2 and entry["tables"] == 1
    assert store.file_path(entry["id"]).is_file()
    assert [item["id"] for item in store.list()] == [entry["id"]]
    updated = store.replace_bytes(entry["id"], make_docx(), "Laporan baru.docx")
    assert updated["name"] == "Laporan baru.docx"
    assert store.delete(entry["id"]) is True
    assert store.list() == []
    assert store.delete(entry["id"]) is False
    store.import_bytes("a.docx", make_docx())
    store.import_bytes("b.docx", make_docx())
    assert store.clear_all() == 2
    assert store.list() == []


def test_docx_store_rejects_invalid_file(tmp_path):
    store = DocxStore(tmp_path / "docx")
    with pytest.raises(DocxStoreError):
        store.import_bytes("bad.docx", b"not a docx")
    with pytest.raises(DocxStoreError):
        store.import_bytes("empty.docx", b"")
