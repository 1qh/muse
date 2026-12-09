"""Every source music glyph has a decoder entry and retains its printed meaning."""

import os
import pathlib
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from muse import bravura, launch, leland, musicxml, orchestral, pdftext, song, symbolfont, writerfile
from muse.model import Bar, Score, all_voices


def music_spans(document: pdftext.Document) -> list[pdftext.Span]:
    """Collect source spans without filtering glyphs against a decoder table.

    Returns:
        Every raw span in the document.

    """
    spans = []
    for page in document:
        for block in page.get_text("rawdict")["blocks"]:
            for line in block.get("lines", []):
                spans.extend(line["spans"])
    return spans


def music_fonts(path: pathlib.Path, document: pdftext.Document, decoder: str) -> dict[str, set[int]]:
    """Select fonts using the source reader's font rules.

    Returns:
        Each music font's accepted codepoints.

    """
    if decoder == "leland":
        return dict.fromkeys(("Leland", "LelandText", "Bravura", "BravuraText"), leland.KNOWN)
    if decoder == "bravura":
        return {
            span["font"]: set(bravura.KNOWN_GLYPHS) for span in music_spans(document) if span["font"].startswith("Bravura")
        }
    if song.is_orchestral(path):
        return {
            font: (orchestral.FONT_MEANINGS[role] | symbolfont.LAYOUT_SPACING.keys()) & symbolfont.KNOWN_GLYPHS
            for font, role in orchestral.roles(document).items()
        }
    return {font: set(symbolfont.LEAD_SHEET_GLYPHS) for font in symbolfont.font_map(document)}


def test_every_source_music_glyph_has_a_decoder_entry() -> None:
    folders = [pathlib.Path(folder) for folder in os.environ["MUSE_SOURCES"].split(os.pathsep)]
    assert {folder.name for folder in folders} == {
        "DinhDung",
        "ThaiHoc",
        "ThanhHung",
        "Orchestral",
        "Audio",
        "HoQuangHieu",
    }
    known = {"leland": leland.KNOWN, "bravura": bravura.KNOWN_GLYPHS, "symbolfont": symbolfont.KNOWN_GLYPHS}
    seen: dict[str, set[int]] = {name: set() for name in known}
    missing = []
    for folder in folders:
        assert folder.is_dir(), folder
        for path in sorted(folder.rglob("*.pdf")):
            decoder = song.encoding(path)
            document = pdftext.read(str(path))
            roles = music_fonts(path, document, decoder)
            for span in music_spans(document):
                font = span["font"]
                if font in roles:
                    codes = {ord(char["c"]) for char in span["chars"]}
                    seen[decoder].update(codes)
                    missing.extend((path.name, font, hex(code)) for code in sorted(codes - roles[font]))
    assert all(seen.values()), seen
    assert 0xE0F6 in seen["leland"], "closing parenthesis positive control absent"
    assert not missing, sorted(set(missing))


HEAD_CASES = [
    (0xE0A8, Fraction(2), "x", None),
    (0xE0C5, Fraction(2), "inverted triangle", "no"),
    (0xE0C7, Fraction(1), "inverted triangle", "yes"),
    (0xE0E1, Fraction(2), "diamond", "no"),
    (0xE0E2, Fraction(1), "diamond", "yes"),
    (leland.BLACK, Fraction(1), "normal", None),
]


def head_score(code: int, length: Fraction) -> Score:
    """Build a parenthesized head through the PDF event reader.

    Returns:
        The decoded score.

    """
    content = [(0xE0F5, 18.0, 100.0), (code, 20.0, 100.0), (0xE0F6, 27.0, 100.0)]
    bar = Bar(1, 0, 0.0, 100.0, length)
    flags = []
    bar.voices = leland.read_events(bar, leland.Reading(content, 100.0, 2.5, [], [], 0), flags)
    assert not flags
    return Score([bar], [], [])


@pytest.mark.parametrize(("code", "length", "shape", "filled"), HEAD_CASES)
def test_notehead_kind_duration_and_parentheses_reach_musicxml(
    code: int,
    length: Fraction,
    shape: str,
    filled: str | None,
) -> None:
    score = head_score(code, length)
    head = score.bars[0].voices[0][0].heads[0]
    assert head.parentheses
    root = ET.fromstring(musicxml.write(score))
    node = root.find("part/measure/note/notehead")
    assert node is not None
    assert (node.text, node.get("parentheses"), node.get("filled")) == (shape, "yes", filled)
    assert root.findtext("part/measure/note/duration") == str(length * musicxml.DIV)
    note = root.find("part/measure/note")
    assert note is not None
    imported = writerfile.head_of(note, head.x)
    assert imported is not None
    assert (imported.shape, imported.parentheses) == (head.shape, True)


