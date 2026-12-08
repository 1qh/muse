"""Synthetic readings guard the measured audio decoder's musical decisions."""

import json
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from muse import audio, musicxml
from muse.model import Lyric, Score


def readings(
    folder: Path,
    lengths: tuple[int, ...] = (4,),
    chords: str | None = None,
    notes: list[dict[str, Any]] | None = None,
    words: list[dict[str, Any]] | None = None,
) -> Path:
    folder.mkdir(exist_ok=True)
    rows = []
    time = 0
    for length in lengths:
        for beat in range(1, length + 1):
            rows.append(f"{time}\t{beat}\n")
            time += 1
    (folder / "grid.txt").write_text("".join(rows), encoding="utf-8")
    (folder / "chords.lab").write_text(chords if chords is not None else f"0\t{time}\tC:maj\n", encoding="utf-8")
    if notes is None:
        notes = [{"end": time, "pitch": 72, "start": 0}]
    (folder / "melody.json").write_text(json.dumps(notes), encoding="utf-8")
    (folder / "words.json").write_text(json.dumps(words or []), encoding="utf-8")
    return folder


def lyrics(score: Score) -> list[Lyric]:
    return [event.lyric for bar in score.bars for voice in bar.voices for event in voice if event.lyric is not None]


def test_grid_defines_bars_meter_and_final_interval(tmp_path: Path) -> None:
    folder = readings(tmp_path, (3, 4))
    (folder / "grid.txt").write_text(
        "0\t3\n1\t1\n2\t2\n3\t3\n4\t1\n5\t2\n6\t3\n7\t4\n",
        encoding="utf-8",
    )
    (folder / "chords.lab").write_text("0\t9\tC:maj\n", encoding="utf-8")
    (folder / "melody.json").write_text(json.dumps([{"end": 9, "pitch": 72, "start": 1}]), encoding="utf-8")
    score = audio.decode(folder)
    assert [bar.number for bar in score.bars] == [1, 2]
    assert [bar.length for bar in score.bars] == [Fraction(3), Fraction(4)]
    assert [bar.time for bar in score.bars] == [(3, 4), (4, 4)]
    assert [bar.final for bar in score.bars] == [False, True]
    assert [sum(event.length for event in bar.voices[0]) for bar in score.bars] == [3, 4]
    assert score.bars[1].voices[0][-1].heads[0].tie_stop
    assert score.bars[0].tempo == ("", 60)


def test_chord_change_snaps_to_measured_whole_beat(tmp_path: Path) -> None:
    score = audio.decode(readings(tmp_path, chords="0\t1.7\tC:maj\n1.7\t4\tG:7\n"))
    chords = score.bars[0].chords
    assert [(chord.root, chord.kind, chord.x) for chord in chords] == [("C", "", 0.0), ("G", "7", 200.0)]
    assert [chord.onset for chord in chords if isinstance(chord, audio.TimedChord)] == [0, 2]


def test_subbeat_chord_absorbed_by_longer_neighbour(tmp_path: Path) -> None:
    score = audio.decode(readings(tmp_path, chords="0\t1\tC:maj\n1\t1.25\tF:maj\n1.25\t4\tG:7\n"))
    assert [(chord.root, chord.x) for chord in score.bars[0].chords] == [("C", 0.0), ("G", 100.0)]


def test_subbeat_chord_ties_choose_left_neighbour(tmp_path: Path) -> None:
    score = audio.decode(readings(tmp_path, (5,), chords="0\t2.4\tC:maj\n2.4\t2.6\tF:maj\n2.6\t5\tG:7\n"))
    assert [(chord.root, chord.x) for chord in score.bars[0].chords] == [("C", 0.0), ("G", 300.0)]


def test_relative_mode_does_not_redeclare_signature(tmp_path: Path) -> None:
    chords = "0\t16\tC:maj\n16\t32\tA:min\n"
    score = audio.decode(readings(tmp_path, (4,) * 8, chords=chords))
    assert score.minor is True
    assert [bar.key for bar in score.bars] == [0, None, None, None, None, None, None, None]


def test_sustained_key_change_writes_only_different_signature(tmp_path: Path) -> None:
    chords = "0\t64\tC:maj\n64\t128\tD:maj\n"
    score = audio.decode(readings(tmp_path, (4,) * 32, chords=chords))
    declared = [(bar.number, bar.key) for bar in score.bars if bar.key is not None]
    assert [key for _, key in declared] == [0, 2]
    assert 1 < declared[1][0] <= 24


