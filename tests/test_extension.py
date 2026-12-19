"""Test the seating extension inside MuseScore on scores built in code.

It measures chord room and fits, evens and seats chords.
"""

import concurrent.futures
import hashlib
import json
import os
import pathlib
import re
import shutil
import zipfile
from fractions import Fraction

import pymupdf
import pytest

from muse import chordseat, gate, jumps, launch, layout, pdfcheck, pdftext, port, scorefile
from muse.audio import TimedChord
from muse.model import Bar, Chord, Event, Head, Score, Text
from muse.render import BATCHER
from muse.song import Song, sources

pytestmark = [pytest.mark.musescore]

MULTISTAFF_SOURCE = "778009e02b2512a39bbcb153386f3f9aa4f7a4026450d421f2f858aca4ec8da9"
SECTION_SOURCE = "dbfa367fa8957b5a1f758531572abe8f546233c5127182bab4a60eaac85966be"
PIANO_SIGN_SOURCE = "0c7a0ea668e462fe641fda72b9bd6d8b78058c72a4490081412643eac3e66a31"


def private_source(digest: str) -> pathlib.Path:
    """Find an exact private fixture without storing its title.

    Returns:
        The private source path.

    Raises:
        AssertionError: when the fixture is missing.

    """
    for path in sources(pathlib.Path(os.environ["MUSE_SOURCES"])):
        if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest:
            return path
    msg = "private source fixture not found"
    raise AssertionError(msg)


def chord(root: str, kind: str = "") -> Chord:
    return Chord(0.0, root, 0, kind)


def held(number: int, chords: list[Chord]) -> Bar:
    """Build a bar of 1 whole note carrying the given chords, the later ones on beats 2 to 4.

    Returns:
        The bar.

    """
    for at, item in enumerate(chords):
        item.x = 10.0 + at * 20.0
    return Bar(
        number,
        0,
        0.0,
        100.0,
        Fraction(4),
        voices=[[Event(10.0, [Head(10.0, 0.0, "C", 5)], Fraction(4))]],
        chords=chords,
    )


def imported(tmp_path: pathlib.Path, bars: list[Bar], lines: set[int]) -> pathlib.Path:
    score = Score(bars, [], [], minor=True)
    for bar in score.bars:
        bar.new_system = bar.number in lines and bar.number != 1
    style = port.styled(tmp_path, "s.mss", "Fixture", port.Sizing(1.6, port.BASE_DISTANCE))
    source = port.imported(score, tmp_path, "fixture", style, clear=False)
    target = tmp_path / "fixture.mscz"
    port.edited(source, target, 1.6, port.BASE_DISTANCE, score)
    layout.rewrite(target, layout.placed)
    return target


def test_measure_mode_gives_a_crowded_bar_a_share_and_a_roomy_bar_none(tmp_path: pathlib.Path) -> None:
    bars = [
        held(1, [chord("C")]),
        held(2, [chord("C", "maj7"), chord("D", "m7"), chord("E", "m7"), chord("F", "maj7")]),
        held(3, [chord("G")]),
    ]
    natural = imported(tmp_path, bars, {1})
    layout.rewrite(natural, layout.unjustified)
    shares, lacks = layout.chord_shares(natural, 3, [0, 1, 2])
    assert shares[0] == pytest.approx(1.0)
    assert shares[2] == pytest.approx(1.0)
    assert lacks[1] > 0


def test_seat_mode_widens_a_crowded_bar_from_its_neighbours_and_seats_beat_1_chords(tmp_path: pathlib.Path) -> None:
    crowded = [chord("C", "maj7"), chord("D", "m7"), chord("E", "m7"), chord("F", "maj7")]
    bars = [held(1, [chord("C")]), held(2, crowded), held(3, [chord("G")]), held(4, [chord("A", "m")])]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert not layout.read_tag(score_path, "museSeatError")
    assert pdfcheck.chord_collisions(pdf) == []
    assert chordseat.problems(score_path, pdf) == []


def eighths(number: int, chords: dict[int, Chord]) -> Bar:
    """Build a bar of 8 eighth notes carrying chords on the given eighths.

    Returns:
        The bar.

    """
    events = [Event(at * 50.0, [Head(at * 50.0, 0.0, "E", 5)], Fraction(1, 2), onset=Fraction(at, 2)) for at in range(8)]
    for at, item in chords.items():
        item.x = events[at].x
    return Bar(number, 0, 0.0, 400.0, Fraction(4), voices=[events], chords=list(chords.values()))


def test_2_chords_an_eighth_apart_part_by_space_before_the_later_one(tmp_path: pathlib.Path) -> None:
    close = {4: chord("A", "m6"), 5: chord("A", "mmaj7")}
    bars = [eighths(1, {0: chord("C")}), eighths(2, close), eighths(3, {0: chord("G")})]
    score_path = imported(tmp_path, bars, {1})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert not layout.read_tag(score_path, "museSeatError")
    assert pdfcheck.chord_collisions(pdf) == []
    with zipfile.ZipFile(score_path) as archive:
        text = archive.read(next(n for n in archive.namelist() if n.endswith(".mscx"))).decode()
    assert re.search(r"<leadingSpace>[0-9.]+</leadingSpace>", text)


