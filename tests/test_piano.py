"""The piano sheet, chord timing, song folders and what a saved score holds."""

import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction
from pathlib import Path
from typing import TypedDict, Unpack

import pytest

from muse import gate, layout, musicxml, piano, port, scorefile, verify
from muse.model import Bar, Chord, Event, Head, Score, Staff, StaffName, Text
from muse.song import Song


class BarExtras(TypedDict, total=False):
    """Name the bar fields a test may set."""

    rehearsal: list[str]
    texts: list[Text]
    others: list[Staff]
    chords: list[Chord]
    time: tuple[int, int]


def note(x: float = 1.0, length: Fraction = Fraction(4)) -> Event:
    return Event(x, [Head(x, 0.0, "C", 5)], length)


def bar(number: int, **kw: Unpack[BarExtras]) -> Bar:
    return Bar(number, 0, 0.0, 100.0, Fraction(4), voices=[[note()]], **kw)


def rest(number: int, **kw: Unpack[BarExtras]) -> Bar:
    return Bar(number, 0, 0.0, 100.0, Fraction(4), voices=[[Event(0.0, [], Fraction(4), bar_rest=True)]], **kw)


def lyric(words: str) -> Text:
    label, rest_of = words.split(":")
    return Text(0.0, 0.0, [(label + ": ", True, True), (rest_of, False, True)], above=False)


def song_score() -> Score:
    bars = [
        bar(1),
        bar(2),
        rest(3, rehearsal=["A"], texts=[lyric("Verse1: one two three four five six")]),
        bar(4),
        bar(5, rehearsal=["Interlude"]),
        bar(6),
        bar(7, rehearsal=["B"], texts=[lyric("Chorus: la la la la la la")]),
        bar(8),
        bar(9, rehearsal=["C"], texts=[lyric("Chorus: la la la la la la")]),
        bar(10),
        bar(11),
        bar(12),
    ]
    bars[8].rehearsal = []
    bars[7].dal_segno = True
    return Score(bars, [], [])


def test_parts_are_named_by_where_they_fall() -> None:
    found = {(p.name, p.first, p.last) for p in piano.parts(song_score())}
    assert ("intro", 1, 2) in found
    assert ("interlude", 5, 6) in found
    assert ("outro", 11, 12) in found


def test_a_last_section_with_no_twin_leaves_an_outro() -> None:
    bars = [
        bar(1),
        rest(2, rehearsal=["A"], texts=[lyric("Verse1: a b")]),
        rest(3),
        rest(4, texts=[lyric("Chorus-b: c d")]),
        rest(5),
        bar(6),
        bar(7),
    ]
    assert [(p.name, p.first, p.last) for p in piano.parts(Score(bars, [], []))] == [("intro", 1, 1), ("outro", 6, 7)]


def test_sung_bars_lose_notes_and_kept_bars_keep_them() -> None:
    score = song_score()
    piano.reduce(score)
    assert score.bars[0].voices[0][0].heads
    assert not score.bars[3].voices[0][0].heads
    assert score.bars[3].voices[0][0].hidden
    assert score.bars[4].voices[0][0].heads


def test_second_staff_goes_and_a_piano_cue_chooses_it() -> None:
    score = Score(
        [
            bar(1, others=[Staff([[note()]], [Text(0.0, 0.0, [("PIANO ONLY", True, False)], above=False)])]),
            rest(2, others=[Staff()], rehearsal=["A"], texts=[lyric("Verse1: a b")]),
        ],
        [],
        [],
        others=[StaffName()],
    )
    score.bars[0].voices = [[Event(1.0, [], Fraction(4))]]
    found = piano.reduce(score)
    assert found[0].staff == 2
    assert not score.others
    assert score.bars[0].others == []
    assert score.bars[0].voices[0][0].heads
    assert [t.runs[0][0] for t in score.bars[0].texts] == ["PIANO ONLY"]


def test_top_staff_is_kept_without_a_cue() -> None:
    assert piano.staff_of([bar(1, others=[Staff([[note()]])])]) == 1


def test_hint_lyric_is_shortened_and_its_label_stays() -> None:
    text = lyric("Verse1: one two three four five six")
    piano.shorten(text)
    whole = "".join(run[0] for run in text.runs)
    assert whole.startswith("Verse1:")
    assert "four" in whole
    assert "five" not in whole


def test_a_label_printed_apart_from_its_colon_stays() -> None:
    text = Text(
        0.0,
        0.0,
        [("Chorus", False, False), (": ", False, False), ("one two three four five six", False, False)],
        above=False,
    )
    piano.shorten(text)
    whole = "".join(run[0] for run in text.runs)
    assert whole.startswith(" Chorus")
    assert "four" in whole
    assert "five" not in whole


def test_a_plain_cue_is_never_shortened() -> None:
    text = Text(0.0, 0.0, [("one two three four five six seven", False, False)], above=False)
    piano.shorten(text)
    assert text.runs[0][0] == "one two three four five six seven"


def test_a_tie_into_an_emptied_bar_is_removed() -> None:
    first = bar(1)
    first.voices[0][0].heads[0].tie_start = True
    second = bar(2)
    second.voices[0][0].heads[0].tie_stop = True
    second.rehearsal = ["A"]
    second.texts = [lyric("Verse1: a b")]
    score = Score([first, second], [], [])
    piano.reduce(score)
    assert not score.bars[0].voices[0][0].heads[0].tie_start


