"""Ties must survive every occurrence of their endpoints in playback."""

import json
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import pytest
from test_audio import fold_plan, readings

from muse import audio, musicxml, verify
from muse.model import Bar, Event, Head, Lyric, Score, Staff, all_voices
from muse.song import Song


@pytest.mark.parametrize("boundary", ["to_coda", "dal_segno", "repeat_end", "segno", "coda", "repeat_start"])
@pytest.mark.parametrize("staves", [1, 2, 3, 4])
def test_boundary_cuts_both_halves_on_every_staff(boundary: str, staves: int) -> None:
    bars = []
    for number in (1, 2):
        voices = []
        for _ in range(staves):
            head = Head(0.0, 0.0, "C", 5, tie_start=number == 1, tie_stop=number == 2)
            voices.append([Event(0.0, [head], Fraction(4), lyric=Lyric("held") if number == 1 else None)])
        bars.append(
            Bar(number, 0, 0.0, 400.0, Fraction(4), voices=[voices[0]], others=[Staff([voice]) for voice in voices[1:]]),
        )
    setattr(bars[0] if boundary in {"to_coda", "dal_segno", "repeat_end"} else bars[1], boundary, True)
    audio.cut_divergent_ties(bars)
    for left, right in zip(all_voices(bars[0]), all_voices(bars[1]), strict=True):
        assert not left[-1].heads[0].tie_start
        assert not right[0].heads[0].tie_stop
        assert left[0].lyric == Lyric("held")
        assert right[0].lyric is None
        assert left[0].length == right[0].length == 4


def test_decoder_cuts_to_coda_and_ds_and_preserves_words(tmp_path: Path) -> None:
    folder = readings(
        tmp_path,
        (4,) * 4,
        words=[{"end": 16, "line": 0, "lyric": "held", "start": 0}],
    )
    (folder / "fold.json").write_text(json.dumps(fold_plan()), encoding="utf-8")
    score = audio.decode(folder)
    assert score.bars[0].to_coda
    assert score.bars[1].dal_segno
    assert [event.length for bar in score.bars for event in bar.voices[0]] == [4, 4, 4]
    assert [event.lyric for bar in score.bars for event in bar.voices[0]] == [Lyric("held"), None, None]
    assert all(
        not head.tie_start and not head.tie_stop for bar in score.bars for event in bar.voices[0] for head in event.heads
    )


def test_decoder_cuts_end_repeat_and_keeps_ordinary_tie(tmp_path: Path) -> None:
    folder = readings(tmp_path, (4,) * 4)
    plan = fold_plan()
    plan["jumps"] = []
    plan["playback_bar_map"] = [1, 1, 2, 3]
    plan["sections"] = [
        {"id": "A", "played_bars": [[1, 1], [2, 2]], "times_played": 2, "written_bars": [1, 1]},
        {"id": "B", "played_bars": [[3, 4]], "times_played": 1, "written_bars": [2, 3]},
    ]
    plan["playback"] = [
        {"played_bars": [1, 1], "section": "A"},
        {"played_bars": [2, 2], "section": "A"},
        {"played_bars": [3, 4], "section": "B"},
    ]
    plan["repeats"] = [{"body": [1, 1], "endings": [], "id": "repeat", "times_played": 2}]
    (folder / "fold.json").write_text(json.dumps(plan), encoding="utf-8")
    score = audio.decode(folder)
    assert score.bars[0].repeat_end
    assert not score.bars[0].voices[0][-1].heads[0].tie_start
    assert not score.bars[1].voices[0][0].heads[0].tie_stop
    assert score.bars[1].voices[0][-1].heads[0].tie_start
    assert score.bars[2].voices[0][0].heads[0].tie_stop
    (folder / "fold.json").unlink()
    ordinary = audio.decode(folder)
    assert ordinary.bars[0].voices[0][-1].heads[0].tie_start
    assert ordinary.bars[1].voices[0][0].heads[0].tie_stop


def tied_score() -> Score:
    bars = []
    for number in range(1, 7):
        head = Head(0.0, 0.0, "C", 5, tie_start=number == 3, tie_stop=number == 4)
        event = Event(0.0, [head], Fraction(4))
        bars.append(Bar(number, 0, 0.0, 400.0, Fraction(4), voices=[[event]], time=(4, 4) if number == 1 else None))
    return Score(bars, [], [])


