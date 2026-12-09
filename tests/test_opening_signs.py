"""Opening signs reserve room even when their centers precede a key signature's end."""

import pathlib
from fractions import Fraction

import pymupdf
import pytest
from test_extension import chord, held, imported

from muse import chordseat, layout, pdfcheck, port
from muse.audio import TimedChord
from muse.model import Event, Score
from muse.render import BATCHER
from muse.song import Song


@pytest.mark.parametrize(
    ("middle", "end", "expected"),
    [(30.0, 60.0, 60.0), (30.0, 40.0, 50.0), (75.0, 90.0, 90.0), (210.0, 220.0, 50.0)],
)
def test_opening_uses_the_sign_box_beyond_the_signature(middle: float, end: float, expected: float) -> None:
    page = pymupdf.open().new_page()
    marks = chordseat._PageMarks(
        page,
        [(10.0, 100.0, 50.0, 0xE050)],
        [(end, 90.0, middle)],
        [],
        [],
        [],
        [100.0],
        5.0,
        10.0,
    )
    assert chordseat._line_start(marks, [{"x": 0.0}], [200.0], 100.0, 0.0) == (expected, 50.0)


@pytest.mark.musescore
def test_transposed_coda_clears_a_chord_after_the_opening_repeat(tmp_path: pathlib.Path) -> None:
    written = [held(number, [chord("D", "m")]) for number in range(1, 4)]
    for bar in written:
        bar.chords[0].root_alter = 1
    written[0].key = 6
    written[1].coda = True
    written[1].repeat_start = True
    written[2].repeat_end = True
    written[1].voices = [[Event(0.0, [], Fraction(2)), Event(20.0, [], Fraction(2))]]
    written[1].chords = [
        TimedChord(0.0, "D", 1, "m", None, 0, Fraction(0)),
        TimedChord(20.0, "B", 0, "", None, 0, Fraction(2)),
    ]
    score_path = imported(tmp_path, written, {1, 2})
    port.edited(score_path, score_path, 1.25, port.BASE_DISTANCE, Score(written, [], [], minor=True))
    pdf = score_path.with_suffix(".pdf")
    options = port.transpose_options(Song("Fixture", "D#m", 6, "Em", 1, "up", 1, "Fixture"))

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], options)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert chordseat.problems(score_path, pdf) == []
    assert pdfcheck.sign_on_chord(pdf) == []
    assert pdfcheck.sign_word_overlaps(pdf) == []