def test_a_kept_tie_stays() -> None:
    first, second = bar(1), bar(2)
    first.voices[0][0].heads[0].tie_start = True
    second.voices[0][0].heads[0].tie_stop = True
    score = Score([first, second], [], [])
    piano.clean_ties(score)
    assert score.bars[0].voices[0][0].heads[0].tie_start


@pytest.mark.parametrize(
    ("count", "length", "time", "want"),
    [
        (1, Fraction(4), (4, 4), [Fraction(0)]),
        (2, Fraction(4), (4, 4), [Fraction(0), Fraction(2)]),
        (2, Fraction(2), (2, 4), [Fraction(0), Fraction(1)]),
        (4, Fraction(2), (2, 4), [Fraction(0), Fraction(1, 2), Fraction(1), Fraction(3, 2)]),
        (2, Fraction(3), (6, 8), [Fraction(0), Fraction(3, 2)]),
        (3, Fraction(4), (4, 4), [Fraction(0), Fraction(1), Fraction(3)]),
    ],
)
def test_chords_of_an_empty_bar_land_on_real_beats(
    count: int,
    length: Fraction,
    time: tuple[int, int],
    want: list[Fraction],
) -> None:
    assert musicxml.empty_bar_onsets(count, length, time) == want


def chord(x: float) -> Chord:
    return Chord(x, "C", 0, "")


REST_CHORD_BAR_NUMBER = 1
REST_CHORD_PAGE = 0
REST_CHORD_LEFT = 0.0
REST_CHORD_RIGHT = 600.0
REST_CHORD_LENGTH = Fraction(4)
REST_CHORD_TIME = (4, 4)
REST_CHORD_START = Fraction(0)
REST_CHORD_QUARTER = Fraction(1)
REST_CHORD_HALF = Fraction(2)
REST_CHORD_THREE_QUARTERS = Fraction(3)
REST_CHORD_DOTTED_QUARTER = Fraction(3, 2)
REST_CHORD_EIGHTH = Fraction(1, 2)
REST_CHORD_HALF_QUARTERS = (
    (489.0, REST_CHORD_HALF, REST_CHORD_START),
    (520.0, REST_CHORD_QUARTER, REST_CHORD_HALF),
    (548.0, REST_CHORD_QUARTER, REST_CHORD_THREE_QUARTERS),
)
REST_CHORD_DOTTED_EIGHTH_HALF = (
    (82.0, REST_CHORD_DOTTED_QUARTER, REST_CHORD_START),
    (100.0, REST_CHORD_EIGHTH, REST_CHORD_DOTTED_QUARTER),
    (120.0, REST_CHORD_HALF, REST_CHORD_HALF),
)
REST_CHORD_TWO_HALVES = (
    (82.0, REST_CHORD_HALF, REST_CHORD_START),
    (120.0, REST_CHORD_HALF, REST_CHORD_HALF),
)
REST_CHORD_SHIFTED_X = 110.0
REST_CHORD_BETWEEN_X = 515.0
REST_CHORD_DUPLICATE_X = 490.0
REST_CHORD_HALF_QUARTER_XS = tuple(x for x, _, _ in REST_CHORD_HALF_QUARTERS)
REST_CHORD_DOTTED_XS = (82.0, 100.0)
REST_CHORD_HALF_XS = (82.0, REST_CHORD_SHIFTED_X)
REST_CHORD_EXPECTED_THREE = [REST_CHORD_START, REST_CHORD_HALF, REST_CHORD_THREE_QUARTERS]
REST_CHORD_EVEN_THREE = [REST_CHORD_START, REST_CHORD_QUARTER, REST_CHORD_THREE_QUARTERS]
REST_CHORD_SAVED_WRONG = (
    "<Harmony><root>14</root></Harmony><Rest><durationType>quarter</durationType></Rest>"
    "<Harmony><root>14</root></Harmony><Rest><durationType>half</durationType></Rest>"
    "<Harmony><root>14</root></Harmony><Rest><durationType>quarter</durationType></Rest>"
)
REST_CHORD_SAVED_RIGHT = (
    "<Harmony><root>14</root></Harmony><Rest><durationType>half</durationType></Rest>"
    "<Harmony><root>14</root></Harmony><Rest><durationType>quarter</durationType></Rest>"
    "<Harmony><root>14</root></Harmony><Rest><durationType>quarter</durationType></Rest>"
)
REST_CHORD_SAVED_DUPLICATE = (
    "<Harmony><root>14</root></Harmony><Harmony><root>14</root></Harmony>"
    "<Rest><durationType>half</durationType></Rest><Harmony><root>14</root></Harmony>"
)
REST_CHORD_SAVED_OUTSIDE = (
    "<Harmony><root>14</root></Harmony><Rest><durationType>half</durationType></Rest>"
    "<Harmony><root>14</root></Harmony><Rest><durationType>half</durationType></Rest>"
    "<Harmony><root>14</root></Harmony>"
)
REST_CHORD_SAVED_REVERSED = (
    "<Rest><durationType>half</durationType></Rest><Harmony><root>14</root></Harmony>"
    "<location><fractions>-1/2</fractions></location><Harmony><root>14</root></Harmony>"
    "<Rest><durationType>quarter</durationType></Rest><Harmony><root>14</root></Harmony>"
)


