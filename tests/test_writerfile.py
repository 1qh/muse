"""Read a writer's own MuseScore file from its MusicXML export into the score model."""

import xml.etree.ElementTree as ET

import pytest

from muse import writerfile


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


def test_a_third_part_is_refused_by_name() -> None:
    parts = "".join(f"<part id='P{n}'>{measure(WHOLE.format(step='C'))}</part>" for n in (1, 2, 3))
    with pytest.raises(writerfile.WriterFileError, match="3 parts"):
        writerfile.read(ET.fromstring(f"<score-partwise>{parts}</score-partwise>"), "fixture")


def test_a_bare_ampersand_is_escaped_and_every_entity_kept() -> None:
    text = 'font-family="UTM A&S Graceland" a &amp; b &#38; c &#x26; d &lt;'
    assert writerfile.escaped_ampersands(text) == 'font-family="UTM A&amp;S Graceland" a &amp; b &#38; c &#x26; d &lt;'
