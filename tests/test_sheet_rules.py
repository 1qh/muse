"""Repeat edges and chord spellings from the native sheets."""

import copy
import functools
import os
import pathlib
import shutil
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable
from fractions import Fraction

import pytest

from muse import gate, layout, port, song, spelling
from muse.model import Bar, Chord, Event, Head, Score


def source(name: str) -> pathlib.Path:
    return next(
        path
        for folder in os.environ["MUSE_SOURCES"].split(os.pathsep)
        for path in pathlib.Path(folder).glob(f"{name}-*.mscz")
    )


@functools.cache
def decoded(name: str) -> Score:
    return song.decode(source(name))


@pytest.mark.parametrize("variant", [port.ORIGINAL, port.TONE, port.PIANO])
def test_dungbuong_repeats_own_their_lines(variant: str) -> None:
    score = copy.deepcopy(decoded("DungBuongTayAnh"))
    starts = layout.plan(score, [10.0] * len(score.bars), 100.0, variant)
    assert {18, 22, 35} <= starts


@pytest.mark.parametrize("number", [15, 19, 31])
def test_dungbuong_bass_is_the_third_of_csharp(number: int) -> None:
    score = copy.deepcopy(decoded("DungBuongTayAnh"))
    chord = next(chord for chord in score.bars[number - 1].chords if chord.bass is not None)
    assert (chord.root, chord.root_alter, chord.bass, chord.bass_alter) == ("C", 1, "E", 1)


def test_timem_root_uses_the_gminor_scale() -> None:
    score = copy.deepcopy(decoded("TimEm"))
    assert any((chord.root, chord.root_alter) == ("E", -1) for chord in score.bars[65].chords)
    assert all((chord.root, chord.root_alter) != ("D", 1) for chord in score.bars[65].chords)


@pytest.mark.parametrize(
    ("chord", "key", "wanted"),
    [
        (Chord(0, "D", 1, ""), -2, "Eb"),
        (Chord(0, "F", 0, ""), 6, "E#"),
        (Chord(0, "D", -1, ""), 1, "Db"),
        (Chord(0, "D", 0, "", "G", -1), -2, "D/F#"),
        (Chord(0, "D", 0, "m", "F", 1), 1, "Dm/F#"),
        (Chord(0, "B", -1, "+", "G", -1), -6, "Bb+/F#"),
        (Chord(0, "C", 1, "o7", "A", 1), 6, "C#o7/Bb"),
        (Chord(0, "D", 0, "7b9", "D", 1), 1, "D7b9/Eb"),
        (Chord(0, "D", 0, "sus2", "F", -1), 1, "Dsus2/E"),
    ],
)
def test_chord_spelling_follows_scale_and_quality(chord: Chord, key: int, wanted: str) -> None:
    assert spelling.name(spelling.spelled(chord, key)) == wanted


def test_key_changes_do_not_respell_source_notes() -> None:
    head = Head(0, 0, "D", 4, alter=-1)
    bars = [
        Bar(1, 0, 0, 1, Fraction(4), key=-2, chords=[Chord(0, "D", 1, "")]),
        Bar(2, 0, 0, 1, Fraction(4), key=2, chords=[Chord(0, "D", 1, "")], voices=[[Event(0, [head], Fraction(4))]]),
    ]
    score = Score(bars, [], [])
    spelling.normalize(score)
    assert [spelling.name(bar.chords[0]) for bar in score.bars] == ["Eb", "D#"]
    assert (head.step, head.alter) == ("D", -1)


@pytest.mark.parametrize("bass_tag", ["base", "bass"])
@pytest.mark.parametrize("nested", [False, True])
def test_saved_score_refuses_gflat_bass_and_restores_by_copy(
    tmp_path: pathlib.Path,
    bass_tag: str,
    *,
    nested: bool,
) -> None:
    good = tmp_path / "good.mscz"
    target = tmp_path / "score.mscz"
    text = (
        '<museScore><Score><Staff id="1"><Measure><voice><KeySig><concertKey>1</concertKey></KeySig>'
        f"<Harmony><root>16</root><name/><{bass_tag}>20</{bass_tag}></Harmony>"
        "</voice></Measure></Staff></Score></museScore>"
    )
    if nested:
        text = text.replace("<Harmony>", "<Harmony><harmonyInfo>").replace("</Harmony>", "</harmonyInfo></Harmony>")
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("score.mscx", text)
    shutil.copyfile(good, target)
    assert spelling.problems(target) == []
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("score.mscx", text.replace(f"<{bass_tag}>20", f"<{bass_tag}>8"))
    assert spelling.problems(target) == ["bar 1 staff 1: chord D/Gb must be D/F#"]
    shutil.copyfile(good, target)
    assert spelling.problems(target) == []