def written_rest_bar(shape: tuple[tuple[float, Fraction, Fraction], ...], positions: tuple[float, ...]) -> Bar:
    return Bar(
        REST_CHORD_BAR_NUMBER,
        REST_CHORD_PAGE,
        REST_CHORD_LEFT,
        REST_CHORD_RIGHT,
        REST_CHORD_LENGTH,
        chords=[chord(x) for x in positions],
        voices=[[Event(x, [], length, onset=onset) for x, length, onset in shape]],
    )


@pytest.mark.parametrize(
    ("shape", "positions", "expected"),
    [
        (REST_CHORD_HALF_QUARTERS, REST_CHORD_HALF_QUARTER_XS, REST_CHORD_EXPECTED_THREE),
        (
            REST_CHORD_DOTTED_EIGHTH_HALF,
            REST_CHORD_DOTTED_XS,
            [REST_CHORD_START, REST_CHORD_DOTTED_QUARTER],
        ),
        (REST_CHORD_TWO_HALVES, REST_CHORD_HALF_XS, [REST_CHORD_START, REST_CHORD_HALF]),
    ],
    ids=["half-quarter-quarter", "dotted-quarter-eighth-half", "half-half-shifted"],
)
def test_chords_follow_the_nearest_written_rests(
    shape: tuple[tuple[float, Fraction, Fraction], ...],
    positions: tuple[float, ...],
    expected: list[Fraction],
) -> None:
    held = written_rest_bar(shape, positions)
    assert [onset for onset, _ in musicxml.chord_onsets(held, REST_CHORD_TIME)] == expected


def test_three_chords_over_a_whole_bar_rest_keep_the_even_spread() -> None:
    held = rest(REST_CHORD_BAR_NUMBER, chords=[chord(x) for x in REST_CHORD_HALF_QUARTER_XS])
    assert [onset for onset, _ in musicxml.chord_onsets(held, REST_CHORD_TIME)] == REST_CHORD_EVEN_THREE


def test_chords_sharing_a_written_rest_fall_back_to_the_even_spread() -> None:
    positions = (
        next(iter(REST_CHORD_HALF_QUARTER_XS)),
        REST_CHORD_DUPLICATE_X,
        next(reversed(REST_CHORD_HALF_QUARTER_XS)),
    )
    held = written_rest_bar(REST_CHORD_HALF_QUARTERS, positions)
    assert [onset for onset, _ in musicxml.chord_onsets(held, REST_CHORD_TIME)] == REST_CHORD_EVEN_THREE


@pytest.mark.parametrize(
    ("position", "expected"),
    [
        (next(iter(REST_CHORD_HALF_QUARTER_XS)), REST_CHORD_START),
        (next(reversed(REST_CHORD_HALF_QUARTER_XS)), REST_CHORD_THREE_QUARTERS),
        (REST_CHORD_BETWEEN_X, REST_CHORD_START),
    ],
)
def test_a_lone_chord_uses_the_written_rest_only_exactly_in_the_second_half(position: float, expected: Fraction) -> None:
    held = written_rest_bar(REST_CHORD_HALF_QUARTERS, (position,))
    assert [onset for onset, _ in musicxml.chord_onsets(held, REST_CHORD_TIME)] == [expected]


NOTE_CHORD_BAR_NUMBER = 1
NOTE_CHORD_PAGE = 0
NOTE_CHORD_LEFT = 0.0
NOTE_CHORD_RIGHT = 60.0
NOTE_CHORD_LENGTH = Fraction(4)
NOTE_CHORD_TIME = (4, 4)
NOTE_CHORD_START = Fraction(0)
NOTE_CHORD_HALF_BEAT = Fraction(1, 2)
NOTE_CHORD_QUARTER = Fraction(1)
NOTE_CHORD_HALF = Fraction(2)
NOTE_CHORD_THREE_QUARTERS = Fraction(3)
NOTE_CHORD_DOTTED_QUARTER = Fraction(3, 2)
NOTE_CHORD_REMAINDER = NOTE_CHORD_LENGTH - NOTE_CHORD_DOTTED_QUARTER
NOTE_CHORD_FIRST_X = 10.0
NOTE_CHORD_MIDDLE_X = 30.0
NOTE_CHORD_OFFSET = 32.0
NOTE_CHORD_SECOND_X = NOTE_CHORD_FIRST_X + NOTE_CHORD_OFFSET
NOTE_CHORD_HEAD_Y = 0.0
NOTE_CHORD_OCTAVE = 5
NOTE_CHORD_WHOLE = ((NOTE_CHORD_FIRST_X, NOTE_CHORD_LENGTH, NOTE_CHORD_START),)
NOTE_CHORD_DOTTED = (
    (NOTE_CHORD_FIRST_X, NOTE_CHORD_DOTTED_QUARTER, NOTE_CHORD_START),
    (NOTE_CHORD_SECOND_X, NOTE_CHORD_REMAINDER, NOTE_CHORD_DOTTED_QUARTER),
)
NOTE_CHORD_LATE_ANCHOR = (
    (NOTE_CHORD_FIRST_X, NOTE_CHORD_HALF, NOTE_CHORD_START),
    (NOTE_CHORD_MIDDLE_X, NOTE_CHORD_HALF, NOTE_CHORD_HALF),
)
NOTE_CHORD_EARLY_ANCHOR = (
    (NOTE_CHORD_FIRST_X, NOTE_CHORD_QUARTER, NOTE_CHORD_START),
    (NOTE_CHORD_RIGHT, NOTE_CHORD_THREE_QUARTERS, NOTE_CHORD_QUARTER),
)
NOTE_CHORD_SOURCE_G_X = 404.0
NOTE_CHORD_SOURCE_G_NOTE_X = 405.0
NOTE_CHORD_SOURCE_D_X = 497.0
NOTE_CHORD_SOURCE_EM_X = 108.0
NOTE_CHORD_SOURCE_ESUS_X = 496.0
NOTE_CHORD_SOURCE_ESUS_NOTE_X = 507.0


