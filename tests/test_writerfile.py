"""Read a writer's own MuseScore file from its MusicXML export into the score model."""

import json
import pathlib
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from muse import musicxml, song, writerfile
from muse.audio import TimedChord
from muse.model import Bar, Score


def measure(notes: str) -> str:
    return (
        "<measure number='1'><attributes><divisions>1</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{notes}</measure>"
    )


WHOLE = (
    "<note><pitch><step>{step}</step><octave>4</octave></pitch>"
    "<duration>4</duration><voice>1</voice><type>whole</type></note>"
)


def test_a_second_part_of_1_staff_reads_as_the_second_staff() -> None:
    root = ET.fromstring(
        "<score-partwise>"
        f"<part id='P1'>{measure(WHOLE.format(step='C'))}</part>"
        f"<part id='P2'>{measure(WHOLE.format(step='G'))}</part>"
        "</score-partwise>",
    )
    score = writerfile.read(root, "fixture")
    assert score.has_second_staff
    bar = score.bars[0]
    assert [head.step for voice in bar.voices for event in voice for head in event.heads] == ["C"]
    assert [head.step for voice in bar.voices2 for event in voice for head in event.heads] == ["G"]


SEXTUPLET_NOTE = (
    "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice>"
    "<type>16th</type><time-modification><actual-notes>6</actual-notes><normal-notes>4</normal-notes>"
    "</time-modification>{notations}</note>"
)


def test_a_tuplet_keeps_the_writer_s_grouping() -> None:
    first = SEXTUPLET_NOTE.format(notations="<notations><tuplet type='start'/></notations>")
    middle = SEXTUPLET_NOTE.format(notations="")
    last = SEXTUPLET_NOTE.format(notations="<notations><tuplet type='stop'/></notations>")
    rest = "<note><rest/><duration>{d}</duration><voice>1</voice><type>{t}</type></note>"
    notes = first + middle * 4 + last + rest.format(d=2, t="eighth") + rest.format(d=8, t="half")
    divided = measure(notes).replace("<divisions>1</divisions>", "<divisions>4</divisions>")
    score = writerfile.read(ET.fromstring(f"<score-partwise><part id='P1'>{divided}</part></score-partwise>"), "fixture")
    score.minor = False
    written = ET.fromstring(musicxml.write(score).encode())
    kinds = [tuplet.get("type") for tuplet in written.iter("tuplet")]
    assert kinds == ["start", "stop"]


def test_a_third_part_is_refused_by_name() -> None:
    parts = "".join(f"<part id='P{n}'>{measure(WHOLE.format(step='C'))}</part>" for n in (1, 2, 3))
    with pytest.raises(writerfile.WriterFileError, match="3 parts"):
        writerfile.read(ET.fromstring(f"<score-partwise>{parts}</score-partwise>"), "fixture")


def test_corrections_move_a_mistyped_chord_and_add_an_unprinted_fine(tmp_path: pathlib.Path) -> None:
    source = tmp_path / "Song-Am.mscz"
    entries = [
        {"bar": 1, "kind": "chord-onset", "index": 1, "onset": "1", "evidence": "a missed Space"},
        {"bar": 1, "kind": "sign", "sign": "fine", "evidence": "the recording ends here"},
    ]
    (tmp_path / song.CORRECTIONS_FILE).write_text(json.dumps({"Song-Am": entries}), encoding="utf-8")
    chords = [TimedChord(0.0, "D", 1, "m", None, 0, Fraction(0)), TimedChord(0.0, "D", 1, "sus", None, 0, Fraction(0))]
    bar = Bar(1, 0, 0.0, 400.0, Fraction(4), chords=list(chords))
    song.apply_corrections(source, Score([bar], [], []))
    assert [chord.onset for chord in chords] == [Fraction(0), Fraction(1)]
    assert bar.fine
    assert bar.unprinted == {"fine"}


def test_a_bare_ampersand_is_escaped_and_every_entity_kept() -> None:
    text = 'font-family="UTM A&S Graceland" a &amp; b &#38; c &#x26; d &lt;'
    assert writerfile.escaped_ampersands(text) == 'font-family="UTM A&amp;S Graceland" a &amp; b &#38; c &#x26; d &lt;'
