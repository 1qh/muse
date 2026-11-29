import json
import os
from pathlib import Path

import pymupdf
import pytest
from test_audio import readings

from muse import orchestral, song


def test_sources_mix_pdf_and_audio_in_name_order(tmp_path: Path) -> None:
    pdf = tmp_path / "Zulu-C.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Zulu")
        doc.save(pdf)
    folder = readings(tmp_path / "Alpha-C.audio")
    (tmp_path / "Ignored-C.audio").write_text("not a readings folder", encoding="utf-8")
    assert song.sources(tmp_path) == [folder, pdf]


@pytest.mark.parametrize("separate", [False, True])
def test_sources_refuse_repeated_names_across_kinds(tmp_path: Path, *, separate: bool) -> None:
    pdf = tmp_path / "Same-C.pdf"
    with pymupdf.open() as doc:
        doc.new_page()
        doc.save(pdf)
    other = tmp_path / "other" if separate else tmp_path
    other.mkdir(exist_ok=True)
    readings(other / "Same-Em.audio")
    folders = Path(f"{tmp_path}{os.pathsep}{other}") if separate else tmp_path
    with pytest.raises(song.SongRefusedError, match=r"song names repeat.*Same"):
        song.sources(folders)


def test_encoding_uses_audio_suffix_without_opening(tmp_path: Path) -> None:
    assert song.encoding(tmp_path / "Missing-C.audio") == "audio"


def test_audio_in_full_score_folder_is_not_orchestral(tmp_path: Path) -> None:
    assert not song.is_orchestral(tmp_path / orchestral.FOLDER / "Tune-C.audio")


@pytest.mark.parametrize(
    ("key", "chord", "pitch", "signature"),
    [("C", "C:maj", 72, (False, 0)), ("Em", "E:min", 76, (True, 1))],
)
def test_audio_song_takes_title_and_key(
    tmp_path: Path,
    key: str,
    chord: str,
    pitch: int,
    *,
    signature: tuple[bool, int],
) -> None:
    minor, fifths = signature
    folder = readings(
        tmp_path / f"Tune-{key}.audio",
        chords=f"0\t4\t{chord}\n",
        notes=[{"end": 4, "pitch": pitch, "start": 0}],
    )
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "The supplied title"}), encoding="utf-8")
    score = song.decode(folder)
    info = song.song_of(folder)
    assert score.bars[0].key == fifths
    assert score.minor is minor
    assert (info.name, info.source_key, info.source_fifths) == ("Tune", key, fifths)
    assert info.title == "The supplied title"
    assert not info.orchestral


def test_audio_decode_sets_mode_from_name(tmp_path: Path) -> None:
    folder = readings(tmp_path / "Tune-Am.audio")
    assert song.decode(folder).minor is True


@pytest.mark.parametrize("overrides", [None, {}, {"Other": "Another title"}, {"Tune": ""}])
def test_audio_song_without_title_refuses_naming_file(tmp_path: Path, overrides: dict[str, str] | None) -> None:
    folder = readings(tmp_path / "Tune-C.audio")
    if overrides is not None:
        (tmp_path / "titles.json").write_text(json.dumps(overrides), encoding="utf-8")
    with pytest.raises(song.SongRefusedError, match=r"Tune-C\.audio:.*titles\.json"):
        song.song_of(folder)


def test_title_of_refuses_audio_even_with_override(tmp_path: Path) -> None:
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "The supplied title"}), encoding="utf-8")
    with pytest.raises(song.SongRefusedError, match=r"Tune-C\.audio:.*titles\.json"):
        song.title_of(tmp_path / "Tune-C.audio")


@pytest.mark.parametrize("supplied_score", [False, True])
def test_audio_song_refuses_key_disagreement(tmp_path: Path, *, supplied_score: bool) -> None:
    folder = readings(tmp_path / "Tune-D.audio")
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "The supplied title"}), encoding="utf-8")
    score = song.decode(folder) if supplied_score else None
    with pytest.raises(song.SongRefusedError, match=r"Tune-D\.audio: name says D \(2 fifths\).*0 fifths"):
        song.song_of(folder, score)