@pytest.mark.parametrize(
    ("shape", "positions", "expected"),
    [
        (
            NOTE_CHORD_WHOLE,
            (NOTE_CHORD_FIRST_X, NOTE_CHORD_SECOND_X),
            [NOTE_CHORD_START, NOTE_CHORD_HALF],
        ),
        (
            NOTE_CHORD_DOTTED,
            (NOTE_CHORD_FIRST_X, NOTE_CHORD_SECOND_X),
            [NOTE_CHORD_START, NOTE_CHORD_DOTTED_QUARTER],
        ),
        (
            NOTE_CHORD_EARLY_ANCHOR,
            (NOTE_CHORD_FIRST_X, NOTE_CHORD_MIDDLE_X, NOTE_CHORD_RIGHT),
            [NOTE_CHORD_START, NOTE_CHORD_HALF_BEAT, NOTE_CHORD_QUARTER],
        ),
        (
            NOTE_CHORD_LATE_ANCHOR,
            (NOTE_CHORD_MIDDLE_X, NOTE_CHORD_SECOND_X),
            [NOTE_CHORD_HALF, NOTE_CHORD_THREE_QUARTERS],
        ),
        (
            NOTE_CHORD_WHOLE,
            (NOTE_CHORD_FIRST_X, NOTE_CHORD_MIDDLE_X, NOTE_CHORD_SECOND_X),
            [NOTE_CHORD_START, NOTE_CHORD_QUARTER, NOTE_CHORD_THREE_QUARTERS],
        ),
    ],
    ids=["whole-note-two-chords", "anchored-dotted-quarter", "next-anchor", "previous-anchor", "all-chord-indices"],
)
def test_unanchored_chords_use_their_even_spread_slot_when_order_permits(
    shape: tuple[tuple[float, Fraction, Fraction], ...],
    positions: tuple[float, ...],
    expected: list[Fraction],
) -> None:
    held = Bar(
        NOTE_CHORD_BAR_NUMBER,
        NOTE_CHORD_PAGE,
        NOTE_CHORD_LEFT,
        NOTE_CHORD_RIGHT,
        NOTE_CHORD_LENGTH,
        chords=[chord(x) for x in positions],
        voices=[
            [
                Event(x, [Head(x, NOTE_CHORD_HEAD_Y, "C", NOTE_CHORD_OCTAVE)], length, onset=onset)
                for x, length, onset in shape
            ],
        ],
    )
    assert [onset for onset, _ in musicxml.chord_onsets(held, NOTE_CHORD_TIME)] == expected


@pytest.mark.parametrize(
    ("chord_x", "note_x", "expected", "trailing_x"),
    [
        (NOTE_CHORD_SOURCE_G_X, NOTE_CHORD_SOURCE_G_NOTE_X, NOTE_CHORD_DOTTED_QUARTER, None),
        (NOTE_CHORD_SOURCE_D_X, NOTE_CHORD_SOURCE_D_X, NOTE_CHORD_DOTTED_QUARTER, None),
        (NOTE_CHORD_SOURCE_EM_X, NOTE_CHORD_SOURCE_EM_X, NOTE_CHORD_DOTTED_QUARTER, None),
        (
            NOTE_CHORD_SOURCE_ESUS_X,
            NOTE_CHORD_SOURCE_ESUS_NOTE_X,
            NOTE_CHORD_HALF,
            NOTE_CHORD_SOURCE_ESUS_NOTE_X + NOTE_CHORD_OFFSET,
        ),
    ],
    ids=["aidoi-52-g", "aidoi-53-d", "aidoi-54-em7", "nuhon-29-esus4"],
)
def test_chords_keep_nearby_event_onsets_on_the_other_staff(
    chord_x: float,
    note_x: float,
    expected: Fraction,
    trailing_x: float | None,
) -> None:
    first_x = chord_x - NOTE_CHORD_OFFSET
    opening = chord(first_x)
    anchored = chord(chord_x)
    held = Bar(
        NOTE_CHORD_BAR_NUMBER,
        NOTE_CHORD_PAGE,
        NOTE_CHORD_LEFT,
        REST_CHORD_RIGHT,
        NOTE_CHORD_LENGTH,
        chords=[opening, anchored],
        voices=[[note(first_x, NOTE_CHORD_LENGTH)]],
        others=[
            Staff([
                [
                    Event(
                        note_x,
                        [Head(note_x, NOTE_CHORD_HEAD_Y, "C", NOTE_CHORD_OCTAVE)],
                        NOTE_CHORD_LENGTH - expected,
                        onset=expected,
                    ),
                ],
            ]),
        ],
    )
    placed = [(NOTE_CHORD_START, opening), (expected, anchored)]
    if trailing_x is not None:
        trailing = chord(trailing_x)
        held.chords.append(trailing)
        placed.append((NOTE_CHORD_THREE_QUARTERS, trailing))
    assert musicxml.chord_onsets(held, NOTE_CHORD_TIME) == placed


