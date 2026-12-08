"""Audio preflight requires source evidence and preserves every retained syllable."""

import json
from copy import deepcopy
from pathlib import Path

import pymupdf
import pytest
from test_audio import folded_readings, readings

from muse import buildcache, oracle, preflight, song
from muse.model import Lyric, Staff, StaffName


@pytest.fixture
def audio_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = readings(
        tmp_path / "Tune-C.audio",
        notes=[{"end": 2, "pitch": 72, "start": 0}, {"end": 4, "pitch": 72, "start": 2}],
        words=[
            {"end": 1, "line": 0, "lyric": "C", "start": 0},
            {"end": 3, "line": 0, "lyric": "C", "start": 2},
        ],
    )
    (folder / "recording.mp3").write_bytes(b"recording")
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "Tune"}), encoding="utf-8")
    monkeypatch.setattr(buildcache, "tool_identity", lambda: "preflight-test")
    monkeypatch.delenv("MUSE_PRIVATE", raising=False)
    return folder


def test_complete_audio_preflight_skips_printed_oracle(audio_source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oracle, "source_words", lambda _: pytest.fail("audio opened by printed-word oracle"))
    assert not preflight.song_problem(audio_source)


@pytest.mark.parametrize("reading", ["grid.txt", "chords.lab", "melody.json", "words.json"])
def test_audio_preflight_refuses_missing_reading(audio_source: Path, reading: str) -> None:
    (audio_source / reading).unlink()
    problem = preflight.song_problem(audio_source)
    assert "FileNotFoundError" in problem
    assert reading in problem


@pytest.mark.parametrize("reading", ["grid.txt", "chords.lab", "melody.json", "words.json"])
def test_audio_preflight_refuses_unparsable_reading(audio_source: Path, reading: str) -> None:
    (audio_source / reading).write_text("{", encoding="utf-8")
    assert preflight.song_problem(audio_source)


@pytest.mark.parametrize("reading", ["fold.json", "lines-piano.json", "cues.json"])
def test_audio_preflight_validates_optional_readings(audio_source: Path, reading: str) -> None:
    (audio_source / reading).write_text("{", encoding="utf-8")
    assert preflight.song_problem(audio_source)


@pytest.mark.parametrize("titles", [None, {}, {"Other": "Other"}, {"Tune": ""}])
def test_audio_preflight_refuses_missing_title(audio_source: Path, titles: dict[str, str] | None) -> None:
    path = audio_source.parent / "titles.json"
    if titles is None:
        path.unlink()
    else:
        path.write_text(json.dumps(titles), encoding="utf-8")
    problem = preflight.song_problem(audio_source)
    assert "SongRefusedError" in problem
    assert "titles.json" in problem


@pytest.mark.parametrize("replacement", ["", "recording", "recording.wav"])
def test_audio_preflight_requires_recording_file(audio_source: Path, replacement: str) -> None:
    (audio_source / "recording.mp3").unlink()
    if replacement == "recording":
        (audio_source / replacement).write_bytes(b"recording")
    elif replacement:
        (audio_source / replacement).mkdir()
    assert "missing recording.<ext>" in preflight.song_problem(audio_source)


@pytest.mark.parametrize("damage", ["missing", "spelling", "syllabic", "extra", "text-only"])
def test_audio_oracle_refuses_changed_lyrics(audio_source: Path, damage: str) -> None:
    score = song.decode(audio_source)
    sung = [event for bar in score.bars for voice in bar.voices for event in voice if event.lyric is not None]
    if damage == "missing":
        sung[0].lyric = None
    elif damage == "spelling":
        sung[0].lyric = Lyric("c")
    elif damage == "syllabic":
        sung[0].lyric = Lyric("C", "begin")
    elif damage == "extra":
        score.others = [StaffName()]
        for bar in score.bars:
            bar.others = [Staff()]
        score.bars[0].others[0].voices.append([deepcopy(sung[0])])
    else:
        sung[0].lyric = None
        score.bars[0].rehearsal.append("C")
    assert "lyrics differ from words.json" in oracle.problems(audio_source, score, "C")[0]


def test_audio_preflight_runs_lyric_comparison(audio_source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    score = song.decode(audio_source)
    for bar in score.bars:
        for voice in bar.voices:
            for event in voice:
                event.lyric = None
    monkeypatch.setattr(preflight, "decode", lambda _: score)
    assert "lyrics differ from words.json" in preflight.song_problem(audio_source)


def test_audio_oracle_compares_retained_fold_occurrences(tmp_path: Path) -> None:
    folder = folded_readings(tmp_path / "Folded-C.audio")
    score = song.decode(folder)
    assert oracle.problems(folder, score, "Folded") == []
    score.bars[0].voices[0][0].lyric = None
    assert "first" in oracle.problems(folder, score, "Folded")[0]


def test_pdf_oracle_still_requires_printed_words(audio_source: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = audio_source.parent / "Printed-C.pdf"
    with pymupdf.open() as document:
        document.new_page().insert_text((72, 72), "Unrepresented")
        document.save(path)
    (audio_source.parent / "banned.txt").write_text("", encoding="utf-8")
    monkeypatch.setenv("MUSE_PRIVATE", str(audio_source.parent))
    score = song.decode(audio_source)
    assert oracle.problems(path, score, "Printed") == [
        "words printed in the source and not decoded: ['unrepresented']",
    ]
