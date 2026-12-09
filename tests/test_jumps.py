"""Jumps: every jump the model holds is written as a word the import keeps and read back as MuseScore's own element."""

import json
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction

import pytest

from muse import jumps, launch, musicxml, navigate, port, song, writerfile
from muse.audio import TimedChord
from muse.model import Bar, Event, Head, Score


def bars(count: int) -> list[Bar]:
    return [Bar(number, 0, 0.0, 1.0, Fraction(4)) for number in range(1, count + 1)]


def correct_targets(tmp_path: pathlib.Path, score: Score, targets: list[tuple[int, int]]) -> None:
    entries = [
        {"bar": number, "kind": "jump-target", "segno": target, "evidence": "numbered signs and measured route"}
        for number, target in targets
    ]
    (tmp_path / "corrections.json").write_text(json.dumps({"song-C": entries}), encoding="utf-8")
    song.apply_corrections(tmp_path / "song-C.mscz", score)


@pytest.mark.musescore
def test_jump_target_corrections_reach_distinct_segnos_in_model_and_musescore(tmp_path: pathlib.Path) -> None:
    score = Score(bars(6), [], [], minor=False)
    score.bars[0].time, score.bars[0].key = (4, 4), 0
    for bar, step in zip(score.bars, "CDEFGA", strict=True):
        bar.voices = [[Event(0.0, [Head(0.0, 0.0, step, 4)], Fraction(4))]]
    score.bars[0].segno = score.bars[2].segno = True
    score.bars[1].fine = True
    score.bars[3].dal_segno, score.bars[3].jump_until = True, "end"
    score.bars[5].dal_segno, score.bars[5].jump_until = True, "fine"
    correct_targets(tmp_path, score, [(4, 3), (6, 1)])
    assert score.bars[0].segno_label != score.bars[2].segno_label
    assert score.bars[3].jump_to == score.bars[2].segno_label
    assert score.bars[5].jump_to == score.bars[0].segno_label
    expected = [1, 2, 3, 4, 3, 4, 5, 6, 1, 2]
    assert navigate.expected_order(score) == expected
    xml, built, unrolled = (tmp_path / name for name in ("song.musicxml", "song.mscz", "unrolled.mscx"))
    xml.write_text(musicxml.write(score), encoding="utf-8")
    port.run("-o", str(built), str(xml))
    port.real_jumps(built, score)
    with zipfile.ZipFile(built) as archive:
        root = ET.fromstring(archive.read("song.mscx"))
    assert [marker.findtext("label") for marker in root.iter("Marker") if marker.findtext("label") != "fine"] == [
        score.bars[0].segno_label,
        score.bars[2].segno_label,
    ]
    assert [jump.findtext("jumpTo") for jump in root.iter("Jump")] == [
        score.bars[3].jump_to,
        score.bars[5].jump_to,
    ]
    launch.mscore(["--unroll-repeats", "-o", str(unrolled), str(built)], 240, check=True)
    played = [
        sorted(int(pitch.text or 0) for pitch in measure.findall(".//Note/pitch"))
        for measure in ET.parse(unrolled).findall("Score/Staff/Measure")
    ]
    assert played == [navigate.signature(score.bars[number - 1], 0) for number in expected]


@pytest.mark.parametrize("target", [0, 2, 7])
def test_jump_target_refuses_a_missing_segno_by_name(tmp_path: pathlib.Path, target: int) -> None:
    score = Score(bars(6), [], [])
    score.bars[0].segno = True
    score.bars[5].dal_segno = True
    with pytest.raises(song.SongRefusedError, match=rf"song-C bar 6: segno bar {target} holds no segno"):
        correct_targets(tmp_path, score, [(6, target)])


def test_jump_target_refuses_a_bar_without_a_ds_jump(tmp_path: pathlib.Path) -> None:
    score = Score(bars(2), [], [])
    score.bars[0].segno = True
    with pytest.raises(song.SongRefusedError, match=r"song-C bar 2: jump-target requires a D.S. jump"):
        correct_targets(tmp_path, score, [(2, 1)])


def test_jump_target_labels_avoid_native_collisions_and_allow_shared_targets(tmp_path: pathlib.Path) -> None:
    score = Score(bars(6), [], [])
    score.bars[0].segno = score.bars[1].segno = True
    score.bars[1].segno_label = "segno-bar-1"
    score.bars[4].dal_segno = score.bars[5].dal_segno = True
    correct_targets(tmp_path, score, [(5, 1), (6, 1)])
    assert score.bars[0].segno_label == "segno-bar-1-target"
    assert score.bars[4].jump_to == score.bars[5].jump_to == score.bars[0].segno_label
    assert score.bars[1].segno_label == "segno-bar-1"


def test_jump_target_keeps_shared_labels_when_another_correction_frees_a_collision(tmp_path: pathlib.Path) -> None:
    score = Score(bars(6), [], [])
    score.bars[0].segno = score.bars[1].segno = True
    score.bars[1].segno_label = "segno-bar-1"
    for bar in score.bars[3:]:
        bar.dal_segno = True
    correct_targets(tmp_path, score, [(4, 1), (5, 2), (6, 1)])
    assert score.bars[0].segno_label == score.bars[3].jump_to == score.bars[5].jump_to == "segno-bar-1-target"
    assert score.bars[1].segno_label == score.bars[4].jump_to == "segno-bar-2"