def test_a_lone_chord_in_a_silent_bar_is_on_beat_1_wherever_it_prints() -> None:
    assert [t for t, _ in musicxml.chord_onsets(rest(1, chords=[chord(30.0)]), (4, 4))] == [Fraction(0)]


def test_a_lone_chord_exactly_over_a_late_note_follows_it() -> None:
    held = Bar(
        1,
        0,
        0.0,
        100.0,
        Fraction(4),
        voices=[
            [
                Event(10.0, [Head(10.0, 0.0, "C", 5)], Fraction(2)),
                Event(60.0, [Head(60.0, 0.0, "C", 5)], Fraction(2), onset=Fraction(2)),
            ],
        ],
        chords=[chord(60.0)],
    )
    assert [t for t, _ in musicxml.chord_onsets(held, (4, 4))] == [Fraction(2)]


def test_a_lone_chord_between_notes_opens_the_bar() -> None:
    held = Bar(
        1,
        0,
        0.0,
        100.0,
        Fraction(4),
        voices=[
            [
                Event(10.0, [Head(10.0, 0.0, "C", 5)], Fraction(1)),
                Event(30.0, [Head(30.0, 0.0, "C", 5)], Fraction(3), onset=Fraction(1)),
            ],
        ],
        chords=[chord(25.0)],
    )
    assert [t for t, _ in musicxml.chord_onsets(held, (4, 4))] == [Fraction(0)]


def test_a_lone_chord_opens_the_bar_even_after_a_leading_rest() -> None:
    held = Bar(
        1,
        0,
        0.0,
        100.0,
        Fraction(4),
        voices=[[Event(10.0, [], Fraction(1)), Event(30.0, [Head(30.0, 0.0, "C", 5)], Fraction(3), onset=Fraction(1))]],
        chords=[chord(30.0)],
    )
    assert [t for t, _ in musicxml.chord_onsets(held, (4, 4))] == [Fraction(0)]


def write_score(path: Path, voice: str, staves: int = 1, extra: str = "") -> Path:
    measure = f"<Measure>{extra}<voice>{voice}</voice></Measure>"
    staff = "".join(f'<Staff id="{i + 1}">{measure}</Staff>' for i in range(staves))
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("s.mscx", f'<museScore version="4.70"><Score><Part/>{staff}</Score></museScore>')
    return path


HARMONY_LATE = (
    "<Rest><durationType>measure</durationType><duration>1/1</duration></Rest>"
    "<location><fractions>-7/8</fractions></location><Harmony><harmonyInfo><root>14</root></harmonyInfo></Harmony>"
)
HARMONY_ON_1 = (
    "<Harmony><root>14</root></Harmony><Rest><durationType>measure</durationType><duration>1/1</duration></Rest>"
)


def test_saved_chord_position_is_read_in_both_formats(tmp_path: Path) -> None:
    late = scorefile.read(write_score(tmp_path / "a.mscz", HARMONY_LATE))[0][0]
    assert late.chords == [(Fraction(1, 2), 14, -1, "")]
    first = scorefile.read(write_score(tmp_path / "b.mscz", HARMONY_ON_1))[0][0]
    assert first.chords == [(Fraction(0), 14, -1, "")]


def test_triplets_are_read_at_their_real_length(tmp_path: Path) -> None:
    three = (
        "<Tuplet><normalNotes>2</normalNotes><actualNotes>3</actualNotes></Tuplet>"
        + "<Chord><durationType>eighth</durationType><Note><pitch>60</pitch></Note></Chord>" * 3
        + "<endTuplet/><Harmony><root>14</root></Harmony>"
    )
    assert scorefile.read(write_score(tmp_path / "t.mscz", three))[0][0].chords[0][0] == Fraction(1)


def test_a_bass_note_is_read_under_either_format_name(tmp_path: Path) -> None:
    new = (
        "<Harmony><harmonyInfo><root>14</root><bass>12</bass></harmonyInfo></Harmony>"
        "<Rest><durationType>measure</durationType><duration>1/1</duration></Rest>"
    )
    old = (
        "<Harmony><root>14</root><base>12</base></Harmony>"
        "<Rest><durationType>measure</durationType><duration>1/1</duration></Rest>"
    )
    assert scorefile.difference(write_score(tmp_path / "n.mscz", new), write_score(tmp_path / "o.mscz", old)) == []