def test_repeat_end_gate_refuses_midline_and_restores_by_copy(tmp_path: pathlib.Path) -> None:
    score = copy.deepcopy(decoded("DungBuongTayAnh"))
    widths = [10.0] * len(score.bars)
    widths[-1] = 60.0
    starts = layout.plan(score, widths, 100.0)
    good = tmp_path / "good.mscz"
    target = tmp_path / "score.mscz"
    root = ET.Element("museScore")
    native_score = ET.SubElement(root, "Score")
    ET.SubElement(native_score, "metaTag", name=port.WIDE_BARS_TAG).text = ",".join(map(str, sorted(score.wide_bars)))
    ET.SubElement(ET.SubElement(native_score, "Part"), "Staff", id="1")
    staff = ET.SubElement(native_score, "Staff", id="1")
    for bar in score.bars:
        measure = ET.SubElement(staff, "Measure")
        voice = ET.SubElement(measure, "voice")
        harmony = ET.SubElement(voice, "Harmony")
        ET.SubElement(harmony, "root").text = "14"
        if bar.number + 1 in starts:
            ET.SubElement(ET.SubElement(measure, "LayoutBreak"), "subtype").text = "line"
    text = ET.tostring(root)
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("score.mscx", text)
    shutil.copyfile(good, target)
    assert port.chord_starts(target, score) == []
    measure = staff.findall("Measure")[20]
    measure.remove(next(measure.iter("LayoutBreak")))
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("score.mscx", ET.tostring(root))
    assert "bar 21: repeat closes inside a line" in port.chord_starts(target, score)
    shutil.copyfile(good, target)
    assert port.chord_starts(target, score) == []


@pytest.mark.parametrize("direction", ["", "up"])
def test_gate_checks_spelling_for_every_built_variant(tmp_path: pathlib.Path, direction: str) -> None:
    info = song.Song("Example", "Dm", -1, "Em", 1, direction, 2, "Example")
    labels: list[str] = []

    def guarded(label: str, _step: Callable[[], list[str]]) -> None:
        labels.append(label)

    gate._line_checks(guarded, tmp_path, tmp_path, info, Score([], [], []))
    assert {"chord spelling original", "chord spelling piano"} <= set(labels)
    assert ("chord spelling tone" in labels) == bool(direction)
    assert {"repeat edges original", "repeat edges piano"} <= set(labels)
    assert ("repeat edges tone" in labels) == bool(direction)
    assert {"lone bar width original", "lone bar width piano"} <= set(labels)
    assert ("lone bar width tone" in labels) == bool(direction)