@pytest.mark.parametrize("boundary", ["to_coda", "dal_segno", "repeat_end", "segno", "coda", "repeat_start"])
def test_final_score_flags_each_divergent_boundary(boundary: str) -> None:
    score = tied_score()
    if boundary in {"to_coda", "dal_segno", "segno", "coda"}:
        score.bars[1].segno = True
        score.bars[2].to_coda = True
        score.bars[4].dal_segno = True
        score.bars[5].coda = True
    if boundary == "dal_segno":
        score.bars[4].dal_segno = False
    if boundary == "coda":
        score.bars[5].coda = False
    setattr(score.bars[2] if boundary in {"to_coda", "dal_segno", "repeat_end"} else score.bars[3], boundary, True)
    problems = verify.tie_route_problems(ET.fromstring(musicxml.write(score)))
    assert problems == ["bar 3 part 1: tie to bar 4 diverges in played order"]
    audio.cut_divergent_ties(score.bars)
    assert verify.tie_route_problems(ET.fromstring(musicxml.write(score))) == []


def test_final_score_passes_an_ordinary_tie() -> None:
    assert verify.tie_route_problems(ET.fromstring(musicxml.write(tied_score()))) == []


def test_volta_skip_breaks_adjacency_on_second_pass() -> None:
    score = tied_score()
    score.bars[0].repeat_start = True
    score.bars[3].volta = "1"
    score.bars[4].repeat_end = True
    score.bars[4].volta_stop = "1"
    score.bars[5].volta = "2"
    assert verify.tie_route_problems(ET.fromstring(musicxml.write(score))) == [
        "bar 3 part 1: tie to bar 4 diverges in played order",
    ]


def test_played_order_takes_ds_and_coda_only_once() -> None:
    score = tied_score()
    score.bars[1].segno = True
    score.bars[2].to_coda = True
    score.bars[3].coda = True
    score.bars[4].dal_segno = True
    root = ET.fromstring(musicxml.write(score))
    assert verify.final_played_order(root, verify.final_route(root)) == [1, 2, 3, 4, 5, 2, 3, 4, 5, 6]


def test_played_order_stops_at_fine_after_ds() -> None:
    score = tied_score()
    score.bars[1].segno = True
    score.bars[4].dal_segno = True
    root = ET.fromstring(musicxml.write(score))
    measure = root.findall("./part/measure")[2]
    ET.SubElement(ET.SubElement(measure, "direction"), "sound", {"fine": "yes"})
    assert verify.final_played_order(root, verify.final_route(root)) == [1, 2, 3, 4, 5, 2, 3]


def test_played_order_visits_three_volta_passes() -> None:
    score = tied_score()
    score.bars[0].repeat_start = True
    for number in (3, 4, 5):
        bar = score.bars[number - 1]
        bar.volta = str(number - 2)
        bar.volta_stop = str(number - 2)
        bar.repeat_end = number < 5
    root = ET.fromstring(musicxml.write(score))
    assert verify.final_played_order(root, verify.final_route(root)) == [1, 2, 3, 1, 2, 4, 1, 2, 5, 6]


def test_played_order_resets_nested_repeats() -> None:
    score = tied_score()
    score.bars[0].repeat_start = True
    score.bars[1].repeat_start = True
    score.bars[2].repeat_end = True
    score.bars[4].repeat_end = True
    root = ET.fromstring(musicxml.write(score))
    assert verify.final_played_order(root, verify.final_route(root)) == [
        1,
        2,
        3,
        2,
        3,
        4,
        5,
        1,
        2,
        3,
        2,
        3,
        4,
        5,
        6,
    ]


@pytest.mark.parametrize("suffix", [".audio", ".pdf"])
def test_verify_check_returns_final_tie_findings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    source = tied_score()
    final = tied_score()
    final.bars[2].to_coda = True
    (tmp_path / "Song-final.musicxml").write_text(musicxml.write(final), encoding="utf-8")
    monkeypatch.setattr(verify, "decode", lambda _path: source)
    monkeypatch.setattr(verify, "song_of", lambda *_args: Song("Song", "C", 0, "C", 0, "up", 0, "Song"))
    monkeypatch.setattr(verify.launch, "mscore", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(verify, "stored_chord_names", lambda _path: [])
    assert "bar 3 part 1: tie to bar 4 diverges in played order" in verify.check(
        tmp_path / f"Song{suffix}",
        tmp_path,
        tmp_path,
    )