@pytest.mark.parametrize("other_voice", [False, True])
def test_triplet_chord_gaps_hold_after_reload(tmp_path: pathlib.Path, *, other_voice: bool) -> None:
    events = [Event(float(at), [Head(float(at), 0.0, "C", 5)], Fraction(1, 4), onset=Fraction(at, 4)) for at in range(8)]
    events.append(Event(2.0, [Head(2.0, 0.0, "C", 5)], Fraction(1), onset=Fraction(2)))
    events.extend(
        Event(
            float(at + 3),
            [Head(float(at + 3), 0.0, "C", 5)],
            Fraction(1, 2),
            tuplet=True,
            onset=Fraction(3) + Fraction(at, 3),
        )
        for at in range(3)
    )
    harmonies: list[Chord] = [
        TimedChord(float(at), root, alter, kind, onset=at)
        for at, root, alter, kind in [
            (Fraction(0), "D", -1, ""),
            (Fraction(2), "A", -1, ""),
            (Fraction(3), "A", -1, ""),
            (Fraction(10, 3), "B", -1, "m"),
            (Fraction(11, 3), "C", 0, "m"),
        ]
    ]
    voices = [events]
    if other_voice:
        voices.insert(0, [Event(0.0, [Head(0.0, 0.0, "C", 5)], Fraction(4))])
    bars = [
        held(1, [chord("C")]),
        Bar(2, 0, 0.0, 4.0, Fraction(4), voices=voices, chords=harmonies),
        held(3, [chord("C")]),
    ]
    score_path = imported(tmp_path, bars, {1})
    layout.rewrite(score_path, layout.unjustified)
    _, lacks = layout.chord_shares(score_path, 3, [0, 1, 2])
    assert lacks[1] > 0
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda probe: sorted({1, *port.system_starts(probe)}) == [1], [0, 1, 2])
    asked = layout.read_tag(score_path, "musePairLack").split(",")
    assert len(asked) == sum(len(bar.chords) for bar in bars)
    assert all(float(value) == pytest.approx(0, rel=0, abs=0) for value in asked)
    assert pdfcheck.chord_collisions(pdf) == []
    assert chordseat.problems(score_path, pdf) == []


def test_cross_bar_chord_room_remains_a_share(tmp_path: pathlib.Path) -> None:
    bars = [eighths(1, {7: chord("F", "maj7")}), eighths(2, {0: chord("G")})]
    natural = imported(tmp_path, bars, {1})
    layout.rewrite(natural, layout.unjustified)
    shares, lacks = layout.chord_shares(natural, 2, [0, 1])
    assert shares[0] > 1.0
    assert lacks == [0, 0]


def bar_with_response_history(tmp_path: pathlib.Path, width_delta: int) -> pathlib.Path:
    """Build a crowded bar with a prior width observation.

    Returns:
        The score path.

    """
    score_path = imported(tmp_path, [eighths(1, {7: chord("F", "maj7")}), eighths(2, {0: chord("G")})], {1})
    layout.rewrite(score_path, layout.unjustified)
    shares, _ = layout.chord_shares(score_path, 2, [0, 1])
    assert shares[0] > 1
    positions = score_path.with_suffix(".mpos")
    BATCHER.render(score_path, [positions], None)
    width = layout.boxes(positions)[0]["sx"] / (chordseat.space_points(score_path) * chordseat.MPOS_UNITS)
    lack = width * (shares[0] - 1)
    layout.set_tags(
        score_path,
        {
            "museChordGap": f"{layout.CLEAR_SPACES:.4f}",
            "museEven": "0",
            "musePairLack": f"0,{lack}",
            "museStretchTried": json.dumps({"0": {"stretch": 0.5, "lack": lack, "width": width + width_delta}}),
            "museWiden": "1",
        },
    )
    return score_path


def test_an_unresponsive_bar_keeps_its_stretch_after_reload(tmp_path: pathlib.Path) -> None:
    score_path = bar_with_response_history(tmp_path, 0)
    layout.run_extension(score_path, score_path)
    _, text = chordseat.score_text(score_path)
    assert all(float(value) == pytest.approx(1, rel=0, abs=0) for value in re.findall(r"<stretch>([^<]+)</stretch>", text))


@pytest.mark.parametrize("width_delta", [-1, 1])
def test_a_bar_that_changed_width_remains_responsive_after_reload(tmp_path: pathlib.Path, width_delta: int) -> None:
    score_path = bar_with_response_history(tmp_path, width_delta)
    layout.run_extension(score_path, score_path)
    _, text = chordseat.score_text(score_path)
    assert any(float(value) > 1 for value in re.findall(r"<stretch>([^<]+)</stretch>", text))


@pytest.mark.parametrize("width_delta", [0, -1, 1])
def test_empty_bar_response_uses_the_latest_width(tmp_path: pathlib.Path, width_delta: int) -> None:
    score_path = imported(tmp_path, [resting(1, [chord("C")]), resting(2, [chord("G")])], {1})
    chordseat.set_stretch(score_path, {1: 2.0})
    pdf = score_path.with_suffix(".pdf")
    BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
    _, text = chordseat.score_text(score_path)
    history = {
        str(bar): width + width_delta
        for line in chordseat.empty_lines(text, chordseat.matched(text, pdf), set())
        for bar, width in line
    }
    layout.set_tags(score_path, {"museEvenWidths": json.dumps(history)})
    BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
    assert chordseat.uneven(score_path, pdf, set())
    if width_delta:
        assert chordseat.equalize(score_path, pdf, set())
    else:
        before = score_path.read_bytes()
        assert not chordseat.equalize(score_path, pdf, set())
        assert score_path.read_bytes() == before