def test_two_files_that_disagree_are_named(tmp_path: Path) -> None:
    a = write_score(tmp_path / "a.mscz", HARMONY_ON_1)
    b = write_score(tmp_path / "b.mscz", HARMONY_LATE)
    assert "chords differ" in scorefile.difference(a, b)[0]
    assert scorefile.difference(a, a) == []
    c = write_score(tmp_path / "c.mscz", HARMONY_ON_1, extra="<Marker><label>segno</label></Marker>")
    assert "signs differ" in scorefile.difference(a, c)[0]
    d = write_score(tmp_path / "d.mscz", HARMONY_ON_1, extra="<Jump><jumpTo>segno</jumpTo></Jump>")
    assert "jumps differ" in scorefile.difference(a, d)[0]
    e = write_score(tmp_path / "e.mscz", "<Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>")
    f = write_score(tmp_path / "f.mscz", "<Chord><durationType>whole</durationType><Note><pitch>62</pitch></Note></Chord>")
    assert "notes differ" in scorefile.difference(e, f)[0]


def test_a_raw_character_is_not_a_built_in_sign(tmp_path: Path) -> None:
    good = write_score(
        tmp_path / "g.mscz",
        HARMONY_ON_1,
        extra=(
            "<Marker><frameType>1</frameType><frameFgColor r='220' g='0' b='0' a='255'/><size>25</size>"
            "<text><sym>segno</sym></text><label>segno</label><markerType>segno</markerType></Marker>"
        ),
    )
    assert scorefile.builtin_sign_problems(good) == []
    raw = write_score(tmp_path / "r.mscz", HARMONY_ON_1, extra="<Marker><text>x</text><label>segno</label></Marker>")
    assert scorefile.builtin_sign_problems(raw)[0] == "segno is not the built-in sign"
    untyped = write_score(
        tmp_path / "u.mscz",
        HARMONY_ON_1,
        extra="<Marker><text><sym>segno</sym></text><label>segno</label></Marker>",
    )
    assert "no marker type" in scorefile.builtin_sign_problems(untyped)[0]
    forced = write_score(
        tmp_path / "f.mscz",
        HARMONY_ON_1,
        extra=(
            "<Marker><frameType>1</frameType><frameFgColor r='0' g='0' b='220' a='255'/><family>Bravura Text</family>"
            "<text><sym>coda</sym></text><label>codab</label><markerType>codab</markerType></Marker>"
        ),
    )
    assert scorefile.builtin_sign_problems(forced) == ["codab forces a font"]


def test_fine_and_dc_stay_the_sheets_words_unboxed(tmp_path: Path) -> None:
    """Fine and D.C. point at no sign: their words and missing box are right; a coda that carries words is not."""
    words = write_score(
        tmp_path / "w.mscz",
        HARMONY_ON_1,
        extra=(
            "<Marker><text>Fine</text><label>fine</label><markerType>fine</markerType></Marker>"
            "<Jump><text>D.C. al Fine</text><jumpTo>start</jumpTo><playUntil>fine</playUntil></Jump>"
        ),
    )
    assert scorefile.builtin_sign_problems(words) == []
    worded = write_score(
        tmp_path / "c.mscz",
        HARMONY_ON_1,
        extra=(
            "<Marker><frameType>1</frameType><frameFgColor r='0' g='0' b='220' a='255'/>"
            "<text><sym>coda</sym> To Coda</text><label>codab</label><markerType>codab</markerType></Marker>"
        ),
    )
    assert "jump sign carries words: To Coda" in scorefile.builtin_sign_problems(worded)


SONG = Song("Name", "Dm", -1, "Em", 1, "up", 2, "Name")
SAME = Song("Same", "Em", 1, "Em", 1, "", 0, "Same")


def test_a_folder_holds_4_files_or_3_when_the_original_is_the_tone() -> None:
    assert len(SONG.files()) == 4
    assert len(SAME.files()) == 3


def test_missing_and_stray_files_are_named(tmp_path: Path) -> None:
    (tmp_path / "Name").mkdir()
    for name in SONG.files():
        (tmp_path / name).write_text("x")
    assert gate.folder_problems(tmp_path, [SONG]) == []
    (tmp_path / SONG.tone_pdf).unlink()
    assert gate.folder_problems(tmp_path, [SONG]) == [f"missing {SONG.tone_pdf}"]
    (tmp_path / SONG.tone_pdf).write_text("x")
    assert gate.folder_problems(tmp_path, [SONG]) == []
    (tmp_path / "old.pdf").write_text("x")
    assert gate.folder_problems(tmp_path, [SONG]) == ["stray old.pdf"]


def test_piano_sheet_is_judged_by_what_it_holds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        gate,
        "decode",
        lambda _: Score([rest(1, rehearsal=["A"], texts=[lyric("Verse1: a")], chords=[chord(1.0)])], [], []),
    )
    hidden = (
        "<Harmony><root>14</root></Harmony>"
        "<Rest><visible>0</visible><durationType>measure</durationType><duration>1/1</duration></Rest>"
    )
    assert gate.piano_problems(tmp_path, write_score(tmp_path / "ok.mscz", hidden)) == []
    assert gate.piano_problems(tmp_path, write_score(tmp_path / "two.mscz", hidden, staves=2)) == ["2 staves"]
    shown = "<Harmony><root>14</root></Harmony><Rest><durationType>measure</durationType><duration>1/1</duration></Rest>"
    assert gate.piano_problems(tmp_path, write_score(tmp_path / "shown.mscz", shown)) == ["bar 1: rest not hidden"]
    noted = (
        "<Harmony><root>14</root></Harmony><Chord><durationType>whole</durationType><Note><pitch>60</pitch></Note></Chord>"
    )
    assert gate.piano_problems(tmp_path, write_score(tmp_path / "noted.mscz", noted)) == [
        "bar 1: notes outside the kept parts",
    ]
    assert gate.piano_problems(
        tmp_path,
        write_score(
            tmp_path / "none.mscz",
            "<Rest><visible>0</visible><durationType>measure</durationType><duration>1/1</duration></Rest>",
        ),
    ) == ["bar 1: 0 chords, source has 1"]