@pytest.mark.parametrize(("last", "minor"), [("A:min", True), ("C:maj", False)])
def test_last_sounding_tonic_selects_relative_mode(tmp_path: Path, last: str, *, minor: bool) -> None:
    chords = f"0\t2\tC:maj\n2\t3\tA:min\n3\t3.5\t{last}\n3.5\t4\tN\n"
    score = audio.decode(readings(tmp_path, chords=chords))
    assert score.minor is minor
    assert score.bars[0].key == 0
    root = ET.fromstring(musicxml.write(score))
    assert root.findtext("./part/measure/attributes/key/mode") == ("minor" if minor else "major")


def test_each_syllable_keeps_own_note_and_given_spelling(tmp_path: Path) -> None:
    words = [
        {"end": 0.2, "line": 0, "lyric": "Đêm", "start": 0.0, "syllabic": "begin"},
        {"end": 0.4, "line": 0, "lyric": "ơi", "start": 0.2, "syllabic": "end"},
    ]
    notes = [{"end": 0.2, "pitch": 72, "start": 0}, {"end": 0.4, "pitch": 72, "start": 0.2}]
    score = audio.decode(readings(tmp_path, notes=notes, words=words))
    voice = score.bars[0].voices[0]
    assert lyrics(score) == [Lyric("Đêm", "begin"), Lyric("ơi", "end")]
    assert [(event.onset, event.length) for event in voice if event.lyric is not None] == [
        (Fraction(0), Fraction(1, 4)),
        (Fraction(1, 4), Fraction(1, 4)),
    ]
    assert all(event.heads for event in voice if event.lyric is not None)
    xml = ET.fromstring(musicxml.write(score))
    assert [node.text for node in xml.findall("./part/measure/note/lyric/text")] == ["Đêm", "ơi"]
    assert [node.text for node in xml.findall("./part/measure/note/lyric/syllabic")] == ["begin", "end"]


def test_two_syllables_on_one_source_note_are_split(tmp_path: Path) -> None:
    words = [
        {"end": 0.4, "line": 0, "lyric": "one", "start": 0.0},
        {"end": 0.5, "line": 0, "lyric": "two", "start": 0.04},
    ]
    score = audio.decode(readings(tmp_path, words=words))
    assert lyrics(score) == [Lyric("one"), Lyric("two")]
    assert len([event for event in score.bars[0].voices[0] if event.lyric is not None]) == 2


def test_dense_word_bar_uses_thirty_seconds(tmp_path: Path) -> None:
    words = [{"end": index / 5 + 0.1, "line": 0, "lyric": str(index), "start": index / 5} for index in range(20)]
    notes = [{"end": index / 5 + 0.1, "pitch": 72, "start": index / 5} for index in range(20)]
    score = audio.decode(readings(tmp_path, notes=notes, words=words))
    sung = [event for event in score.bars[0].voices[0] if event.lyric is not None]
    assert len(sung) == 20
    assert all(event.length == Fraction(1, 8) for event in sung)
    assert [lyric.text for lyric in lyrics(score)] == [str(index) for index in range(20)]


def fold_plan() -> dict[str, Any]:
    return {
        "bars": [{"beats": list(range(start, start + 4)), "end": start + 4, "start": start} for start in range(0, 16, 4)],
        "jumps": [
            {"coda": "C", "from": "B", "id": "jump", "kind": "segno_coda", "segno": "A", "stop": "coda", "through": "A"},
        ],
        "played_bar_count": 4,
        "playback": [
            {"played_bars": [1, 1], "section": "A"},
            {"played_bars": [2, 2], "section": "B"},
            {"played_bars": [3, 3], "section": "A"},
            {"played_bars": [4, 4], "section": "C"},
        ],
        "playback_bar_map": [1, 2, 1, 3],
        "repeats": [],
        "sections": [
            {"id": "A", "played_bars": [[1, 1], [3, 3]], "times_played": 2, "written_bars": [1, 1]},
            {"id": "B", "played_bars": [[2, 2]], "times_played": 1, "written_bars": [2, 2]},
            {"id": "C", "played_bars": [[4, 4]], "times_played": 1, "written_bars": [3, 3]},
        ],
        "written_bar_count": 3,
    }


def folded_readings(folder: Path) -> Path:
    notes = [{"end": start + 1, "pitch": 72, "start": start} for start in range(0, 16, 4)]
    words = [
        {"end": start + 1, "line": 0, "lyric": text, "start": start}
        for start, text in zip(range(0, 16, 4), ["first", "second", "later", "coda"], strict=True)
    ]
    readings(folder, (4,) * 4, notes=notes, words=words)
    (folder / "fold.json").write_text(json.dumps(fold_plan()), encoding="utf-8")
    return folder


