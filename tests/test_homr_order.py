"""Independent readings compare musical order across parts and voices."""

import pathlib
from fractions import Fraction

import pymupdf
import pytest

from muse import fullcheck, gate
from muse.model import Bar, Event, Head, Orchestra, Part, Score


def note(step: str, voice: int = 1) -> str:
    return f"<note><pitch><step>{step}</step></pitch><duration>1</duration><voice>{voice}</voice></note>"


@pytest.mark.parametrize("reverse_parts", [False, True])
def test_homr_orders_bars_then_parts_then_voices(tmp_path: pathlib.Path, *, reverse_parts: bool) -> None:
    parts = [
        '<part id="P1">'
        + "".join(
            f'<measure number="{bar}">{note("G", 2)}<backup><duration>1</duration></backup>'
            f"{note('C')}{note('D')}</measure>"
            for bar in range(20, 28)
        )
        + "</part>",
        '<part id="P2">'
        + "".join(f'<measure number="{bar}">{note("A")}{note("B")}</measure>' for bar in range(20, 28))
        + "</part>",
    ]
    reading = tmp_path / "reading.musicxml"
    reading.write_text(
        '<score-partwise><part-list><score-part id="P1"/><score-part id="P2"/></part-list>'
        + "".join(reversed(parts) if reverse_parts else parts)
        + "</score-partwise>",
    )
    assert gate.musicxml_letters(reading) == ["C", "D", "G", "A", "B"] * 8


def test_homr_orders_staff_before_voice_and_counts_chords_once(tmp_path: pathlib.Path) -> None:
    reading = tmp_path / "reading.musicxml"
    reading.write_text(
        "<score><note><pitch><step>G</step></pitch><duration>1</duration><staff>2</staff></note>"
        "<backup><duration>1</duration></backup>"
        + note("C", 2)
        + "<backup><duration>1</duration></backup>"
        + note("D")
        + "<note><chord/><pitch><step>F</step></pitch></note>"
        + "<note><grace/><pitch><step>B</step></pitch></note></score>",
    )
    assert gate.musicxml_letters(reading) == ["F", "C", "G"]


def test_homr_orders_model_events_by_onset(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source.pdf"
    document = pymupdf.open()
    document.new_page()
    document.save(source)
    reading = tmp_path / "reading.musicxml"
    reading.write_text("<score>" + note("C") + note("D") + note("E") + "</score>")
    monkeypatch.setattr(gate, "homr_command", lambda: "homr")
    monkeypatch.setattr(gate, "homr_reading", lambda *_: reading)
    events = [
        Event(float(onset), [Head(0.0, 0.0, step, 5)], Fraction(1), onset=Fraction(onset))
        for onset, step in [(2, "E"), (1, "D"), (0, "C")]
    ]
    score = Score([Bar(1, 0, 0.0, 1.0, Fraction(4), voices=[events])], [], [])
    assert gate.homr_findings(source, score, tmp_path) == ([], "homr agrees on 100%; differs near bars []")


def test_full_score_homr_uses_the_same_bar_order(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    reading = tmp_path / "reading.musicxml"
    reading.write_text("<score>" + note("C") + note("G") + note("D") + note("A") + "</score>")
    monkeypatch.setattr(gate, "homr_command", lambda: "homr")
    monkeypatch.setattr(gate, "homr_reading", lambda *_: reading)
    parts = []
    for name, steps in [("Lead", ["C", "D"]), ("Other", ["G", "A"])]:
        bars = [
            Bar(
                number,
                0,
                0.0,
                1.0,
                Fraction(4),
                voices=[[Event(0.0, [Head(0.0, 0.0, step, 5)], Fraction(4))]],
            )
            for number, step in enumerate(steps, 1)
        ]
        parts.append(Part(name, name, 1, None, 0, bars))
    assert fullcheck.homr_problems(tmp_path / "source.pdf", Orchestra(parts), tmp_path) == (
        [],
        "homr agrees on 100%; differs near bars []",
    )
