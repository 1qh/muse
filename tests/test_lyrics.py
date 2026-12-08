"""Per-note syllables survive writing and event transformations."""

import copy
import dataclasses
import pathlib
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest

from muse import bravura, chordseat, leland, musicxml, orchestral, piano, port, symbolfont
from muse.model import Bar, Event, Head, Lyric, Score, Staff, StaffName, Text


def sung(text: str = "la", syllabic: str = "single") -> Event:
    return Event(10.0, [Head(10.0, 0.0, "C", 5)], Fraction(2), lyric=Lyric(text, syllabic))


def measure(number: int, events: list[Event]) -> Bar:
    return Bar(number, 0, 0.0, 100.0, Fraction(4), voices=[events])


@pytest.mark.parametrize("syllabic", ["single", "begin", "middle", "end"])
def test_writer_emits_exact_lyric_after_notations(syllabic: str) -> None:
    event = sung("Sing", syllabic)
    event.fermata = True
    assert musicxml.note_xml(event, 1) == (
        "<note><pitch><step>C</step><octave>5</octave></pitch><duration>96</duration>"
        "<voice>1</voice><type>half</type><notations><fermata/></notations>"
        f'<lyric number="1"><syllabic>{syllabic}</syllabic><text>Sing</text></lyric></note>'
    )


def test_chord_lyric_is_on_first_head_only() -> None:
    event = sung()
    event.heads.append(Head(10.0, 4.0, "E", 5))
    notes = ET.fromstring(f"<notes>{musicxml.note_xml(event, 1)}</notes>").findall("note")
    assert [note.findtext("lyric/text") for note in notes] == ["la", None]
    assert len(notes[0].findall("lyric")) == 1
    assert notes[1].find("chord") is not None


def test_lyric_text_is_escaped_without_changing_syllable() -> None:
    event = sung("Đêm & <you>")
    xml = musicxml.note_xml(event, 1)
    assert "<text>Đêm &amp; &lt;you&gt;</text>" in xml
    assert event.lyric is not None
    assert ET.fromstring(xml).findtext("lyric/text") == event.lyric.text


def test_lyric_defaults_and_unknown_role() -> None:
    assert Event(0.0, [], Fraction(4)).lyric is None
    assert Lyric("la").syllabic == "single"
    with pytest.raises(ValueError, match="unknown syllabic role"):
        Lyric("la", "unknown")
    lyric = Lyric("la")
    field = dataclasses.fields(Lyric)[0].name
    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(lyric, field, "lost")


def test_writer_refuses_lyric_on_rest() -> None:
    event = sung()
    event.heads = []
    with pytest.raises(ValueError, match="lyric requires a notehead"):
        musicxml.note_xml(event, 1)


@pytest.mark.parametrize("decoder", ["bravura", "leland", "symbolfont"])
@pytest.mark.parametrize("labelled", [0, 1])
def test_chord_merge_keeps_each_syllable_event(decoder: str, labelled: int) -> None:
    events = [sung("first"), sung("second")]
    events[1 - labelled].lyric = None
    if decoder == "bravura":
        merged = bravura._merge_chords(events)
    elif decoder == "leland":
        merged = leland._merge_chords(events, {})
    else:
        merged = symbolfont._merge_chords(events)
    assert len(merged) == 2
    assert merged[labelled] is events[labelled]
    assert merged[labelled].lyric == Lyric("first" if labelled == 0 else "second")
    assert [len(event.heads) for event in merged] == [1, 1]


def test_voice_split_and_tie_closure_keep_syllables() -> None:
    first, second = sung("hello", "begin"), sung("lo", "end")
    first.stem, second.stem = "up", "down"
    split = symbolfont.stem_split([first, second], Fraction(2))
    assert split == ([first], [second])
    first.heads[0].tie_start = True
    bars = [measure(1, [first, second])]
    orchestral.close_ties(bars)
    assert second.heads[0].tie_stop
    assert [event.lyric for event in bars[0].voices[0]] == [Lyric("hello", "begin"), Lyric("lo", "end")]


def test_event_copies_keep_lyric() -> None:
    event = sung("copy")
    assert copy.deepcopy(event).lyric == event.lyric
    assert dataclasses.replace(event, onset=Fraction(2)).lyric == event.lyric


def test_voice_assignment_cannot_drop_stemless_syllable() -> None:
    up = Event(10.0, [Head(10.0, 0.0, "C", 5)], Fraction(4), stem="up")
    down = Event(10.0, [Head(10.0, 8.0, "E", 4)], Fraction(4), stem="down")
    free = sung("stay")
    flags = []
    voices = leland.split_voices(measure(1, []), [up, down, free], flags)
    assert any(event is free for voice in voices for event in voice)
    assert free.lyric == Lyric("stay")
    assert flags


def test_piano_keeps_lyric_on_retained_staff() -> None:
    event = sung()
    score = Score([measure(1, [event, sung("last")])], [], [])
    piano.reduce(score)
    assert score.bars[0].voices[0][0] is event
    assert event.lyric == Lyric("la")


def test_piano_refuses_to_empty_sung_bar_before_mutating() -> None:
    bar = measure(1, [sung(), sung("last")])
    bar.texts = [Text(0.0, 0.0, [("Verse: la", False, False)], above=True)]
    score = Score([bar], [], [])
    original = copy.deepcopy(score)
    with pytest.raises(ValueError, match="piano reduction would remove a sung syllable"):
        piano.reduce(score)
    assert score == original
    with pytest.raises(ValueError, match="piano reduction would remove a sung syllable"):
        piano.empty_bar(bar)
    assert score == original


def test_piano_refuses_to_discard_other_staff_lyric() -> None:
    bar = measure(1, [sung(), sung("last")])
    bar.others = [Staff([[Event(10.0, [Head(10.0, 0.0, "E", 4)], Fraction(4))]])]
    bar.others[0].texts = [Text(0.0, 0.0, [("piano", False, False)], above=True)]
    score = Score([bar], [], [], others=[StaffName()])
    original = copy.deepcopy(score)
    with pytest.raises(ValueError, match="keep its vocal staff"):
        piano.reduce(score)
    assert score == original


@pytest.mark.musescore
def test_three_syllables_survive_port_import(tmp_path: pathlib.Path) -> None:
    first, second, third = sung("hello", "begin"), sung("lo", "end"), sung("world")
    second.x, second.onset = 50.0, Fraction(2)
    third.nominal = Fraction(4)
    bars = [measure(1, [first, second]), measure(2, [third])]
    bars[0].key, bars[0].time = 0, (4, 4)
    score = Score(bars, [], [], minor=False)
    style = port.styled(tmp_path, "lyrics.mss", "Lyrics", port.Sizing(1.15, port.BASE_DISTANCE))
    imported = port.imported(score, tmp_path, "lyrics", style, clear=False)
    root = ET.fromstring(chordseat.score_text(imported)[1])
    measures = root.findall(".//Staff/Measure")
    assert len(measures) == 2
    assert [lyric.findtext("text") for lyric in root.findall(".//Lyrics")] == ["hello", "lo", "world"]
    assert [lyric.findtext("syllabic", "single") for lyric in root.findall(".//Lyrics")] == ["begin", "end", "single"]
    assert [[lyric.findtext("text") for lyric in bar.findall(".//Lyrics")] for bar in measures] == [
        ["hello", "lo"],
        ["world"],
    ]