def test_fold_writes_segno_coda_and_first_occurrence_words(tmp_path: Path) -> None:
    score = audio.decode(folded_readings(tmp_path))
    assert len(score.bars) == 3
    assert lyrics(score) == [Lyric("first"), Lyric("second"), Lyric("coda")]
    assert score.bars[0].segno
    assert score.bars[0].to_coda
    assert score.bars[1].dal_segno
    assert score.bars[2].coda
    assert score.bars[2].final
    assert score.bars[2].chords[0].root == "C"
    xml = musicxml.write(score)
    assert "<segno/>" in xml
    assert "<coda/>" in xml
    assert "D.S. al Coda" in xml


@pytest.mark.parametrize("field", ["bars", "playback", "playback_bar_map", "sections"])
def test_fold_refuses_incomplete_coverage(tmp_path: Path, field: str) -> None:
    folder = folded_readings(tmp_path)
    plan = fold_plan()
    plan[field] = plan[field][:-1]
    (folder / "fold.json").write_text(json.dumps(plan), encoding="utf-8")
    with pytest.raises(ValueError, match=r"fold.json"):
        audio.decode(folder)


def test_cues_merge_and_keep_different_folded_occurrence(tmp_path: Path) -> None:
    folder = folded_readings(tmp_path)
    cues = [
        {"bar": 1, "beat": 2, "kind": "entry", "stem": "piano", "text": "Piano in"},
        {"bar": 1, "beat": 2, "kind": "fill", "stem": "drums", "text": "Fill"},
        {"bar": 3, "beat": 2, "kind": "entry", "stem": "piano", "text": "Piano in"},
        {"bar": 3, "beat": 2, "kind": "solo", "stem": "guitar", "text": "Solo"},
    ]
    (folder / "cues.json").write_text(json.dumps(cues), encoding="utf-8")
    score = audio.decode(folder)
    assert len(score.bars[0].texts) == 1
    cue = score.bars[0].texts[0]
    assert cue.x == 100
    assert cue.runs == [
        ("Piano in", False, False),
        (", ", False, False),
        ("Fill", False, True),
        (", ", False, False),
        ("Solo (3)", False, True),
    ]


@pytest.mark.parametrize(
    ("quality", "kind"),
    [
        ("maj", ""),
        ("min", "m"),
        ("7", "7"),
        ("maj7", "maj7"),
        ("min7", "m7"),
        ("dim", "dim"),
        ("aug", "aug"),
        ("sus2", "sus2"),
        ("sus4", "sus4"),
        ("sus4(b7)", "7sus4"),
        ("hdim7", "m7(b5)"),
        ("dim7", "dim7"),
        ("min6", "m6"),
        ("maj6", "6"),
        ("9", "9"),
        ("min9", "m9"),
        ("maj9", "maj9"),
    ],
)
def test_every_reader_harte_quality_and_inversion(tmp_path: Path, quality: str, kind: str) -> None:
    score = audio.decode(readings(tmp_path, chords=f"0\t4\tC:{quality}/b3\n"))
    chord = score.bars[0].chords[0]
    assert chord.root == "C"
    assert chord.root_alter == 0
    assert chord.kind == kind
    assert chord.bass is not None
    assert (audio.NATURALS[chord.bass] + chord.bass_alter) % 12 == 3


def test_unknown_harte_quality_refused_by_name(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"unknown Harte quality.*mystery"):
        audio.decode(readings(tmp_path, chords="0\t4\tC:mystery\n"))


@pytest.mark.parametrize("missing", ["grid.txt", "chords.lab", "melody.json", "words.json"])
def test_missing_required_reading_names_file(tmp_path: Path, missing: str) -> None:
    folder = readings(tmp_path)
    (folder / missing).unlink()
    with pytest.raises(FileNotFoundError, match=missing.replace(".", r"\.")):
        audio.decode(folder)


def test_lines_reduce_to_top_voice_only_in_wordless_bars(tmp_path: Path) -> None:
    notes = [{"end": 2, "pitch": 72, "start": 0}]
    words = [{"end": 2, "line": 0, "lyric": "Sing", "start": 0}]
    folder = readings(tmp_path, (4, 4, 4), notes=notes, words=words)
    line = [{"end": start + 1, "pitch": pitch, "start": start} for start in (0, 4, 8) for pitch in (48, 60)]
    (folder / "lines-piano.json").write_text(json.dumps(line), encoding="utf-8")
    score = audio.decode(folder)
    assert score.others
    assert not score.bars[0].others[0].voices
    assert score.bars[1].clefs == [(2, Fraction(0), ("G", 2, 0))]
    assert not score.bars[2].clefs
    assert score.bars[1].others[0].texts[0].runs == [("Piano", False, False)]
    assert not score.bars[2].others[0].texts
    assert [
        (head.step, head.octave)
        for bar in score.bars
        for voice in bar.others[0].voices
        for event in voice
        for head in event.heads
    ] == [("C", 4), ("C", 4)]