@pytest.mark.parametrize(
    ("change", "target", "until", "continue_at"),
    [
        ({"dal_segno": True, "jump_to": "segno", "jump_until": "coda"}, "segno", "coda", "codab"),
        ({"dal_segno": True, "jump_to": "segno2", "jump_until": "fine"}, "segno2", "fine", ""),
        ({"dal_segno": True, "jump_to": "segno1", "jump_until": None}, "segno1", "", ""),
        ({"da_capo": True, "jump_to": "start", "jump_until": "fine"}, "start", "fine", ""),
        ({"da_capo": True, "jump_to": "start", "jump_until": None}, "start", "", ""),
    ],
)
def test_every_jump_round_trips_to_its_own_element(
    change: dict[str, object],
    target: str,
    until: str,
    continue_at: str,
) -> None:
    bar = bars(1)[0]
    for name, value in change.items():
        setattr(bar, name, value)
    element = jumps.jump_word(musicxml.jump_word_of(bar))
    assert element is not None
    assert f"<jumpTo>{target}</jumpTo>" in element
    assert f"<playUntil>{until}</playUntil>" in element
    assert f"<continueAt>{continue_at}</continueAt>" in element


def test_a_numbered_segno_and_fine_become_labelled_markers_and_other_words_stay_text() -> None:
    assert "<label>segno2</label>" in (jumps.jump_word("Segno2") or "")
    assert "<markerType>fine</markerType>" in (jumps.jump_word("Fine") or "")
    for word in ("Fine print", "D.S. fill", "Segno", "Coda"):
        assert jumps.jump_word(word) is None


def test_an_unprinted_sign_stays_hidden_when_it_becomes_an_element() -> None:
    hidden = "<StaffText><visible>0</visible><text>Fine</text></StaffText>"
    text = f"<Measure><voice>{hidden}<Chord/></voice></Measure>"
    rewritten = jumps.rewrite(text, {}, jumps.sign_marker)
    assert "<Marker><visible>0</visible>" in rewritten
    plain = "<Measure><voice><StaffText><text>Fine</text></StaffText></voice></Measure>"
    shown = jumps.rewrite(plain, {}, jumps.sign_marker)
    assert "<Marker><style>" in shown


def test_a_writer_file_chord_inside_a_held_note_keeps_its_offset() -> None:
    measure = ET.fromstring(
        "<score-partwise><part id='P1'><measure number='1'><attributes><divisions>4</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        "<harmony><root><root-step>F</root-step></root><kind text='sus'>suspended-fourth</kind></harmony>"
        "<harmony><root><root-step>F</root-step></root><kind text=''>major</kind><offset>8</offset></harmony>"
        "<note><pitch><step>F</step><octave>4</octave></pitch><duration>16</duration><voice>1</voice>"
        "<type>whole</type></note></measure></part></score-partwise>",
    )
    chords = writerfile.read(measure, "fixture").bars[0].chords
    timed = [chord for chord in chords if isinstance(chord, TimedChord)]
    assert len(timed) == len(chords)
    assert [chord.onset for chord in timed] == [Fraction(0), Fraction(2)]


def test_the_walk_follows_da_capo_numbered_segnos_and_fine() -> None:
    score = Score(bars(6), [], [])
    score.bars[1].fine = True
    score.bars[5].da_capo, score.bars[5].jump_to = True, "start"
    assert navigate.expected_order(score) == [1, 2, 3, 4, 5, 6, 1, 2]
    numbered = Score(bars(6), [], [])
    numbered.bars[1].segno, numbered.bars[1].segno_label = True, "segno1"
    numbered.bars[3].segno, numbered.bars[3].segno_label = True, "segno2"
    numbered.bars[5].dal_segno, numbered.bars[5].jump_to = True, "segno2"
    assert navigate.expected_order(numbered) == [1, 2, 3, 4, 5, 6, 4, 5, 6]


@pytest.mark.parametrize("play_repeats", [False, True])
def test_a_jump_replays_repeats_only_when_requested_and_releases_later_repeats(*, play_repeats: bool) -> None:
    score = Score(bars(6), [], [])
    score.bars[0].repeat_start = True
    score.bars[1].repeat_end = True
    score.bars[3].da_capo = True
    score.bars[3].jump_until = "end"
    score.bars[3].jump_play_repeats = play_repeats
    score.bars[4].repeat_start = True
    score.bars[5].repeat_end = True
    replay = [1, 2, 1, 2, 3, 4] if play_repeats else [1, 2, 3, 4]
    assert navigate.expected_order(score) == [1, 2, 1, 2, 3, 4, *replay, 5, 6, 5, 6]


