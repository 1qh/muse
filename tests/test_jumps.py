"""Jumps: every jump the model holds is written as a word the import keeps and read back as MuseScore's own element."""

import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from muse import jumps, musicxml, navigate, writerfile
from muse.audio import TimedChord
from muse.model import Bar, Score


def bars(count: int) -> list[Bar]:
    return [Bar(number, 0, 0.0, 1.0, Fraction(4)) for number in range(1, count + 1)]


@pytest.mark.parametrize(
    ("change", "target", "until", "continue_at"),
    [
        ({"dal_segno": True, "jump_to": "segno", "jump_until": "coda"}, "segno", "coda", "codab"),
        ({"dal_segno": True, "jump_to": "segno2", "jump_until": "fine"}, "segno2", "fine", ""),
        ({"dal_segno": True, "jump_to": "segno1", "jump_until": None}, "segno1", "", ""),
        ({"da_capo": True, "jump_to": "start", "jump_until": "fine"}, "start", "fine", ""),
        ({"da_capo": True, "jump_to": "start", "jump_until": None}, "start", "", ""),
    ],
)
def test_every_jump_round_trips_to_its_own_element(
    change: dict[str, object],
    target: str,
    until: str,
    continue_at: str,
) -> None:
    bar = bars(1)[0]
    for name, value in change.items():
        setattr(bar, name, value)
    element = jumps.jump_word(musicxml.jump_word_of(bar))
    assert element is not None
    assert f"<jumpTo>{target}</jumpTo>" in element
    assert f"<playUntil>{until}</playUntil>" in element
    assert f"<continueAt>{continue_at}</continueAt>" in element


def test_a_numbered_segno_and_fine_become_labelled_markers_and_other_words_stay_text() -> None:
    assert "<label>segno2</label>" in (jumps.jump_word("Segno2") or "")
    assert "<markerType>fine</markerType>" in (jumps.jump_word("Fine") or "")
    for word in ("Fine print", "D.S. fill", "Segno", "Coda"):
        assert jumps.jump_word(word) is None


def test_an_unprinted_sign_stays_hidden_when_it_becomes_an_element() -> None:
    hidden = "<StaffText><visible>0</visible><text>Fine</text></StaffText>"
    text = f"<Measure><voice>{hidden}<Chord/></voice></Measure>"
    rewritten = jumps.rewrite(text, {}, jumps.sign_marker)
    assert "<Marker><visible>0</visible>" in rewritten
    plain = "<Measure><voice><StaffText><text>Fine</text></StaffText></voice></Measure>"
    shown = jumps.rewrite(plain, {}, jumps.sign_marker)
    assert "<Marker><style>" in shown


def test_a_writer_file_chord_inside_a_held_note_keeps_its_offset() -> None:
    measure = ET.fromstring(
        "<score-partwise><part id='P1'><measure number='1'><attributes><divisions>4</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        "<harmony><root><root-step>F</root-step></root><kind text='sus'>suspended-fourth</kind></harmony>"
        "<harmony><root><root-step>F</root-step></root><kind text=''>major</kind><offset>8</offset></harmony>"
        "<note><pitch><step>F</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice>"
        "<type>whole</type></note></measure></part></score-partwise>",
    )
    chords = writerfile.read(measure, "fixture").bars[0].chords
    timed = [chord for chord in chords if isinstance(chord, TimedChord)]
    assert len(timed) == len(chords)
    assert [chord.onset for chord in timed] == [Fraction(0), Fraction(2)]


def test_the_walk_follows_da_capo_numbered_segnos_and_fine() -> None:
    score = Score(bars(6), [], [])
    score.bars[1].fine = True
    score.bars[5].da_capo, score.bars[5].jump_to = True, "start"
    assert navigate.expected_order(score) == [1, 2, 3, 4, 5, 6, 1, 2]
    numbered = Score(bars(6), [], [])
    numbered.bars[1].segno, numbered.bars[1].segno_label = True, "segno1"
    numbered.bars[3].segno, numbered.bars[3].segno_label = True, "segno2"
    numbered.bars[5].dal_segno, numbered.bars[5].jump_to = True, "segno2"
    assert navigate.expected_order(numbered) == [1, 2, 3, 4, 5, 6, 4, 5, 6]