def test_empty_melody_uses_named_line_without_vocal_shift(tmp_path: Path) -> None:
    folder = readings(tmp_path, notes=[])
    line = [{"end": 4, "pitch": 48, "start": 0}]
    (folder / "lines-piano.json").write_text(json.dumps(line), encoding="utf-8")
    score = audio.decode(folder)
    assert [(head.step, head.octave) for event in score.bars[0].voices[0] for head in event.heads] == [("C", 3)]
    assert score.bars[0].clefs == [(2, Fraction(0), ("F", 4, 0))]


def test_middle_c_voice_kept_at_pitch(tmp_path: Path) -> None:
    score = audio.decode(readings(tmp_path, notes=[{"end": 4, "pitch": 60, "start": 0}]))
    assert [(head.step, head.octave) for event in score.bars[0].voices[0] for head in event.heads] == [("C", 4)]


def phrase_notes(centres: tuple[int, ...]) -> list[audio.ReadingNote]:
    return [
        audio.ReadingNote(phrase * 5 + index, phrase * 5 + index + 1, centre + interval)
        for phrase, centre in enumerate(centres)
        for index, interval in enumerate((-2, 0, 0, 2))
    ]


def measured_pitches(notes: list[audio.ReadingNote]) -> list[int]:
    end = int(notes[-1].end)
    measured = audio.measure_melody(
        notes,
        [[float(beat) for beat in range(end + 1)]],
        [Fraction(0), Fraction(end)],
        [(0.0, float(end), "C:maj")],
        [0],
    )
    return [note.pitch for note in measured]


def test_measured_male_solo_raised_an_octave() -> None:
    notes = phrase_notes((55, 57, 59))
    assert measured_pitches(notes) == [note.pitch + 12 for note in notes]


def test_measured_female_solo_kept_at_pitch() -> None:
    notes = phrase_notes((58, 62, 64, 66, 68))
    assert measured_pitches(notes) == [note.pitch for note in notes]


@pytest.mark.parametrize("centres", [(49, 62, 52, 68), (64, 49, 68, 52)])
def test_measured_duet_raises_only_low_phrases(centres: tuple[int, ...]) -> None:
    notes = phrase_notes(centres)
    shifts = [12 if centre < 60 else 0 for centre in centres for _ in range(4)]
    assert measured_pitches(notes) == [note.pitch + shift for note, shift in zip(notes, shifts, strict=True)]


def test_low_female_phrase_stays_whole_at_pitch() -> None:
    notes = phrase_notes((64, 58, 68, 62, 66))
    pitches = measured_pitches(notes)
    assert pitches == [note.pitch for note in notes]
    assert pitches[4:8] == [56, 58, 58, 60]


def test_duet_groups_at_largest_phrase_median_gap() -> None:
    notes = phrase_notes((58, 68, 49))
    shifts = [12] * 4 + [0] * 4 + [12] * 4
    assert measured_pitches(notes) == [note.pitch + shift for note, shift in zip(notes, shifts, strict=True)]


@pytest.mark.parametrize(("high", "shift"), [(64, 0), (65, 12)])
def test_duet_requires_more_than_seven_semitones(high: int, shift: int) -> None:
    notes = phrase_notes((57, high))
    expected = [note.pitch + shift for note in notes[:4]] + [note.pitch for note in notes[4:]]
    assert measured_pitches(notes) == expected


@pytest.mark.parametrize(("start", "shift"), [(1.0, 0), (1.01, 12)])
def test_phrase_requires_gap_over_point_six_seconds(start: float, shift: int) -> None:
    notes = [audio.ReadingNote(index / 10, (index + 1) / 10, 56) for index in range(4)]
    notes.extend(audio.ReadingNote(start + index / 10, start + (index + 1) / 10, 64) for index in range(4))
    assert audio.voice_pitches(notes) == [56 + shift] * 4 + [64] * 4


def test_short_chromatic_pitch_corrected_but_held_pitch_kept(tmp_path: Path) -> None:
    notes = [{"end": 0.5, "pitch": 73, "start": 0}, {"end": 2, "pitch": 73, "start": 1}]
    score = audio.decode(readings(tmp_path, notes=notes))
    pitches = [(head.step, head.alter) for event in score.bars[0].voices[0] for head in event.heads]
    assert pitches == [("C", 0), ("C", 1)]


def test_unmapped_word_refused_instead_of_lost(tmp_path: Path) -> None:
    words = [{"end": 3, "line": 0, "lyric": "lost", "start": 2}]
    with pytest.raises(ValueError, match=r"words.json.*no melody note.*lost"):
        audio.decode(readings(tmp_path, words=words))