@pytest.mark.musescore
def test_duplicate_segno_labels_land_at_the_last_marker_before_each_jump(tmp_path: pathlib.Path) -> None:
    score = Score(bars(7), [], [], minor=False)
    score.bars[0].time, score.bars[0].key = (4, 4), 0
    for bar, step in zip(score.bars, "CDEFGAB", strict=True):
        bar.voices = [[Event(0.0, [Head(0.0, 0.0, step, 4)], Fraction(4))]]
    score.bars[0].segno = True
    score.bars[1].fine = True
    score.bars[2].segno = True
    score.bars[3].dal_segno, score.bars[3].jump_until = True, "fine"
    score.bars[4].segno = True
    score.bars[5].dal_segno, score.bars[5].jump_until = True, "end"
    score.bars[6].segno = True
    expected_order = [1, 2, 3, 4, 3, 4, 5, 6, 5, 6, 7]
    assert navigate.expected_order(score) == expected_order
    xml, built, unrolled = (tmp_path / name for name in ("song.musicxml", "song.mscz", "unrolled.mscx"))
    xml.write_text(musicxml.write(score), encoding="utf-8")
    port.run("-o", str(built), str(xml))
    port.real_jumps(built, score)
    launch.mscore(["--unroll-repeats", "-o", str(unrolled), str(built)], 240, check=True)
    played = [
        sorted(int(pitch.text or 0) for pitch in measure.findall(".//Note/pitch"))
        for measure in ET.parse(unrolled).findall("Score/Staff/Measure")
    ]
    assert played == [navigate.signature(score.bars[number - 1], 0) for number in expected_order]


def test_native_route_labels_and_repeat_settings_survive_the_import(tmp_path: pathlib.Path) -> None:
    score = Score(bars(3), [], [])
    score.bars[0].segno, score.bars[0].segno_label = True, "verse"
    score.bars[1].to_coda, score.bars[1].to_coda_label = True, "leave"
    score.bars[1].dal_segno, score.bars[1].jump_to = True, "verse"
    score.bars[1].jump_until, score.bars[1].jump_continue = "leave", "tail"
    score.bars[1].jump_play_repeats = True
    score.bars[2].coda, score.bars[2].coda_label = True, "tail"
    path = tmp_path / "song.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "song.mscx",
            '<museScore><Score><Staff id="1"><Measure><voice><StaffText><text><sym>segno</sym></text>'
            "</StaffText></voice></Measure><Measure><voice><StaffText><text>To Coda</text></StaffText>"
            "<StaffText><text>D.S.</text></StaffText></voice></Measure><Measure><voice>"
            "<StaffText><text><sym>coda</sym></text></StaffText></voice></Measure></Staff></Score></museScore>",
        )
    port.real_jumps(path, score)
    with zipfile.ZipFile(path) as archive:
        root = ET.fromstring(archive.read("song.mscx"))
    assert [marker.findtext("label") for marker in root.iter("Marker")] == ["verse", "leave", "tail"]
    jump = root.find(".//Jump")
    assert jump is not None
    assert [jump.findtext(tag) for tag in ("jumpTo", "playUntil", "continueAt", "playRepeats")] == [
        "verse",
        "leave",
        "tail",
        "1",
    ]
    assert navigate.expected_order(score) == [1, 2, 1, 2, 3]


@pytest.mark.musescore
@pytest.mark.parametrize("play_repeats", [False, True])
@pytest.mark.parametrize("ending", ["end", "fine", "coda"])
def test_jump_repeat_policy_matches_musescore(
    tmp_path: pathlib.Path,
    ending: str,
    *,
    play_repeats: bool,
) -> None:
    score = Score(bars(6), [], [], minor=False)
    score.bars[0].time, score.bars[0].key = (4, 4), 0
    for bar, step in zip(score.bars, "CDEFGA", strict=True):
        bar.voices = [[Event(0.0, [Head(0.0, 0.0, step, 4)], Fraction(4))]]
    score.bars[0].repeat_start = True
    score.bars[1].repeat_end = True
    score.bars[3].da_capo = True
    score.bars[3].jump_until = ending
    score.bars[3].jump_play_repeats = play_repeats
    score.bars[1].fine = ending == "fine"
    score.bars[1].to_coda = ending == "coda"
    score.bars[4].coda = ending == "coda"
    score.bars[4].repeat_start = True
    score.bars[5].repeat_end = True
    replay = [1, 2, 1, 2] if play_repeats else [1, 2]
    tails = {"end": [3, 4, 5, 6, 5, 6], "fine": [], "coda": [5, 6, 5, 6]}
    route = [1, 2, 1, 2, 3, 4, *replay, *tails[ending]]
    assert navigate.expected_order(score) == route
    xml, built, unrolled = (tmp_path / name for name in ("song.musicxml", "song.mscz", "unrolled.mscx"))
    xml.write_text(musicxml.write(score), encoding="utf-8")
    port.run("-o", str(built), str(xml))
    port.real_jumps(built, score)
    launch.mscore(["--unroll-repeats", "-o", str(unrolled), str(built)], 240, check=True)
    played = [
        sorted(int(pitch.text or 0) for pitch in measure.findall(".//Note/pitch"))
        for measure in ET.parse(unrolled).findall("Score/Staff/Measure")
    ]
    expected = [navigate.signature(score.bars[number - 1], 0) for number in route]
    assert played == expected