def triplet_sheet(tmp_path: pathlib.Path, variant: str) -> layout.Sheet:
    """Build the first-beat triplet for one sheet variant.

    Returns:
        The sheet.

    """
    events = [
        Event(float(at), [Head(float(at), 0.0, "C", 5)], Fraction(1, 2), tuplet=True, onset=Fraction(at, 3))
        for at in range(3)
    ]
    events.extend(
        Event(float(at + 3), [Head(float(at + 3), 0.0, "C", 5)], Fraction(1), onset=Fraction(at + 1)) for at in range(3)
    )
    harmonies: list[Chord] = [
        TimedChord(float(at), root, alter, kind, onset=Fraction(at, 3))
        for at, root, alter, kind in [(0, "A", -1, ""), (1, "B", -1, "m"), (2, "C", 0, "m")]
    ]
    bars = [
        held(1, [chord("C")]),
        Bar(2, 0, 0.0, 4.0, Fraction(4), voices=[events], chords=harmonies),
        held(3, [chord("G")]),
    ]
    score = Score(bars, [], [], minor=True)
    song = Song("Fixture", "Am", 0, "Em", 1, "down", 5, "Fixture")
    return layout.Sheet(tmp_path / "Fixture-Am.mscz", tmp_path, variant, 1.6, source=(score, song))


@pytest.mark.parametrize("variant", [port.ORIGINAL, port.TONE])
def test_a_triplet_plans_natural_width_plus_its_pair_lacks_and_seats_clear(
    tmp_path: pathlib.Path,
    variant: str,
) -> None:
    sheet = triplet_sheet(tmp_path, variant)
    widths, _ = layout.measure(sheet)
    natural = sheet.path("natural")
    probe = natural.with_name(natural.stem + "-chords.mscz")
    pairs = json.loads(layout.read_tag(probe, "museChordLack"))[1]
    shares = [float(value) for value in layout.read_tag(probe, "museChordShare").split(",")]
    assert len(pairs) == len(sheet.score.bars[1].chords) - 1
    assert shares[1] == pytest.approx(1.0)
    lack = sum(float(pair[1]) for pair in pairs)
    space = chordseat.space_points(natural) * chordseat.MPOS_UNITS
    assert widths[1] == pytest.approx(layout.boxes(natural.with_suffix(".mpos"))[1]["sx"] + lack * space)
    expected = tmp_path / "printed-key.mscz"
    BATCHER.render(natural, [expected], sheet.options)
    assert [bar.chords for bar in scorefile.read(probe)[0]] == [bar.chords for bar in scorefile.read(expected)[0]]
    pdf = natural.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(natural, [pdf, pdf.with_suffix(".mpos")], sheet.options)
        return pdf

    layout.seat_inked(natural, rendered, lambda _probe: True, [0, 1, 2])
    assert all(
        float(value) == pytest.approx(1, rel=0, abs=0)
        for value in re.findall(r"<stretch>([^<]+)</stretch>", chordseat.score_text(natural)[1])
    )
    assert pdfcheck.chord_collisions(pdf) == []
    assert chordseat.problems(natural, pdf) == []


def test_cross_bar_room_keeps_source_sections_readable(tmp_path: pathlib.Path) -> None:
    source = private_source(SECTION_SOURCE)
    result = layout.candidate(source, tmp_path, port.ORIGINAL, port.SIZE_FLOORS[0])
    assert result["good"]
    assert result["share"] <= port.RELAXED_SHORT_SHARE
    assert not result["lone"]


@pytest.mark.parametrize(("variant", "size", "lines"), [(port.ORIGINAL, 1.15, 8), (port.PIANO, 1.3, 9)])
def test_responsive_seating_keeps_the_published_layout(
    tmp_path: pathlib.Path,
    variant: str,
    size: float,
    lines: int,
) -> None:
    source = private_source(MULTISTAFF_SOURCE)
    score, score_path, *_ = layout.finish(source, tmp_path, variant, size)
    assert len(port.rows(score)) == lines
    assert pdfcheck.chord_collisions(score_path.with_name(score_path.stem + "-layout.pdf")) == []


@pytest.mark.parametrize(
    ("digest", "variant", "size", "line_limit"),
    [(SECTION_SOURCE, port.TONE, 1.15, 10), (PIANO_SIGN_SOURCE, port.PIANO, 1.5, 12)],
)
def test_moving_signs_finish_the_published_size_without_adding_lines(
    tmp_path: pathlib.Path,
    digest: str,
    variant: str,
    size: float,
    line_limit: int,
) -> None:
    source = private_source(digest)
    score, score_path, *_ = layout.finish(source, tmp_path, variant, size)
    line_count = len(port.rows(score))
    assert line_count <= line_limit
    assert pdfcheck.sign_chord_hits(score_path.with_name(score_path.stem + "-layout.pdf")) == []