def test_gate_cache_tracks_the_native_tone_score(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = song.Song("Example", "Dm", -1, "Em", 1, "up", 2, "Example")
    out = tmp_path / "sheets"
    work = tmp_path / "work"
    work.mkdir()
    (out / info.name).mkdir(parents=True)
    (out / info.score_file).write_bytes(b"original")
    (work / "Example-piano-final.mscz").write_bytes(b"piano")
    tone = work / "Example-tone.mscz"
    tone.write_bytes(b"tone")
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(gate, "song_of", lambda _src: info)
    monkeypatch.setattr(gate, "gate_key", lambda _src: "proof")
    monkeypatch.setattr(gate, "check_song", lambda *_args: ([], []))
    source_path = tmp_path / "Example-Dm.mscz"
    assert gate.cached_check(source_path, out, work)[2] is False
    assert gate.cached_check(source_path, out, work)[2] is True
    tone.write_bytes(b"changed")
    assert gate.cached_check(source_path, out, work)[2] is False


def test_inserted_repeat_is_judged_against_global_staff_breaks(tmp_path: pathlib.Path) -> None:
    good = tmp_path / "good.mscz"
    target = tmp_path / "score.mscz"
    root = ET.Element("museScore")
    score = ET.SubElement(root, "Score")
    for staff_number in (1, 2):
        staff = ET.SubElement(score, "Staff", id=str(staff_number))
        for number in range(1, 5):
            measure = ET.SubElement(staff, "Measure")
            if number == 1:
                ET.SubElement(measure, "startRepeat")
            if number == 2:
                ET.SubElement(measure, "endRepeat")
                if staff_number == 1:
                    ET.SubElement(ET.SubElement(measure, "LayoutBreak"), "subtype").text = "line"
    with zipfile.ZipFile(good, "w") as archive:
        archive.writestr("score.mscx", ET.tostring(root))
    shutil.copyfile(good, target)
    assert port.repeat_file_problems(target) == []
    ET.SubElement(staff.findall("Measure")[2], "endRepeat")
    with zipfile.ZipFile(target, "w") as archive:
        archive.writestr("score.mscx", ET.tostring(root))
    assert port.repeat_file_problems(target) == ["bar 3: repeat closes inside a line"]
    shutil.copyfile(good, target)
    assert port.repeat_file_problems(target) == []


@pytest.mark.parametrize(
    ("name", "forced"),
    [
        ("ConLaiGiSauConMua", {5}),
        ("EmLaHanhPhucTrongAnh", {28}),
        ("BanLong", {19}),
        ("DungBuongTayAnh", {35}),
        ("VetThuongChuaLanh", {11, 45}),
    ],
)
@pytest.mark.parametrize("variant", [port.ORIGINAL, port.TONE, port.PIANO])
def test_repeat_forced_lone_bars_use_the_wide_form(name: str, forced: set[int], variant: str) -> None:
    score = copy.deepcopy(decoded(name))
    starts = layout.plan(score, [10.0] * len(score.bars), 100.0, variant)
    assert forced <= score.wide_bars
    assert forced <= starts
    assert {number + 1 for number in forced if number < len(score.bars)} <= starts


@pytest.mark.parametrize("share", [0.59, 0.6, 1.0])
def test_forced_lone_bar_must_print_wide(tmp_path: pathlib.Path, share: float) -> None:
    path = tmp_path / "score.mscz"
    root = ET.Element("museScore")
    native = ET.SubElement(root, "Score")
    ET.SubElement(native, "metaTag", name=port.WIDE_BARS_TAG).text = "3"
    ET.SubElement(ET.SubElement(native, "Part"), "Staff", id="1")
    staff = ET.SubElement(native, "Staff", id="1")
    positions = ET.Element("score")
    for number, width in enumerate([400.0, 400.0, 800.0 * share, 400.0, 400.0], 1):
        measure = ET.SubElement(staff, "Measure")
        ET.SubElement(measure, "voice")
        if number == 3:
            ET.SubElement(measure, "endRepeat")
        if number in {2, 3}:
            ET.SubElement(ET.SubElement(measure, "LayoutBreak"), "subtype").text = "line"
        ET.SubElement(positions, "element", sx=str(width * 200))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("score.mscx", ET.tostring(root))
        archive.writestr(
            "score_style.mss",
            f"<museScore><Style><pagePrintableWidth>{800 / 72}</pagePrintableWidth></Style></museScore>",
        )
    ET.ElementTree(positions).write(tmp_path / "score.mpos")
    failures = port.lone_bar_problems(path, tmp_path / "score.pdf")
    assert failures == (["bar 3: lone bar prints below 60% of a line"] if share < 0.6 else [])


def test_forced_silent_bar_keeps_source_silence_only_in_wide_form() -> None:
    score = Score([Bar(number, 0, 0, 1, Fraction(4)) for number in range(1, 6)], [], [])
    score.bars[1].repeat_end = True
    score.bars[3].repeat_start = True
    opening = {1, 3, 4}
    assert port.line_findings(score, opening, {3}, {3}) == []
    assert port.line_findings(score, opening, {3}, set()) == [
        "bar 3: line starts without its chord",
        "bar 3: lone bar on a line",
    ]
    score.bars[1].repeat_end = False
    score.bars[3].repeat_start = False
    assert port.line_findings(score, opening, {3}, {3}) == ["bar 3: line starts without its chord"]
