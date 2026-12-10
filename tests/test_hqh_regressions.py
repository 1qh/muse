"""HQH lyrics and timed chords survive the real import and seating engine."""

import os
import pathlib
from fractions import Fraction

import pytest

from muse import layout, pdfcheck, port, scorefile, song

pytestmark = [pytest.mark.musescore]


def source(name: str) -> pathlib.Path:
    """Find the required native source in the configured corpus.

    Returns:
        The song's native file.

    """
    return next(
        path
        for folder in os.environ["MUSE_SOURCES"].split(os.pathsep)
        for path in pathlib.Path(folder).glob(f"{name}-*.mscz")
    )


def test_timem_below_cue_clears_native_lyrics(tmp_path: pathlib.Path) -> None:
    sheet = layout.Sheet(source("TimEm"), tmp_path, port.ORIGINAL, 1.2)
    assert any(text.runs[0][0] == "dồn" and not text.above for text in sheet.score.bars[31].texts)
    assert any(event.lyric is not None and event.lyric.text == "lối" for event in sheet.score.bars[31].voices[0])
    widths, room = layout.measure(sheet)
    sheet.set_lines(layout.plan(sheet.score, widths, room))
    score_path, _ = layout.render(sheet, "final")
    probe = layout.seat(sheet, score_path)
    assert pdfcheck.text_collisions(probe) == []


def test_vetthuong_midbar_clef_keeps_chords_at_bar_start(tmp_path: pathlib.Path) -> None:
    src = source("VetThuongChuaLanh")
    score = song.decode(src)
    bar = score.bars[47]
    assert any(onset == Fraction(3) for _, onset, _ in bar.clefs)
    sheet = layout.Sheet(src, tmp_path, port.ORIGINAL, 1.2, source=(score, song.song_of(src, score)))
    imported = sheet.imported()
    native = scorefile.read(imported)[0][47]
    assert [item[0] for item in native.chords] == [Fraction(0), Fraction(2)]