def test_a_late_chord_in_a_saved_score_fails_the_beat_check(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def source(_path: Path) -> Score:
        held = written_rest_bar(REST_CHORD_TWO_HALVES, (next(iter(REST_CHORD_HALF_XS)),))
        return Score([held], [], [])

    monkeypatch.setattr(verify, "decode", source)
    assert verify.chord_beat_problems(tmp_path, write_score(tmp_path / "ok.mscz", HARMONY_ON_1)) == []
    assert "due on" in verify.chord_beat_problems(tmp_path, write_score(tmp_path / "late.mscz", HARMONY_LATE))[0]


def test_the_verifier_independently_rejects_beat_two_over_a_half_rest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def source(_path: Path) -> Score:
        return Score([written_rest_bar(REST_CHORD_HALF_QUARTERS, REST_CHORD_HALF_QUARTER_XS)], [], [])

    def forbidden_placer(_bar: Bar, _time: tuple[int, int] | None) -> list[tuple[Fraction, Chord]]:
        pytest.fail("the verifier must read source anchors independently of chord placement")

    monkeypatch.setattr(verify, "decode", source)
    monkeypatch.setattr(musicxml, "chord_onsets", forbidden_placer)
    correct = write_score(tmp_path / "rest-chords-right.mscz", REST_CHORD_SAVED_RIGHT)
    incorrect = write_score(tmp_path / "rest-chords-wrong.mscz", REST_CHORD_SAVED_WRONG)
    assert verify.chord_beat_problems(tmp_path, correct) == []
    assert verify.chord_beat_problems(tmp_path, incorrect) == [
        "bar 1: chords on ['0', '1', '3'], due on ['0', '2', '3']",
    ]


@pytest.mark.parametrize(
    ("voice", "valid"),
    [
        (REST_CHORD_SAVED_WRONG, True),
        (REST_CHORD_SAVED_DUPLICATE, False),
        (REST_CHORD_SAVED_OUTSIDE, False),
        (REST_CHORD_SAVED_REVERSED, False),
    ],
    ids=["unanchored-in-order", "duplicate-onset", "outside-bar", "reversed-order"],
)
def test_the_verifier_checks_only_order_and_bounds_without_nearby_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    voice: str,
    *,
    valid: bool,
) -> None:
    def source(_path: Path) -> Score:
        held = rest(REST_CHORD_BAR_NUMBER, chords=[chord(x) for x in REST_CHORD_HALF_QUARTER_XS])
        return Score([held], [], [])

    monkeypatch.setattr(verify, "decode", source)
    saved = write_score(tmp_path / "unanchored-chords.mscz", voice)
    assert bool(verify.chord_beat_problems(tmp_path, saved)) is not valid


def test_port_module_names_the_3_sheets() -> None:
    assert {port.ORIGINAL, port.TONE, port.PIANO} == {"original", "tone", "piano"}


def test_two_chords_in_a_silent_bar_land_on_beats_wherever_they_print() -> None:
    silent = rest(1, chords=[chord(9.0), chord(21.0)])
    assert [t for t, _ in musicxml.chord_onsets(silent, (4, 4))] == [Fraction(0), Fraction(2)]


def test_a_hint_lyric_in_several_runs_still_stops_at_its_word_limit() -> None:
    text = Text(
        0.0,
        0.0,
        [("Verse1: ", True, True), ("one two three", False, True), (" four five six", False, False)],
        above=False,
    )
    piano.shorten(text)
    whole = "".join(run[0] for run in text.runs)
    assert "four" in whole
    assert "five" not in whole


def test_a_cue_stacking_2_labels_keeps_words_for_each() -> None:
    text = Text(
        0.0,
        0.0,
        [
            ("Verse1: ", True, True),
            ("one two three four five", False, True),
            ("Verse2: ", True, True),
            ("six seven eight nine ten", False, True),
        ],
        above=False,
    )
    piano.shorten(text)
    whole = "".join(run[0] for run in text.runs)
    assert "four" in whole
    assert "five" not in whole
    assert "nine" in whole
    assert "ten" not in whole


def test_a_band_cue_sharing_the_lyric_text_survives_the_word_limit() -> None:
    text = Text(
        0.0,
        0.0,
        [
            ("Chorus1: ", True, True),
            ("one two three four five", False, True),
            ("\nBAND IN", True, True),
            ("\nChorus2: ", True, True),
            ("six seven", False, True),
        ],
        above=False,
    )
    piano.shorten(text)
    whole = "".join(run[0] for run in text.runs)
    assert "BAND IN" in whole
    assert "five" not in whole
    assert "seven" in whole


