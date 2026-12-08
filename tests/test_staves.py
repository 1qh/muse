"""Every reader of nonlead staves carries every staff in score order."""

import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from muse import audio, musicxml, navigate, oracle, orchestral, piano, port, verify
from muse.model import Bar, Event, Head, Score, Staff, StaffName, Text, all_voices


def staff(number: int) -> Staff:
    """Build a named, sounding staff.

    Returns:
        The staff's voice and text.

    """
    return Staff(
        [[Event(0.0, [Head(0.0, 0.0, "C", number + 3)], Fraction(4))]],
        [Text(0.0, 0.0, [("staff" + chr(ord("a") + number - 1), False, False)], above=True)],
    )


def score_of(count: int) -> Score:
    """Build a score with the requested staff count.

    Returns:
        The score, with matching names and bar staves.

    """
    lead = staff(1)
    bar = Bar(1, 0, 0.0, 400.0, Fraction(4), voices=lead.voices, texts=lead.texts)
    bar.others = [staff(number) for number in range(2, count + 1)]
    return Score([bar], [], [], [StaffName(f"Staff {number}", f"S{number}") for number in range(2, count + 1)])


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_every_staff_reaches_words_pitches_and_musicxml(count: int) -> None:
    score = score_of(count)
    bar = score.bars[0]
    assert len(all_voices(bar)) == count
    assert navigate.signature(bar, 0) == [60 + 12 * number for number in range(count)]
    words = oracle.decoded_words(score)
    assert all(words["staff" + chr(ord("a") + number - 1)] == 1 for number in range(1, count + 1))
    assert sum(words.values()) == count
    root = ET.fromstring(musicxml.write(score))
    parts = root.findall("part")
    assert len(parts) == count
    assert [part.findtext("measure/note/pitch/octave") for part in parts] == [str(number + 4) for number in range(count)]
    assert [part.findtext("measure/direction/direction-type/words") for part in parts] == [
        "staff" + chr(ord("a") + number - 1) for number in range(1, count + 1)
    ]
    problems: list[str] = []
    assert verify._content_problems(score, parts, problems) == (count, 0)
    assert problems == []


def test_a_third_staff_controls_note_checks_and_piano_selection() -> None:
    score = score_of(3)
    bar = score.bars[0]
    bar.voices = []
    bar.others[0].voices = []
    third = bar.others[1]
    third.texts = [Text(0.0, 0.0, [("PIANO ONLY", True, False)], above=True)]
    assert piano.has_notes(bar)
    assert piano.piano_cued(bar)
    assert piano.staff_of([bar]) == 3
    selected = third.voices
    parts = piano.reduce(score)
    assert [part.staff for part in parts] == [3]
    assert bar.voices == selected
    assert bar.others == []
    assert score.others == []


def test_a_piano_cue_on_the_third_staff_picks_it_while_every_staff_sounds() -> None:
    score = score_of(3)
    bar = score.bars[0]
    bar.others[1].texts = [Text(0.0, 0.0, [("Piano", True, False)], above=True)]
    assert piano.staff_of([bar]) == 3


def test_the_only_sounding_staff_is_picked_when_it_is_the_third() -> None:
    score = score_of(3)
    bar = score.bars[0]
    bar.voices = []
    bar.others[0].voices = []
    assert piano.staff_of([bar]) == 3


def test_an_idle_third_staff_lifts_only_its_own_cues() -> None:
    score = score_of(4)
    bar = score.bars[0]
    bar.others[1].voices = []
    port.lift_idle_cues(score)
    assert [text.runs[0][0] for text in bar.texts] == ["staffa", "staffc"]
    assert [len(other.texts) for other in bar.others] == [1, 0, 1]


def test_audio_validation_reaches_the_third_staff() -> None:
    score = score_of(3)
    audio.validate(score)
    score.bars[0].others[1].voices[0][0].nominal = Fraction(3)
    with pytest.raises(ValueError, match="durations sum to 3"):
        audio.validate(score)


def test_ties_close_on_the_third_staff() -> None:
    score = score_of(3)
    first = score.bars[0]
    second = score_of(3).bars[0]
    second.number = 2
    for voice in all_voices(first):
        voice[0].heads[0].tie_start = True
        voice[0].heads[0].alter = 1
    orchestral.close_ties([first, second])
    assert all(voice[0].heads[0].tie_stop for voice in all_voices(second))
    assert all(voice[0].heads[0].alter == 1 for voice in all_voices(second))
