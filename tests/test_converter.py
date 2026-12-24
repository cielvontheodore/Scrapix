import io
import subprocess
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from scrapix import converter as cv
from scrapix import downloader as dl

HAS_FFMPEG = dl.has_ffmpeg()


def _make_pdf(path: Path, text: str) -> None:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.set_font("helvetica", size=14)
    pdf.cell(0, 10, text)
    pdf.output(str(path))


def test_image_convert_and_pdf(tmp_path):
    src = tmp_path / "pic.png"
    Image.new("RGBA", (32, 24), (20, 180, 90, 255)).save(src)
    out = tmp_path / "out"
    results = cv.convert("image_jpg", [src], out)
    assert results[0].suffix == ".jpg" and results[0].read_bytes()[:2] == b"\xff\xd8"
    webp = cv.convert("image_webp", [src], out)
    assert webp[0].suffix == ".webp" and webp[0].stat().st_size > 0
    pdf = cv.convert("image_pdf", [src, src], out)
    assert pdf[0].read_bytes().startswith(b"%PDF")


def test_pdf_operations_and_docx_roundtrip(tmp_path):
    a = tmp_path / "a.pdf"
    b = tmp_path / "b.pdf"
    _make_pdf(a, "Hello Scrapix")
    _make_pdf(b, "Second PDF")
    out = tmp_path / "out"

    merged = cv.convert("pdf_merge", [a, b], out)[0]
    from pypdf import PdfReader

    assert len(PdfReader(str(merged)).pages) == 2

    split = cv.convert("pdf_split", [merged], out)
    assert len(split) == 2 and all(p.is_file() for p in split)

    rotated = cv.convert("pdf_rotate", [a], out)[0]
    assert rotated.is_file()

    txt = cv.convert("pdf_to_txt", [a], out)[0]
    assert "Hello Scrapix" in txt.read_text(encoding="utf-8")

    docx = cv.convert("pdf_to_docx", [a], out)[0]
    with zipfile.ZipFile(docx) as zf:
        doc_xml = zf.read("word/document.xml").decode("utf-8")
    assert "Hello Scrapix" in doc_xml

    pdf_back = cv.convert("docx_to_pdf", [docx], out)[0]
    assert pdf_back.read_bytes().startswith(b"%PDF")
    text_back = cv.convert("pdf_to_txt", [pdf_back], out)[0].read_text(encoding="utf-8")
    assert "Hello Scrapix" in text_back


def test_pdf_empty_text_rejected(tmp_path):
    blank = tmp_path / "blank.pdf"
    _make_pdf(blank, "")
    with pytest.raises(cv.ConversionError):
        cv.convert("pdf_to_txt", [blank], tmp_path / "out")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_audio_and_video_conversions(tmp_path):
    wav = tmp_path / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", str(wav)],
        check=True,
    )
    out = tmp_path / "out"
    mp3 = cv.convert("audio_mp3", [wav], out)[0]
    assert mp3.suffix == ".mp3" and mp3.stat().st_size > 100
    m4a = cv.convert("audio_m4a", [wav], out)[0]
    assert m4a.suffix == ".m4a" and m4a.stat().st_size > 100
    flac = cv.convert("audio_flac", [wav], out)[0]
    assert flac.suffix == ".flac" and flac.stat().st_size > 100

    mp4 = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error",
         "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=10",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:v", "libx264", "-c:a", "aac", "-shortest", str(mp4)],
        check=True,
    )
    converted = cv.convert("video_mp4", [mp4], out)[0]
    assert converted.suffix == ".mp4" and converted.stat().st_size > 500
    gif = cv.convert("video_gif", [mp4], out)[0]
    assert gif.read_bytes()[:6] in (b"GIF89a", b"GIF87a")


def test_unsupported_extension_and_input_count(tmp_path):
    f = tmp_path / "x.txt"
    f.write_text("hi")
    with pytest.raises(cv.ConversionError):
        cv.convert("image_jpg", [f], tmp_path / "out")
    with pytest.raises(cv.ConversionError):
        cv.convert("pdf_merge", [], tmp_path / "out")


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg not installed")
def test_audio_mp3_falls_back_to_m4a_when_encoder_missing(tmp_path, monkeypatch):
    wav = tmp_path / "tone.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi",
         "-i", "sine=frequency=440:duration=1", str(wav)],
        check=True,
    )
    monkeypatch.setattr(cv, "audio_output_codec", lambda: "m4a")
    out = tmp_path / "out"
    result = cv.convert("audio_mp3", [wav], out)[0]
    assert result.suffix == ".m4a" and result.stat().st_size > 100
