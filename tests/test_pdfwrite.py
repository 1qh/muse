"""PDF text must extract the letter written in the score."""

import pathlib
import subprocess

import pymupdf
import pytest

from muse import oracle, pdfcheck, pdfwrite, port, render

CMAP = b"""/CIDInit /ProcSet findresource begin
12 dict begin
begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /MuseTest def
/CMapType 2 def
1 begincodespacerange
<00> <FF>
endcodespacerange
%s
endcmap
CMapName currentdict /CMap defineresource pop
end
end
"""


def write_pdf(path: pathlib.Path, mappings: bytes) -> int:
    """Attach a handwritten ToUnicode stream to the page font.

    Returns:
        The xref of the attached stream.

    Raises:
        TypeError: PyMuPDF returns a non-integer xref.

    """
    with pymupdf.open() as document:
        page = document.new_page()
        page.insert_text((500, 20), "ABC")
        font = page.get_fonts()[0][0]
        cmap = document.get_new_xref()
        if not isinstance(cmap, int):
            msg = "Stream xref must be an integer"
            raise TypeError(msg)
        document.update_object(cmap, "<<>>")
        document.update_stream(cmap, CMAP % mappings)
        document.xref_set_key(font, "ToUnicode", f"{cmap} 0 R")
        document.save(path)
    return cmap


@pytest.mark.parametrize(
    "mappings",
    [
        b"3 beginbfchar\n<41> <00CF>\n<42> <00D0>\n<43> <00D1>\nendbfchar",
        b"1 beginbfrange\n<41> <43> [<00CF> <00D0> <00D1>]\nendbfrange",
        b"2 beginbfrange\n<41> <41> <00CF>\n<42> <43> <00D0>\nendbfrange",
        b"1 beginbfrange\n<41> <43> <00CF>\nendbfrange",
    ],
)
def test_repair_unicode_rewrites_destinations_and_extracted_text(tmp_path: pathlib.Path, mappings: bytes) -> None:
    path = tmp_path / "title.pdf"
    cmap = write_pdf(path, mappings)
    with pymupdf.open(path) as document:
        assert document[0].get_text().strip() == "ÏÐÑ"
    assert pdfwrite.repair_unicode(path) == 1
    with pymupdf.open(path) as document:
        stream = document.xref_stream(cmap)
        assert b"<0110>" in stream
        assert b"<00D0>" not in stream
        assert document[0].get_text().strip() == "ÏĐÑ"
    repaired = path.read_bytes()
    assert pdfwrite.repair_unicode(path) == 0
    assert path.read_bytes() == repaired


def test_repair_unicode_without_eth_is_byte_identical(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "unchanged.pdf"
    write_pdf(path, b"2 beginbfchar\n<41> <0110>\n<D0> <0042>\nendbfchar")
    original = path.read_bytes()
    assert pdfwrite.repair_unicode(path) == 0
    assert path.read_bytes() == original


def test_batch_repairs_every_pdf_output(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    outputs = [tmp_path / "one.pdf", tmp_path / "two.PDF", tmp_path / "score.mpos"]
    mappings = b"3 beginbfchar\n<41> <00CF>\n<42> <00D0>\n<43> <00D1>\nendbfchar"

    def served(_job: pathlib.Path, _seconds: int, **_options: str | None) -> str:
        for output in outputs[:2]:
            write_pdf(output, mappings)
        outputs[2].write_bytes(b"positions")
        return ""

    monkeypatch.setattr(render.launch, "served", served)
    batcher = render.Batcher()
    batcher.render(tmp_path / "score.mscz", outputs)
    for output in outputs[:2]:
        with pymupdf.open(output) as document:
            assert document[0].get_text().strip() == "ÏĐÑ"
    assert outputs[2].read_bytes() == b"positions"


def test_fullscore_export_through_port_repairs_pdf(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    path = tmp_path / "fullscore.pdf"

    def mscore(_args: list[str], _seconds: int, *, check: bool) -> subprocess.CompletedProcess[str]:
        assert check
        write_pdf(path, b"3 beginbfchar\n<41> <00CF>\n<42> <00D0>\n<43> <00D1>\nendbfchar")
        return subprocess.CompletedProcess(_args, 0, "", "")

    monkeypatch.setattr(port.launch, "mscore", mscore)
    port.run("-o", str(path), str(tmp_path / "fullscore.mscz"))
    with pymupdf.open(path) as document:
        assert document[0].get_text().strip() == "ÏĐÑ"


def test_oracle_keeps_eth_and_d_stroke_distinct() -> None:
    assert oracle.tokens("Ð Đ") == ["ð", "đ"]


def test_title_check_requires_the_written_letter(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "title.pdf"
    write_pdf(path, b"3 beginbfchar\n<41> <00CF>\n<42> <00D0>\n<43> <00D1>\nendbfchar")
    assert pdfcheck.title_problems(path, "ÏĐÑ") == ["p1: title printed 0 times at the top right"]
    assert pdfwrite.repair_unicode(path) == 1
    assert pdfcheck.title_problems(path, "ÏĐÑ") == []