@pytest.mark.parametrize(
    ("code", "path"),
    [
        (0xE4A3, "articulations/staccato"),
        (0xE56C, "ornaments/inverted-mordent"),
        (0xEAA9, "arpeggiate"),
        (0xEAAD, 'arpeggiate[@direction="up"]'),
    ],
)
def test_printed_marks_reach_musicxml(code: int, path: str) -> None:
    score = head_score(leland.BLACK, Fraction(1))
    bar = score.bars[0]
    reading = leland.Reading([(leland.BLACK, 20.0, 100.0), (code, 16.0, 90.0)], 100.0, 2.5, [], [], 0)
    bar.voices = leland.read_events(bar, reading, score.flags)
    root = ET.fromstring(musicxml.write(score))
    assert root.find("part/measure/note/notations/" + path) is not None
    note = root.find("part/measure/note")
    assert note is not None
    imported = writerfile.event_of(note, musicxml.DIV, Fraction(0), [])
    assert ET.fromstring(musicxml.note_xml(imported, 1)).find("notations/" + path) is not None


def test_double_sharp_and_glissando_reach_musicxml() -> None:
    content = [
        (0xE263, 14.0, 100.0),
        (leland.HALF, 20.0, 100.0),
        (0xEAA4, 32.0, 99.0),
        (0xEAA4, 36.0, 98.0),
        (leland.HALF, 50.0, 95.0),
    ]
    bar = Bar(1, 0, 0.0, 100.0, Fraction(4))
    flags = []
    bar.voices = leland.read_events(bar, leland.Reading(content, 100.0, 2.5, [], [], 0), flags)
    assert not flags
    root = ET.fromstring(musicxml.write(Score([bar], [], [])))
    assert root.findtext("part/measure/note/pitch/alter") == "2"
    assert [node.get("type") for node in root.iter("glissando")] == ["start", "stop"]


@pytest.mark.parametrize(("code", "sign", "octave"), [(0xE052, "G", -1), (0xE069, "percussion", 0)])
def test_clef_pitch_and_sign_reach_musicxml(code: int, sign: str, octave: int) -> None:
    drawn = leland._Drawn(rules=[(80.0, 0.0, 100.0)])
    staff = leland.Staff(80.0, 100.0, [], drawn)
    staff.glyphs = [(code, 10.0, 95.0), (leland.WHOLE, 20.0, 100.0)]
    bar = Bar(1, 0, 0.0, 100.0, Fraction(4))
    sheet = leland._Sheet()
    bar.voices = leland._staff_events(bar, staff, drawn, sheet)
    root = ET.fromstring(musicxml.write(Score([bar], [], [])))
    assert root.findtext("part/measure/attributes/clef/sign") == sign
    assert root.findtext("part/measure/note/pitch/octave") == str(4 + octave)
    assert root.findtext("part/measure/attributes/clef/clef-octave-change") == ("-1" if octave else None)
    imported = writerfile.read(root, "clef")
    restored = ET.fromstring(musicxml.write(imported))
    assert restored.findtext("part/measure/attributes/clef/sign") == sign
    assert restored.findtext("part/measure/attributes/clef/clef-octave-change") == ("-1" if octave else None)


@pytest.mark.musescore
def test_musescore_keeps_parentheses_and_notehead_kinds(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars = []
    for number, (code, length, _, _) in enumerate(HEAD_CASES, 1):
        bar = head_score(code, length).bars[0]
        bar.number = number
        bars.append(bar)
    source = tmp_path / "heads.musicxml"
    target = tmp_path / "roundtrip.musicxml"
    imported = writerfile.read(ET.fromstring(musicxml.write(Score(bars, [], []))), "heads")
    source.write_text(musicxml.write(imported), encoding="utf-8")
    launch.mscore(["-o", str(target), str(source)], timeout=60, check=True)
    heads = ET.parse(target).findall("part/measure/note/notehead")
    assert [(head.text, head.get("parentheses")) for head in heads] == [(case[2], "yes") for case in HEAD_CASES]
    folder = next(
        pathlib.Path(folder)
        for folder in os.environ["MUSE_SOURCES"].split(os.pathsep)
        if pathlib.Path(folder).name == "HoQuangHieu"
    )
    calls = []
    native_decoder = writerfile.decode

    def read_native(path: pathlib.Path) -> Score:
        calls.append(path)
        return native_decoder(path)

    monkeypatch.setattr(writerfile, "decode", read_native)
    for name in ("BanLong-Fm", "ConLaiGiSauConMua-Em", "KhiNaoEmMoiBiet-Cm"):
        path = folder / f"{name}.pdf"
        printed = sum(char["c"] == chr(0xE0F6) for span in music_spans(pdftext.read(str(path))) for char in span["chars"])
        assert printed
        decoded = leland.decode(str(path))
        decoded.minor = True
        written = ET.fromstring(musicxml.write(decoded))
        assert len(written.findall('.//notehead[@parentheses="yes"]')) == printed, name
        parenthesized = next(
            head
            for bar in decoded.bars
            for voice in all_voices(bar)
            for event in voice
            for head in event.heads
            if head.parentheses
        )
        parenthesized.parentheses = False
        repeated = leland.decode(str(path))
        repeated.minor = True
        written = ET.fromstring(musicxml.write(repeated))
        assert len(written.findall('.//notehead[@parentheses="yes"]')) == printed, name
        assert calls.count(path.with_suffix(".mscz")) == 1
