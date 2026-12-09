"""Recording routes keep repeated phrases and a separate final cadence."""

import copy
import json
import pathlib
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest
from test_extension import chord, held, imported
from test_jumps import bars

from muse import chordseat, launch, layout, musicxml, navigate, port, song
from muse.audio import TimedChord
from muse.model import Event, Head, Score
from muse.render import BATCHER


def recording_score() -> Score:
    score = Score(bars(34), [], [], minor=False)
    score.bars[0].key, score.bars[0].time = 0, (4, 4)
    for index, bar in enumerate(score.bars):
        head = Head(0.0, 0.0, "CDEFGAB"[index % 7], 2 + index // 7)
        bar.voices = [[Event(0.0, [head], Fraction(4))]]
    for number in (10, 18, 30):
        score.bars[number - 1].repeat_start = True
    for number in (13, 21, 33):
        score.bars[number - 1].repeat_end = True
    score.bars[32].volta = score.bars[32].volta_stop = "1"
    score.bars[33].volta = score.bars[33].volta_stop = "2"
    score.bars[5].segno = score.bars[13].segno = True
    score.bars[20].to_coda = score.bars[29].coda = True
    score.bars[28].dal_segno = score.bars[33].dal_segno = True
    score.bars[28].jump_until, score.bars[28].jump_continue = "coda", "codab"
    score.bars[33].jump_until = "fine"
    score.bars[12].fine = True
    score.bars[12].unprinted.add("fine")
    score.bars[-1].final = True
    score.bars[12].chords = [TimedChord(100.0, "D", 1, "sus", None, 0, Fraction(1))]
    return score


def route_entries() -> list[dict[str, object]]:
    return [
        {"bar": 6, "kind": "route", "fields": {"segno_label": "segno2"}},
        {"bar": 14, "kind": "route", "fields": {"segno_label": "segno1"}},
        {"bar": 29, "kind": "route", "fields": {"jump_to": "segno1", "jump_play_repeats": True}},
        {"bar": 34, "kind": "route", "fields": {"jump_to": "segno2"}},
        {"bar": 34, "kind": "ending", "exit": 9, "cadence": 13},
    ]


def corrected(tmp_path: pathlib.Path, entries: list[dict[str, object]]) -> Score:
    (tmp_path / song.CORRECTIONS_FILE).write_text(json.dumps({"fixture-C": entries}), encoding="utf-8")
    score = recording_score()
    song.apply_corrections(tmp_path / "fixture-C.mscz", score)
    return score


def recording_order() -> list[int]:
    return [
        *range(1, 14),
        *range(10, 14),
        *range(14, 22),
        *range(18, 22),
        *range(22, 30),
        *range(14, 22),
        *range(18, 22),
        *range(30, 34),
        *range(30, 33),
        34,
        *range(6, 10),
        35,
    ]


def test_recording_form_has_62_bars_and_an_independent_final_cadence(tmp_path: pathlib.Path) -> None:
    score = corrected(tmp_path, route_entries())
    order = navigate.expected_order(score)
    assert len(order) == 62
    assert order == recording_order()
    assert order[45:49] == [18, 19, 20, 21]
    assert order[57:61] == [6, 7, 8, 9]
    assert order[61] == 35
    assert score.bars[5].segno_label == score.bars[33].jump_to == "segno2"
    assert score.bars[13].segno_label == score.bars[28].jump_to == "segno1"
    final, original = score.bars[-1], score.bars[12]
    assert final.voices == original.voices
    assert final.chords == original.chords
    assert final.chords is not original.chords
    assert final.final
    assert final.coda
    assert not final.repeat_end
    assert not final.fine
    assert final.unprinted == {"coda"}
    assert not final.new_system
    assert not port.must_start_line(final, score.bars[-2])
    assert not score.bars[33].final
    assert original.fine
    assert original.repeat_end
    final.chords.clear()
    assert original.chords


@pytest.mark.parametrize("hidden", [False, True])
def test_only_a_visible_coda_starts_a_section(*, hidden: bool) -> None:
    previous, target = bars(2)
    target.coda = True
    if hidden:
        target.unprinted.add("coda")
    assert port.must_start_line(target, previous) is not hidden


@pytest.mark.musescore
def test_hidden_route_signs_leave_chords_at_the_barline(tmp_path: pathlib.Path) -> None:
    written = [held(number, [chord("C")]) for number in range(1, 5)]
    for bar, sign in zip(written, ("segno", "to_coda", "coda", "fine"), strict=True):
        setattr(bar, sign, True)
        bar.unprinted.add(sign)
    score_path = imported(tmp_path, written, {1})
    pdf = score_path.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score_path, [pdf, pdf.with_suffix(".mpos")], None)
        return pdf

    layout.seat_inked(score_path, rendered, lambda _probe: True)
    assert not layout.read_tag(score_path, "museSeatError")
    assert chordseat.problems(score_path, pdf) == []


@pytest.mark.parametrize("fields", [{}, {"voices": []}, {"jump_play_repeats": "1"}, {"jump_to": ""}, {"segno": 1}])
def test_route_refuses_unknown_fields_and_wrong_types(tmp_path: pathlib.Path, fields: dict[str, object]) -> None:
    with pytest.raises(song.SongRefusedError, match="route"):
        corrected(tmp_path, [{"bar": 29, "kind": "route", "fields": fields}])


@pytest.mark.parametrize("changes", [{"bar": 1}, {"exit": 0}, {"exit": 35}, {"cadence": 0}, {"cadence": 35}])
def test_ending_requires_a_jump_and_existing_bars(tmp_path: pathlib.Path, changes: dict[str, object]) -> None:
    entry = {"bar": 34, "kind": "ending", "exit": 9, "cadence": 13} | changes
    with pytest.raises(song.SongRefusedError, match="ending requires"):
        corrected(tmp_path, [entry])


@pytest.mark.parametrize("sign", ["segno", "coda", "to_coda", "fine"])
@pytest.mark.parametrize("suffix", ["", "-exit"])
def test_ending_refuses_a_label_collision_without_changing_the_score(sign: str, suffix: str) -> None:
    score = recording_score()
    setattr(score.bars[29], sign, True)
    setattr(score.bars[29], f"{sign}_label", f"ending-35{suffix}")
    before = copy.deepcopy(score)
    with pytest.raises(song.SongRefusedError, match="already exists"):
        song._ending(score, {"bar": 34, "exit": 9, "cadence": 13}, "fixture")
    assert score == before


@pytest.mark.musescore
def test_recording_route_matches_every_native_played_bar(tmp_path: pathlib.Path) -> None:
    score = corrected(tmp_path, route_entries())
    xml, built, unrolled = (tmp_path / name for name in ("fixture.musicxml", "fixture.mscz", "played.mscx"))
    xml.write_text(musicxml.write(score), encoding="utf-8")
    port.run("-o", str(built), str(xml))
    port.real_jumps(built, score)
    launch.mscore(["--unroll-repeats", "-o", str(unrolled), str(built)], 240, check=True)
    played = [
        sorted(int(pitch.text or 0) for pitch in measure.findall(".//Note/pitch"))
        for measure in ET.parse(unrolled).findall("Score/Staff/Measure")
    ]
    assert played == [navigate.signature(score.bars[number - 1], 0) for number in recording_order()]