def test_chords_over_held_notes_get_room_without_splitting_the_line(tmp_path: pathlib.Path) -> None:
    bars = [eighths(number, {0: chord("C")}) for number in range(1, 4)]
    harmonies: list[Chord] = [
        TimedChord(2.0, "F", 0, "sus", onset=Fraction(2)),
        TimedChord(3.0, "F", 0, "", onset=Fraction(3)),
    ]
    bars.append(held(4, harmonies))
    score_path = imported(tmp_path, bars, {1})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda probe: sorted({1, *port.system_starts(probe)}) == [1], [0, 1, 2, 3])
    assert pdfcheck.chord_collisions(pdf) == []
    assert chordseat.problems(score_path, pdf) == []


def test_late_chord_clusters_do_not_force_short_lines(tmp_path: pathlib.Path) -> None:
    bars = []
    for number in range(1, 13):
        if number % 4 != 1:
            bars.append(eighths(number, {0: chord("F", "m")}))
            continue
        events = [
            Event(float(at), [Head(float(at), 0.0, "E", 5)], Fraction(1, 4), onset=Fraction(at, 4)) for at in range(16)
        ]
        harmonies: list[Chord] = [
            TimedChord(float(at), root, alter, kind, onset=Fraction(at, 4))
            for at, root, alter, kind in [(0, "F", 0, "m"), (13, "A", -1, ""), (14, "B", -1, "m"), (15, "C", 0, "m")]
        ]
        bars.append(Bar(number, 0, 0.0, 16.0, Fraction(4), voices=[events], chords=harmonies))
    score = Score(bars, [], [], minor=True)
    song = Song("Fixture", "Am", 0, "Am", 0, "up", 0, "Fixture")
    sheet = layout.Sheet(tmp_path / "Fixture-Am.mscz", tmp_path, port.ORIGINAL, 1.2, source=(score, song))
    widths, room = layout.measure(sheet)
    sheet.set_lines(layout.plan(sheet.score, widths, room))
    assert port.short_line_problems(port.rows(sheet.score)) == []


def test_a_dense_opening_keeps_its_chords_on_distinct_beats_before_seating(tmp_path: pathlib.Path) -> None:
    events = [Event(float(at), [Head(float(at), 0.0, "E", 5)], Fraction(1, 4), onset=Fraction(at, 4)) for at in range(16)]
    opening = Bar(
        1,
        0,
        0.0,
        16.0,
        Fraction(4),
        voices=[
            events,
            [Event(float(at), [Head(float(at), 0.0, "A", 3)], Fraction(2)) for at in (0, 8)],
        ],
        chords=[TimedChord(0.0, "A", 0, "m"), TimedChord(8.0, "A", 0, "m9add11", onset=Fraction(2))],
        repeat_start=True,
    )
    score = Score([opening, eighths(2, {0: chord("G")})], [], [], minor=True)
    song = Song("Fixture", "Am", 0, "Am", 0, "up", 0, "Fixture")
    sheet = layout.Sheet(tmp_path / "Fixture-Am.mscz", tmp_path, port.ORIGINAL, 1.6, source=(score, song))
    layout.measure(sheet)
    assert [item[0] for item in scorefile.read(sheet.path("natural"))[0][0].chords] == [Fraction(0), Fraction(2)]
    sheet.set_lines({1, 2})
    score_path, _ = layout.render(sheet, "final")
    pdf = layout.seat(sheet, score_path)
    assert [item[0] for item in scorefile.read(score_path)[0][0].chords] == [Fraction(0), Fraction(2)]
    assert pdfcheck.chord_collisions(pdf) == []
    assert chordseat.problems(score_path, pdf) == []


def test_the_extension_refuses_without_its_gap(tmp_path: pathlib.Path) -> None:
    score_path = imported(tmp_path, [held(1, [chord("C")])], {1})
    layout.run_extension(score_path, score_path)
    assert "museChordGap" in layout.read_tag(score_path, "museSeatError")


def chord_heights(pdf: pathlib.Path) -> list[list[float]]:
    """Measure, per page and per staff in order, how far its chords' baseline sits above its staff top, in points.

    Returns:
        Per page, the height of each staff's chords in points.

    """
    found: list[list[float]] = []
    for page in pdftext.read(pdf):
        staves = chordseat.staves_of(chordseat.segments(page.page))
        size = chordseat.chord_size(pdf)
        bases = [
            span["origin"][1]
            for block in page.get_text("dict")["blocks"]
            for line in block.get("lines", [])
            for span in line["spans"]
            if abs(span["size"] - size) < 0.05 and span["text"].strip()
        ]
        heights: list[float] = []
        for at, staff in enumerate(staves):
            floor = staves[at - 1][-1] if at else 0.0
            mine = [base for base in bases if floor < base < staff[0]]
            heights.append(staff[0] - min(mine) if mine else 0.0)
        found.append(heights)
    return found


