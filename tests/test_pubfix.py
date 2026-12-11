"""Forced repeat starts and native navigation export regressions."""

import concurrent.futures
import json
import os
import pathlib
import shutil
import threading
from fractions import Fraction

import pytest

from muse import musicxml, navigate, port, song
from muse.model import Bar, Event, Head, Score


@pytest.mark.parametrize("edge", ["opening", "closing"])
def test_only_repeat_forced_chordless_starts_pass(edge: str) -> None:
    score = Score([Bar(number, 0, 0, 1, Fraction(4)) for number in range(1, 7)], [], [])
    assert port.line_findings(score, {1, 3}, {3}, set()) == ["bar 3: line starts without its chord"]
    score.bars[2].repeat_start = edge == "opening"
    score.bars[1].repeat_end = edge == "closing"
    assert port.line_findings(score, {1, 3}, {3}, set()) == []


@pytest.mark.parametrize(
    "source",
    [
        source
        for source in song.sources(pathlib.Path(os.environ["MUSE_SOURCES"]))
        if source.suffix != ".audio" and not song.is_orchestral(source)
    ],
    ids=lambda source: source.stem,
)
def test_repeat_edges_force_source_chordless_starts(source: pathlib.Path) -> None:
    score = song.decode(source)
    openings, endings = port.repeat_edges(score)
    starts = {1, *openings, *(number + 1 for number in endings if number < len(score.bars))}
    bare = {number for number in starts if not score.bars[number - 1].chords}
    findings = port.line_findings(score, starts, bare, starts)
    assert [finding for finding in findings if "line starts without its chord" in finding] == []


@pytest.mark.musescore
def test_concurrent_navigation_exports_keep_every_unrolled_score(tmp_path: pathlib.Path) -> None:
    score = Score([Bar(number, 0, 0, 1, Fraction(4)) for number in range(1, 5)], [], [], minor=False)
    score.bars[0].key, score.bars[0].time = 0, (4, 4)
    score.bars[0].repeat_start = score.bars[1].repeat_end = True
    for bar, step in zip(score.bars, "CDEF", strict=True):
        bar.voices = [[Event(0, [Head(0, 0, step, 4)], Fraction(4))]]
    xml, built = tmp_path / "seed.musicxml", tmp_path / "seed.mscz"
    xml.write_text(musicxml.write(score), encoding="utf-8")
    port.run("-o", str(built), str(xml))
    work, out = tmp_path / "work", tmp_path / "sheets"
    work.mkdir()
    count = 6
    (tmp_path / "titles.json").write_text(
        json.dumps({f"Song{number}": f"Song {number}" for number in range(count)}),
        encoding="utf-8",
    )
    sources = [tmp_path / f"Song{number}-C.mscz" for number in range(count)]
    for source in sources:
        shutil.copyfile(built, source)
        target = out / song.song_of(source).score_file
        target.parent.mkdir(parents=True)
        shutil.copyfile(built, target)
    barrier = threading.Barrier(count, timeout=30)

    def check(source: pathlib.Path) -> tuple[int, int, list[str]]:
        barrier.wait()
        return navigate.check(source, out, work)

    with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
        results = list(pool.map(check, sources))
    assert results == [(6, 6, [])] * count