def test_a_lone_line_is_found_and_only_it() -> None:
    assert piano.lone_lines([1, 9, 10, 14], 17, set()) == [9]
    assert piano.lone_lines([1, 9], 9, set()) == [9]
    assert piano.lone_lines([1, 5], 8, set()) == []


def test_a_wide_bar_alone_on_its_line_is_no_lone_line() -> None:
    assert piano.lone_lines([1, 2, 5], 8, {1}) == []
    assert piano.lone_lines([1, 2, 5], 8, {3}) == [1]


def test_the_plan_lets_a_wide_bar_stand_alone_and_records_it() -> None:
    score = Score([Bar(n, 0, 0.0, 0.0, Fraction(4)) for n in range(1, 6)], [], [])
    widths = [70.0, 70.0, 20.0, 20.0, 20.0]
    starts = layout.plan(score, widths, 100.0)
    assert score.wide_bars == {1, 2}
    assert sorted(starts) == [1, 2, 3]
    assert not piano.lone_lines(sorted(starts), 5, score.wide_bars)


LONE_EARLY_X = 120.0
LONE_LATE_X = 160.0
LONE_SHAPE = (
    (100.0, Fraction(1, 2), Fraction(0)),
    (LONE_EARLY_X, Fraction(1, 2), Fraction(1, 2)),
    (140.0, Fraction(1), Fraction(1)),
    (LONE_LATE_X, Fraction(2), Fraction(2)),
)


def test_the_verifier_opens_a_lone_chord_unless_it_prints_over_an_event_in_the_second_half(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A lone chord over a note at 1/2 is due on beat 1; one over an event in the 2nd half is due there."""
    early = written_rest_bar(LONE_SHAPE, (LONE_EARLY_X,))
    late = written_rest_bar(LONE_SHAPE, (LONE_LATE_X,))
    saved = write_score(tmp_path / "on-1.mscz", HARMONY_ON_1)
    monkeypatch.setattr(verify, "decode", lambda _path: Score([early], [], []))
    assert verify.chord_beat_problems(tmp_path, saved) == []
    monkeypatch.setattr(verify, "decode", lambda _path: Score([late], [], []))
    assert verify.chord_beat_problems(tmp_path, saved) == ["bar 1: chords on ['0'], due on ['2']"]


def test_a_late_second_voice_is_written_at_its_onset() -> None:
    """A voice 2 quarter on beat 3 is written after a 2-quarter forward and filled by a 1-quarter forward, in voice 2."""
    whole = Event(0.0, [Head(0.0, 0.0, "C", 4)], Fraction(4))
    late = Event(0.0, [Head(0.0, 0.0, "E", 4)], Fraction(1), onset=Fraction(2))
    bar = Bar(1, 0, 0.0, 100.0, Fraction(4), voices=[[whole], [late]])
    written = ET.fromstring(musicxml.measure(bar, 1, Score([bar], [], [])))
    steps = [
        (child.tag, child.findtext("duration"), child.findtext("voice"))
        for child in written
        if child.tag in {"note", "backup", "forward"}
    ]
    whole_duration = written.find("note/duration")
    assert whole_duration is not None
    quarter = int(whole_duration.text or 0) // 4
    assert steps == [
        ("note", str(4 * quarter), "1"),
        ("backup", str(4 * quarter), None),
        ("forward", str(2 * quarter), "2"),
        ("note", str(quarter), "2"),
        ("forward", str(quarter), "2"),
    ]


def test_a_second_voice_with_gaps_fills_its_bar_through_forwards() -> None:
    """A voice 2 note with the rest of the bar as a <forward> of that voice fills the bar; a short voice does not."""

    def built(gap: str) -> list[str]:
        root = ET.fromstring(
            "<score-partwise><part><measure><attributes><divisions>1</divisions></attributes>"
            "<note><pitch><step>C</step><octave>4</octave></pitch><duration>4</duration><voice>1</voice></note>"
            "<backup><duration>4</duration></backup>"
            "<note><pitch><step>E</step><octave>4</octave></pitch><duration>1</duration><voice>2</voice></note>"
            f"{gap}</measure></part></score-partwise>",
        )
        problems: list[str] = []
        bar = Bar(1, 0, 0.0, 0.0, Fraction(4))
        verify._duration_problems(Score([bar], [], []), root, root.findall("part"), problems)
        return problems

    assert built("<forward><duration>3</duration><voice>2</voice></forward>") == []
    assert built("") == ["bar 1 voice 2: 1 quarters vs 4"]


def test_a_voiceless_forward_counts_in_the_next_notes_voice() -> None:
    """MuseScore exports a partial voice 2's gaps as forwards with no voice; they belong to the note that follows."""
    root = ET.fromstring(
        "<score-partwise><part><measure><attributes><divisions>4</divisions></attributes>"
        "<note><pitch><step>C</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice></note>"
        "<backup><duration>16</duration></backup>"
        "<forward><duration>8</duration></forward><forward><duration>4</duration></forward>"
        "<note><rest/><duration>4</duration><voice>2</voice></note>"
        "</measure></part></score-partwise>",
    )
    problems: list[str] = []
    bar = Bar(32, 0, 0.0, 0.0, Fraction(4))
    verify._duration_problems(Score([bar], [], []), root, root.findall("part"), problems)
    assert problems == []