def test_a_high_note_lifts_only_its_own_line_never_a_line_at_the_same_height_on_another_page(
    tmp_path: pathlib.Path,
) -> None:
    bars = [held(n, [chord("C")]) for n in range(1, 41)]
    bars[0].voices = [[Event(10.0, [Head(10.0, 0.0, "A", 6)], Fraction(4))]]
    score_path = imported(tmp_path, bars, set(range(1, 41, 2)))
    layout.set_tags(score_path, {"museChordGap": f"{layout.CLEAR_SPACES:.4f}"})
    layout.run_extension(score_path, score_path)
    pdf = score_path.with_suffix(".pdf")
    BATCHER.render(score_path, [pdf], None)
    heights = chord_heights(pdf)
    assert len(heights) >= 2, "the fixture must reach a second page"
    ordinary = heights[0][1]
    assert heights[1][0] == pytest.approx(ordinary, abs=0.5)


def test_each_version_installs_apart(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "extensions"
    monkeypatch.setenv("MUSE_EXTENSIONS", str(root))
    first = layout.install_extension()
    source = tmp_path / "copy"
    shutil.copytree(layout.EXTENSION, source)
    (source / "main.js").write_text((source / "main.js").read_text() + "\n// another version\n")
    monkeypatch.setattr(layout, "EXTENSION", source)
    second = layout.install_extension()
    assert first != second
    held = {path.name for path in root.iterdir()}
    assert len(held) == 2
    assert all(name.startswith(layout.EXTENSION_FOLDER + "-") for name in held)


def resting(number: int, chords: list[Chord], texts: list[Text] | None = None) -> Bar:
    """Build a bar holding only a whole rest, carrying the given chords and cues.

    Returns:
        The bar.

    """
    return Bar(
        number,
        0,
        0.0,
        100.0,
        Fraction(4),
        voices=[[Event(0.0, [], Fraction(4), bar_rest=True)]],
        chords=chords,
        texts=texts or [],
    )


def test_a_cue_rises_above_the_chords_and_the_chords_stay_close_to_an_empty_staff(tmp_path: pathlib.Path) -> None:
    cue = Text(10.0, -20.0, [("Only Piano", True, True)], above=True, kind="cue", size=10.0)
    bars = [
        resting(1, [chord("C", "maj7")], [cue]),
        resting(2, [chord("A", "m")]),
        resting(3, [chord("F")]),
        resting(4, [chord("G")]),
    ]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.seating_problems(pdf) == []
    assert pdfcheck.text_collisions(pdf) == []


def test_cues_sharing_a_place_stack_above_the_chords_and_never_overprint(tmp_path: pathlib.Path) -> None:
    cues = [
        Text(10.0, -20.0, [(words, True, True)], above=True, kind="cue", size=10.0)
        for words in ("PIANO ONLY", "Slow Strings", "BAND IN")
    ]
    bars = [
        resting(1, [chord("C", "maj7")], cues),
        resting(2, [chord("A", "m")]),
        resting(3, [chord("F")]),
        resting(4, [chord("G")]),
    ]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.text_collisions(pdf) == []
    assert pdfcheck.seating_problems(pdf) == []


def test_cues_over_the_first_line_stay_on_the_page(tmp_path: pathlib.Path) -> None:
    cues = [
        Text(10.0, -20.0, [(words, True, True)], above=True, kind="cue", size=10.0)
        for words in ("PIANO ONLY", "Ballad", "BAND IN")
    ]
    bars = [resting(1, [chord("C", "maj7")], cues), resting(2, [chord("A", "m")])] + [
        resting(n, [chord("F")]) for n in range(3, 9)
    ]
    score_path = imported(tmp_path, bars, {1, 3, 5, 7})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    rendered()
    assert pdfcheck.off_page(pdf) == []
    assert pdfcheck.text_collisions(pdf) == []


def test_many_threads_install_1_copy_without_colliding(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MUSE_EXTENSIONS", str(tmp_path))
    with concurrent.futures.ThreadPoolExecutor(16) as pool:
        uris = set(pool.map(lambda _: layout.install_extension(), range(64)))
    assert len(uris) == 1
    assert [path.name for path in tmp_path.iterdir()] == [
        f"{layout.EXTENSION_FOLDER}-{next(iter(uris)).rsplit('-', 1)[1]}",
    ]


def test_a_cue_on_a_lines_last_bar_ends_inside_the_margin(tmp_path: pathlib.Path) -> None:
    cue = Text(90.0, -20.0, [("PIANO ONLY FROM HERE", True, True)], above=True, kind="cue", size=10.0)
    bars = [
        resting(1, [chord("C")]),
        resting(2, [chord("A", "m")]),
        resting(3, [chord("F")]),
        resting(4, [chord("G")], [cue]),
    ]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.past_margin(pdf) == []
    assert pdfcheck.text_collisions(pdf) == []


def test_a_hint_under_a_lines_last_bar_ends_inside_the_margin(tmp_path: pathlib.Path) -> None:
    hint = Text(90.0, 30.0, [("những đêm ko ngủ và còn hơn thế nữa", False, True)], above=False, size=10.0)
    bars = [
        resting(1, [chord("C")]),
        resting(2, [chord("A", "m")]),
        resting(3, [chord("F")]),
        resting(4, [chord("G")], [hint]),
    ]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.past_margin(pdf) == []


def test_the_clef_and_signatures_opening_a_line_never_lift_its_chords(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [
        Bar(n, 0, 0.0, 100.0, Fraction(4), voices=[[Event(10.0, [], Fraction(4))]], chords=[chord("F", "m")])
        for n in range(1, 5)
    ]
    for bar in bars:
        bar.chords[0].x = 10.0
        bar.chords[0].root_alter = 1
    bars[0].key = 3
    score_path = imported(tmp_path, bars, {1})
    layout.set_tags(score_path, {"museChordGap": f"{layout.CLEAR_SPACES:.4f}"})
    layout.run_extension(score_path, score_path)
    pdf = score_path.with_suffix(".pdf")
    BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
    assert max(spaces for _, _, spaces, _ in pdfcheck.chord_seating(pdf)) <= 1.0


def test_italic_cues_below_the_staff_stack_rather_than_overprint(tmp_path: pathlib.Path) -> None:
    bars = [held(n, [chord("C")]) for n in range(1, 9)]
    bars[0].texts = [
        Text(
            10.0,
            60.0,
            [("Chorus: a long italic cue running well past the next bar", False, True)],
            above=False,
            kind="cue",
            size=10.0,
        ),
    ]
    bars[1].texts = [Text(10.0, 60.0, [("(Fill)", False, True)], above=False, kind="cue", size=10.0)]
    score_path = imported(tmp_path, bars, {1})
    pdf = score_path.with_suffix(".pdf")
    BATCHER.render(score_path, [pdf], None)
    assert pdfcheck.text_collisions(pdf) == []


def test_a_sign_before_a_beat_1_chord_asks_its_bar_to_grow_by_the_sign_never_a_hundredfold(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [held(n, [chord("F", "maj7")]) for n in range(1, 5)]
    bars[1].segno = True
    natural = imported(tmp_path, bars, {1})
    layout.rewrite(natural, layout.unjustified)
    shares, _ = layout.chord_shares(natural, 4, [0, 1, 2, 3])
    assert shares[1] < 4.0, shares


def test_a_sign_opening_a_line_clears_its_bar_number_and_its_chord_follows_it(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [held(n, [chord("C", "maj7")]) for n in range(1, 9)]
    bars[4].segno = True
    bars[4].rehearsal = ["A"]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.sign_text_overlaps(pdf) == []
    assert chordseat.problems(score_path, pdf) == []


def test_a_chord_after_a_sign_mid_line_starts_past_its_box(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [held(n, [chord("F", "maj7")]) for n in range(1, 9)]
    bars[2].coda = True
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.sign_text_overlaps(pdf) == []
    assert [p for p in chordseat.problems(score_path, pdf) if "wanted" in p] == []


def test_a_jump_ending_its_bar_keeps_its_box_off_the_next_bars_chord(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [held(n, [chord("A", "maj7")]) for n in range(1, 9)]
    bars[2].to_coda, bars[2].repeat_end = True, True
    bars[0].repeat_start = True
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.sign_text_overlaps(pdf) == []


def test_raised_cues_reserve_their_height_so_they_never_reach_the_line_above(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [held(n, [chord("C", "maj7")]) for n in range(1, 9)]
    bars[1].texts = [Text(10.0, 60.0, [("Below line 1: a long cue", False, True)], above=False, kind="cue", size=10.0)]
    bars[5].texts = [
        Text(10.0, -60.0, [(f"Cue {at} stacked over line 2", True, False)], above=True, kind="cue", size=14.0)
        for at in range(1, 7)
    ]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert pdfcheck.text_collisions(pdf) == []


def test_a_word_over_a_dynamic_is_text_on_text(tmp_path: pathlib.Path) -> None:
    binary = pathlib.Path(launch.mscore_command()).resolve()
    font = binary.parent.parent / "Resources" / "fonts" / "Leland.otf"
    assert font.exists(), font

    def sheet(*, over: bool) -> pathlib.Path:
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_font(fontname="bravura", fontfile=str(font))
        page.insert_text((100, 125), chr(0xE52D), fontname="bravura", fontsize=20)
        page.insert_text((104 if over else 160, 122), "Coda", fontsize=10)
        path = tmp_path / f"dynamic-{over}.pdf"
        doc.save(path)
        return path

    assert pdfcheck.symbol_text_overlaps(sheet(over=True)) == ["text on text: p1: dynamic or tempo note over 'Coda'"]
    assert pdfcheck.symbol_text_overlaps(sheet(over=False)) == []


def test_a_volta_number_never_prints_on_a_chord(tmp_path: pathlib.Path) -> None:
    layout.install_extension()
    bars = [
        Bar(n, 0, 0.0, 100.0, Fraction(4), voices=[[Event(10.0, [], Fraction(4))]], chords=[chord("F", "m")])
        for n in range(1, 5)
    ]
    for bar in bars:
        bar.chords[0].x = 10.0
    bars[1].volta, bars[1].volta_stop = "1", "1"
    score_path = imported(tmp_path, bars, {1})
    layout.set_tags(score_path, {"museChordGap": f"{layout.CLEAR_SPACES:.4f}"})
    layout.run_extension(score_path, score_path)
    pdf = score_path.with_suffix(".pdf")
    BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
    words = pymupdf.open(pdf)[0].get_text("words")
    numbers = [w for w in words if w[4] == "1."]
    chords = [w for w in words if w[4] == "Fm"]
    assert numbers
    assert len(chords) == 4
    assert pdfcheck.text_collisions(pdf) == []


def test_a_slur_far_above_the_staff_lifts_its_line_chords_over_it(tmp_path: pathlib.Path) -> None:
    layout.install_extension()

    def seated(*, slurred: bool) -> float:
        home = tmp_path / str(slurred)
        home.mkdir()
        bars = [held(n, [chord("C")]) for n in range(1, 5)]
        first, second = Head(10.0, 0.0, "C", 8), Head(30.0, 0.0, "C", 8)
        first.slur_start, second.slur_stop = slurred, slurred
        bars[0].voices = [[Event(10.0, [first], Fraction(2)), Event(30.0, [second], Fraction(2))]]
        score_path = imported(home, bars, {1})
        layout.set_tags(score_path, {"museChordGap": f"{layout.CLEAR_SPACES:.4f}"})
        layout.run_extension(score_path, score_path)
        pdf = score_path.with_suffix(".pdf")
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return chord_heights(pdf)[0][0]

    assert seated(slurred=True) > seated(slurred=False) + 1.0


def test_a_bar_opens_past_its_sign_only_where_the_score_holds_a_target(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars = [held(n, [chord("F", "m")]) for n in range(1, 7)]
    bars[2].segno = True
    bars[4].dal_segno = True
    score_path = imported(tmp_path, bars, {1})
    text = chordseat.score_text(score_path)[1]
    assert chordseat.target_bars(text) == {3}
    line = {
        "chords": [0.0] * 6,
        "bars": [100.0, 200.0, 300.0, 400.0, 500.0, 600.0],
        "openings": [100.0, 200.0, 300.0, 400.0, 500.0],
        "signed": [111.0, 222.0, 333.0, 444.0, 555.0],
        "crossings": [0.0] * 5,
    }
    monkeypatch.setattr(chordseat, "page_lines", lambda _pdf: [dict(line)])
    lines = chordseat.matched(text, tmp_path / "unused.pdf")
    assert lines[0]["openings"] == [100.0, 222.0, 300.0, 400.0, 500.0]


def test_a_grown_sign_reach_never_moves_the_chord_after_a_target(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout.install_extension()
    monkeypatch.setattr(layout, "SIGN_REACH", 6.0)
    bars = [held(n, [chord("F", "maj7")]) for n in range(1, 9)]
    bars[2].segno = True
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert [p for p in chordseat.problems(score_path, pdf) if "wanted" in p] == []


def test_a_box_crossing_into_a_bar_without_a_target_is_a_jump_past_its_barline(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bars = [held(n, [chord("F", "m")]) for n in range(1, 7)]
    bars[2].segno = True
    score_path = imported(tmp_path, bars, {1})
    text = chordseat.score_text(score_path)[1]
    line = {
        "chords": [0.0] * 6,
        "bars": [100.0, 200.0, 300.0, 400.0, 500.0, 600.0],
        "openings": [100.0] * 5,
        "signed": [100.0] * 5,
        "crossings": [0.0, 6.0, 0.0, 9.0, 0.3],
    }
    monkeypatch.setattr(chordseat, "page_lines", lambda _pdf: [dict(line)])
    assert chordseat.matched(text, tmp_path / "unused.pdf")[0]["crossed"] == [(5, 9.0)]


def test_a_jump_moved_into_a_cues_span_stays_below_the_cue(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    layout.install_extension()
    monkeypatch.setattr(layout, "SIGN_REACH", 6.0)
    bars = [held(n, [chord("A", "maj7")]) for n in range(1, 9)]
    bars[2].to_coda = True
    bars[2].texts = [Text(80.0, 0.0, [("Band in with strings and all", False, True)], above=True)]
    score_path = imported(tmp_path, bars, {1, 5})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    page = pymupdf.open(pdf)[0]
    frames = [
        d["rect"]
        for d in page.get_drawings()
        if d.get("color")
        and tuple(d["color"]) != (0.0, 0.0, 0.0)
        and chordseat.SIGN_FRAME[0] < d["rect"].width < chordseat.SIGN_FRAME[1]
    ]
    cue = [pymupdf.Rect(w[:4]) for w in page.get_text("words") if w[4] == "Band"]
    assert len(frames) == 1
    assert len(cue) == 1
    assert frames[0].y0 >= cue[0].y1


def text_lifts(score_path: pathlib.Path) -> list[float]:
    with zipfile.ZipFile(score_path) as archive:
        text = archive.read(next(n for n in archive.namelist() if n.endswith(".mscx") and "/" not in n)).decode()
    return [float(y) for y in re.findall(r'<(?:StaffText|Harmony)>.*?<offset x="[^"]*" y="([^"]*)"', text, re.DOTALL)]


def test_raising_a_text_again_never_lifts_it_or_its_chords_further(tmp_path: pathlib.Path) -> None:
    """The extension runs many times per sheet; a lift that stacks run after run pushes the line's staff down the page."""
    cues = [
        Text(10.0, -20.0, [(words, True, True)], above=True, kind="cue", size=10.0)
        for words in ("PIANO ONLY", "Ballad", "BAND IN")
    ]
    bars = [resting(1, [chord("C", "maj7")], cues), resting(2, [chord("A", "m")])] + [
        resting(n, [chord("F")]) for n in range(3, 9)
    ]
    score_path = imported(tmp_path, bars, {1, 3, 5, 7})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    first = text_lifts(score_path)
    assert first, "no cue was raised: the guard would judge nothing"
    for _ in range(3):
        layout.run_extension(score_path, score_path)
    assert text_lifts(score_path) == pytest.approx(first, abs=0.05)


def score_body(path: pathlib.Path) -> list[str]:
    """Read the saved score's lines, every number rounded to 0.01 and the raise record left out.

    Returns:
        The lines: what a 2nd run may not move.

    """
    with zipfile.ZipFile(path) as archive:
        name = next(item for item in archive.namelist() if item.endswith(".mscx") and "/" not in item)
        text = archive.read(name).decode()
    lines = [line for line in text.splitlines() if 'name="museRaised"' not in line]
    return [re.sub(r"-?\d+\.\d+", lambda found: f"{float(found[0]):.2f}", line) for line in lines]


def test_running_the_extension_again_changes_nothing(tmp_path: pathlib.Path) -> None:
    """Every edit the extension makes is set from the score's own state, never added to it.

    Run after run lands the same file.
    """
    cues = [
        Text(10.0, -20.0, [(words, True, True)], above=True, kind="cue", size=10.0)
        for words in ("PIANO ONLY", "Ballad", "BAND IN")
    ]
    bars = [
        resting(1, [chord("C", "maj7"), chord("G", "7")], cues),
        resting(2, [chord("A", "m")]),
        held(3, [chord("F"), chord("Bb", "maj7"), chord("E", "7")]),
    ] + [resting(n, [chord("F")]) for n in range(4, 9)]
    score_path = imported(tmp_path, bars, {1, 4, 7})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    once = score_body(score_path)
    for _ in range(3):
        layout.run_extension(score_path, score_path)
    assert score_body(score_path) == once


def test_every_short_chord_name_plays_and_transposes_as_proved_through_the_configured_mscore(
    tmp_path: pathlib.Path,
) -> None:
    assert gate.chord_name_problems(tmp_path) == []


def test_writer_texts_stack_below_and_reserve_room_for_facing_cues(tmp_path: pathlib.Path) -> None:
    bars = [held(n, [chord("C")]) for n in range(1, 9)]
    bars[0].texts = [
        Text(10.0, 60.0, [("Buried memory", False, True)], above=False, kind="lyric", size=10.0),
        Text(10.0, 60.0, [("Turn page band off", True, False)], above=False, size=10.0),
    ]
    bars[2].texts = [
        Text(10.0, -60.0, [("Piano quietly", True, False)], above=True, size=14.0),
        Text(10.0, -60.0, [("Strings swell", False, True)], above=True, size=14.0),
    ]
    score_path = imported(tmp_path, bars, {1, 3, 5, 7})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    words = [word for page in pdftext.read(pdf) for word in page.get_text("words")]
    assert {"Buried", "Turn", "Piano", "Strings"} <= {word[4] for word in words}
    assert pdfcheck.text_collisions(pdf) == []
    assert chordseat.crowded_line_texts(score_path, pdf) == []
    below = [pymupdf.Rect(word[:4]) for word in words if word[4] in {"Buried", "Turn"}]
    above = [pymupdf.Rect(word[:4]) for word in words if word[4] in {"Piano", "Strings"}]
    assert len(below) == len(above) == 2
    assert below[1].y0 > below[0].y1
    assert min(box.y0 for box in above) - max(box.y1 for box in below) >= (
        chordseat.space_points(score_path) * chordseat.LINE_TEXT_CLEAR
    )
    once = score_body(score_path)
    for _ in range(3):
        layout.run_extension(score_path, score_path)
    assert score_body(score_path) == once


@pytest.mark.parametrize(("glyph", "kind"), [("\ue047", "segno"), ("𝄋", "segno"), ("\ue048", "coda")])
@pytest.mark.parametrize("rule", ["size", "row"])
def test_inline_navigation_signs_keep_native_size_and_chord_row(
    tmp_path: pathlib.Path,
    glyph: str,
    kind: str,
    rule: str,
) -> None:
    bars = [resting(n, [chord("C")]) for n in range(1, 9)]
    setattr(bars[2], kind, True)
    bars[2].texts = [Text(0.0, -20.0, [(glyph + " to A2&B2", True, False)], above=True)]
    score_path = imported(tmp_path, bars, {1, 3, 5, 7})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    sizes, _ = pdfcheck.sign_sizes(pdf)
    assert len(sizes) == 2
    check = pdfcheck.sign_problems if rule == "size" else pdfcheck.sign_row_problems
    assert check(pdf) == []
    assert pdfcheck.sign_on_chord(pdf) == []
    assert scorefile.empty_text_problems(score_path) == []
    assert scorefile.read(score_path)[0][2].signs == [jumps.LABELS[kind]] * 2
    assert any("A2&B2" in page.get_text() for page in pdftext.read(pdf))
