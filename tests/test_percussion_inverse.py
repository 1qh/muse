"""Percussion-clef pitches remain exact through native transposition checks."""

import pathlib
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction

import pytest
from test_extension import chord, held, imported
from test_hqh_regressions import source

from muse import inverse, launch, layout, port
from muse.model import Head, InstrumentChange, Text
from muse.song import Song

pytestmark = [pytest.mark.musescore]


def test_vetthuong_saved_pitches_survive_percussion_export(tmp_path: pathlib.Path) -> None:
    src = source("VetThuongChuaLanh")
    out, work = tmp_path / "out", tmp_path / "work"
    work.mkdir()
    native = layout.Sheet(src, work, port.ORIGINAL, 1.2).imported()
    final = out / "VetThuongChuaLanh" / src.name
    final.parent.mkdir(parents=True)
    final.write_bytes(native.read_bytes())
    assert inverse.check(src, out, work) == []


@pytest.mark.parametrize("mutated", [False, True])
def test_percussion_sharps_use_the_saved_native_pitch(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    mutated: bool,
) -> None:
    bars = [held(number, [chord("C")]) for number in (1, 2)]
    bars[0].key = -5
    bars[1].clefs = [(1, Fraction(), ("percussion", 2, 0))]
    bars[1].voices[0][0].heads = [Head(10.0, 0.0, "B", 5)]
    bars[1].instrument_changes = [InstrumentChange(Fraction(), "To Drumset", "Drumset", "Drumset", "drum.group.set", 0)]
    bars[1].texts = [Text(10.0, -20.0, [("To Drumset", True, False)], above=True, size=3.0)]
    native = imported(tmp_path, bars, {1})
    source = tmp_path / "Fixture-Bbm.mscz"
    source.write_bytes(native.read_bytes())
    out, work = tmp_path / "out", tmp_path / "work"
    (out / "Fixture").mkdir(parents=True)
    work.mkdir()
    (out / "Fixture" / source.name).write_bytes(native.read_bytes())
    info = Song("Fixture", "Bbm", -5, "Am", 0, "down", -1, "Fixture")
    monkeypatch.setattr(inverse, "song_of", lambda *_args: info)
    original = launch.mscore

    def wrong_pitch(name: str, text: str) -> str:
        if not name.endswith(".mscx"):
            return text
        root = ET.fromstring(text)
        pitch = root.find("./Score/Staff/Measure[2]/voice/Chord/Note/pitch")
        assert pitch is not None
        assert pitch.text == "82"
        pitch.text = "83"
        return ET.tostring(root, encoding="unicode")

    def run(args: list[str], seconds: float, *, check: bool) -> subprocess.CompletedProcess[str]:
        result = original(args, seconds, check=check)
        if mutated and str(work / "Fixture-moved.musicxml") in args:
            layout.rewrite(work / "Fixture-moved.mscz", wrong_pitch)
        return result

    monkeypatch.setattr(launch, "mscore", run)
    problems = inverse.check(source, out, work)
    if mutated:
        assert "bar 2 part 1: [83] vs [82]" in problems
    else:
        assert problems == []
