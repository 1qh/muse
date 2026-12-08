"""Decode the ADR's measured audio readings into the shared score model."""

from __future__ import annotations

import itertools
import json
import math
import re
from bisect import bisect_right
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, field, replace
from fractions import Fraction
from pathlib import Path
from statistics import median
from typing import NotRequired, TypedDict, cast

from muse import scorefile
from muse.model import Bar, Chord, Event, Head, Lyric, Score, Staff, Text, all_voices, settle_staves

NATURALS = {"A": 9, "B": 11, "C": 0, "D": 2, "E": 4, "F": 5, "G": 7}
MAJOR_FIFTHS = (0, -5, 2, -3, 4, -1, 6, 1, -4, 3, -2, 5)
MINOR_FIFTHS = (-3, 4, -1, -6, 1, -4, 3, -2, 5, 0, -5, 2)
MAJOR_PROFILE = (6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88)
MINOR_PROFILE = (6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17)
QUALITIES = {
    "7": ("7", (0, 4, 7, 10)),
    "9": ("9", (0, 2, 4, 7, 10)),
    "aug": ("aug", (0, 4, 8)),
    "dim": ("dim", (0, 3, 6)),
    "dim7": ("dim7", (0, 3, 6, 9)),
    "hdim7": ("m7(b5)", (0, 3, 6, 10)),
    "maj": ("", (0, 4, 7)),
    "maj6": ("6", (0, 4, 7, 9)),
    "maj7": ("maj7", (0, 4, 7, 11)),
    "maj9": ("maj9", (0, 2, 4, 7, 11)),
    "min": ("m", (0, 3, 7)),
    "min6": ("m6", (0, 3, 7, 9)),
    "min7": ("m7", (0, 3, 7, 10)),
    "min9": ("m9", (0, 2, 3, 7, 10)),
    "sus2": ("sus2", (0, 2, 7)),
    "sus4": ("sus4", (0, 5, 7)),
    "sus4(b7)": ("7sus4", (0, 5, 7, 10)),
}
QUARTERS_PER_WHOLE = 4
NOTE_LENGTHS = tuple(
    sorted(
        {value * QUARTERS_PER_WHOLE for value in scorefile.DURATIONS.values() if Fraction(1, 32) <= value <= 1},
        reverse=True,
    ),
)
GRID_FIELDS = 2
LAB_FIELDS = 3
KEY_WINDOW_BARS = 8
KEY_CHANGE_BARS = 8
KEY_CHANGE_MARGIN = 0.1
REPEAT_PASSES = 2
MIN_COLLISION_SECONDS = 0.120
MIDDLE_C_MIDI = 60
VOICE_PHRASE_GAP_SECONDS = 0.6
VOICE_GROUP_GAP_SEMITONES = 7
VOICE_OCTAVE_SHIFT = 12
WORD_ONSET_SECONDS = 0.080
OCTAVE_NEIGHBOURS = 2
OCTAVE_OUTLIER_SEMITONES = 9
MAX_WORDS_PER_BAR = 32
LINE_TREBLE_MIN_MIDI = 55
MAX_MIDI_PITCH = 127
COLLISION_NOTES = 2
Rows = list[tuple[float, float, str]]
Key = tuple[int, bool, int, float]


class Word(TypedDict):
    start: float
    end: float
    lyric: str
    line: object
    syllabic: NotRequired[str]


@dataclass(frozen=True)
class MelodyContext:
    beats: list[list[float]]
    offsets: list[Fraction]
    rows: Rows
    keys: list[int]


class FoldBar(TypedDict):
    start: float
    end: float
    beats: list[float]


class Section(TypedDict):
    id: str
    written_bars: list[int]
    played_bars: list[list[int]]
    times_played: int


class Playback(TypedDict):
    section: str
    played_bars: list[int]


EndingRow = TypedDict("EndingRow", {"pass": int, "written_bars": list[int]})


class Repeat(TypedDict):
    id: str
    body: list[int]
    times_played: int
    endings: list[EndingRow]


JumpRow = TypedDict(
    "JumpRow",
    {
        "coda": str,
        "from": str,
        "id": str,
        "kind": str,
        "segno": str,
        "stop": str,
        "through": str,
    },
)


class FoldPlan(TypedDict):
    played_bar_count: int
    written_bar_count: int
    bars: list[FoldBar]
    playback_bar_map: list[int]
    sections: list[Section]
    playback: list[Playback]
    repeats: list[Repeat]
    jumps: list[JumpRow]


@dataclass
class TimedChord(Chord):
    onset: Fraction = Fraction(0)


@dataclass
class TimedText(Text):
    onset: Fraction = Fraction(0)


@dataclass
class ReadingNote:
    start: float
    end: float
    pitch: int


@dataclass
class MelodyNote:
    start: Fraction
    end: Fraction
    pitch: int
    seconds: float
    duration: Fraction
    source_onset: float
    sixteenth: bool = False
    thirty_second: bool = False
    lyrics: list[tuple[int, Lyric]] = field(default_factory=list)


def finite(value: object, context: str) -> float:
    if not isinstance(value, (str, int, float)):
        msg = f"{context}: expected finite nonnegative seconds"
        raise TypeError(msg)
    try:
        number = float(value)
    except (TypeError, ValueError) as error:
        msg = f"{context}: expected finite nonnegative seconds"
        raise ValueError(msg) from error
    if not math.isfinite(number) or number < 0:
        msg = f"{context}: expected finite nonnegative seconds"
        raise ValueError(msg)
    return number


def read_list(path: Path) -> list[dict[str, object]]:
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        msg = f"{path}: expected a list of objects"
        raise ValueError(msg)
    return cast("list[dict[str, object]]", rows)


def read_notes(path: Path) -> list[ReadingNote]:
    notes = []
    for row in read_list(path):
        if not {"start", "end", "pitch"} <= row.keys():
            msg = f"{path}: expected start, end and pitch"
            raise ValueError(msg)
        start, end = finite(row["start"], str(path)), finite(row["end"], str(path))
        pitch = row["pitch"]
        if end <= start or type(pitch) is not int or not 0 <= pitch <= MAX_MIDI_PITCH:
            msg = f"{path}: invalid note duration or MIDI pitch"
            raise ValueError(msg)
        notes.append(ReadingNote(start, end, pitch))
    return sorted(notes, key=lambda note: (note.start, note.end, note.pitch))


def root_pitch(name: str) -> tuple[str, int]:
    match = re.fullmatch(r"([A-G])([#b]*)", name)
    if match is None:
        msg = f"invalid chord pitch {name!r}"
        raise ValueError(msg)
    letter = str(match.group(1))
    accidentals = str(match.group(2))
    return letter, accidentals.count("#") - accidentals.count("b")


def bass_interval(bass: str) -> int:
    match = re.fullmatch(r"([#b]*)([1-9][0-9]*)", bass)
    if match is None:
        msg = f"invalid Harte bass {bass!r}"
        raise ValueError(msg)
    degree = int(str(match.group(2))) - 1
    accidentals = str(match.group(1))
    alteration = accidentals.count("#") - accidentals.count("b")
    return (0, 2, 4, 5, 7, 9, 11)[degree % 7] + 12 * (degree // 7) + alteration


def parse_chord(label: str) -> tuple[str, int, str, str, tuple[int, ...]] | None:
    if label == "N":
        return None
    body, slash, bass = label.partition("/")
    root, colon, quality = body.partition(":")
    if not colon:
        quality = "maj"
    if quality not in QUALITIES:
        msg = f"unknown Harte quality {quality!r} in {label!r}"
        raise ValueError(msg)
    letter, alter = root_pitch(root)
    if slash:
        bass_interval(bass)
    kind, tones = QUALITIES[quality]
    return letter, alter, kind, "" if bass == "1" else bass, tones


def read_chords(path: Path) -> Rows:
    rows: Rows = []
    for number, row in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        fields = row.split()
        if len(fields) != LAB_FIELDS:
            msg = f"{path}:{number}: expected start, end and chord"
            raise ValueError(msg)
        start, end = (finite(value, f"{path}:{number}") for value in fields[:2])
        if end <= start or (rows and start < rows[-1][1]):
            msg = f"{path}:{number}: invalid or overlapping chord interval"
            raise ValueError(msg)
        parse_chord(fields[2])
        rows.append((start, end, fields[2]))
    if not rows:
        msg = f"{path}: empty chord labels"
        raise ValueError(msg)
    return rows


def read_grid(path: Path, end: float) -> list[list[float]]:
    bars: list[list[float]] = []
    previous_time = None
    previous_beat = None
    for number, row in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        fields = row.split()
        if len(fields) != GRID_FIELDS:
            msg = f"{path}:{number}: expected seconds and beat"
            raise ValueError(msg)
        time = finite(fields[0], f"{path}:{number}")
        beat = int(fields[1])
        if beat < 1 or (previous_time is not None and time <= previous_time):
            msg = f"{path}:{number}: invalid or unordered beat"
            raise ValueError(msg)
        if previous_beat is not None and beat != 1 and beat != previous_beat + 1:
            msg = f"{path}:{number}: missing or out-of-order beat"
            raise ValueError(msg)
        if beat == 1:
            bars.append([])
        if bars:
            bars[-1].append(time)
        previous_time, previous_beat = time, beat
    if not bars or bars[-1][-1] >= end:
        msg = f"{path}: no bars or chords.lab ends before final grid beat"
        raise ValueError(msg)
    return [[*points, bars[index + 1][0] if index + 1 < len(bars) else end] for index, points in enumerate(bars)]


def position(
    time: float,
    beats: list[list[float]],
    starts: list[float],
    subdivisions: int | None = 2,
) -> tuple[int, Fraction]:
    index = bisect_right(starts, time) - 1
    if index < 0 or time > beats[-1][-1]:
        msg = f"{time}s is outside scored grid"
        raise ValueError(msg)
    points = beats[index]
    beat = min(bisect_right(points, time) - 1, len(points) - 2)
    fraction = (time - points[beat]) / (points[beat + 1] - points[beat])
    onset = Fraction(str(beat + fraction))
    return index, onset if subdivisions is None else snap(onset, subdivisions)


def snap(onset: Fraction, subdivisions: int) -> Fraction:
    return Fraction(round(onset * subdivisions), subdivisions)


def mark_position(time: float, beats: list[list[float]], subdivisions: int = 4) -> tuple[int, Fraction]:
    index, onset = position(time, beats, [points[0] for points in beats], subdivisions)
    if onset == len(beats[index]) - 1:
        if index + 1 == len(beats):
            msg = "mark rounds past final bar"
            raise ValueError(msg)
        return index + 1, Fraction(0)
    return index, onset


def prepare_chords(rows: Rows, beats: list[list[float]], path: Path) -> Rows:
    points = [time for bar in beats for time in bar[:-1]] + [beats[-1][-1]]

    def coordinate(time: float) -> Fraction:
        index = min(bisect_right(points, time) - 1, len(points) - 2)
        return Fraction(index) + Fraction(str((time - points[index]) / (points[index + 1] - points[index])))

    segments = [
        (coordinate(max(start, points[0])), coordinate(min(end, points[-1])), label)
        for start, end, label in rows
        if end > points[0] and start < points[-1]
    ]
    if not segments:
        msg = f"{path}: no chords within scored grid"
        raise ValueError(msg)
    while True:
        short = next((index for index, (start, end, _) in enumerate(segments) if end - start < 1), None)
        if short is None:
            break
        if len(segments) == 1:
            msg = f"{path}: sole chord is shorter than a beat"
            raise ValueError(msg)
        neighbours = [index for index in (short - 1, short + 1) if 0 <= index < len(segments)]
        target = max(neighbours, key=lambda index: segments[index][1] - segments[index][0])
        start, end, _ = segments[short]
        left, right, label = segments[target]
        segments[target] = min(start, left), max(end, right), label
        segments.pop(short)
    snapped: list[tuple[int, int, str]] = []
    for start, end, label in segments:
        left, right = math.floor(start + Fraction(1, 2)), math.floor(end + Fraction(1, 2))
        if snapped and snapped[-1][2] == label:
            snapped[-1] = snapped[-1][0], right, label
        else:
            snapped.append((left, right, label))
    return [(points[start], points[end], label) for start, end, label in snapped]


def correlation(values: list[float], profile: list[float]) -> float:
    left = [value - sum(values) / 12 for value in values]
    right = [value - sum(profile) / 12 for value in profile]
    denominator = math.sqrt(sum(value * value for value in left) * sum(value * value for value in right))
    if denominator == 0:
        msg = "key: chord-tone distribution has no variance"
        raise ValueError(msg)
    return sum(a * b for a, b in zip(left, right, strict=True)) / denominator


def key_candidates(rows: Rows) -> list[Key]:
    weights = [0.0] * 12
    for start, end, label in rows:
        chord = parse_chord(label)
        if chord is not None:
            root, alter, _, _, tones = chord
            for tone in tones:
                weights[(NATURALS[root] + alter + tone) % 12] += end - start
    candidates = []
    for minor, profile, fifths in (
        (False, MAJOR_PROFILE, MAJOR_FIFTHS),
        (True, MINOR_PROFILE, MINOR_FIFTHS),
    ):
        for tonic in range(12):
            rotated = [profile[(pitch - tonic) % 12] for pitch in range(12)]
            candidates.append((fifths[tonic], minor, tonic, correlation(weights, rotated)))
    return sorted(candidates, key=lambda candidate: -candidate[3])


def opening_mode(
    candidates: list[Key],
    rows: Rows,
    beats: list[list[float]],
    words: list[Word],
) -> tuple[Key, bool]:
    profile = candidates[0]
    labels = [label for _, _, label in rows if parse_chord(label) is not None]
    evidence = [labels[-1]]
    if words:
        index, _ = position(min(row["start"] for row in words), beats, [points[0] for points in beats], None)
        downbeat = beats[index][0]
        opening = [label for start, end, label in rows if start <= downbeat < end]
        if not opening:
            msg = "chords.lab: no chord at first lyric bar"
            raise ValueError(msg)
        evidence.extend(opening)
    for label in evidence:
        chord = parse_chord(label)
        if chord is None:
            continue
        for candidate in candidates:
            fifths, minor, tonic, _ = candidate
            kinds = ("m", "m7") if minor else ("", "7", "maj7")
            if fifths == profile[0] and (NATURALS[chord[0]] + chord[1]) % 12 == tonic and chord[2] in kinds:
                return candidate, True
    return profile, False


def key_track(rows: Rows, beats: list[list[float]], words: list[Word]) -> list[Key]:
    windows = []
    for index in range(len(beats)):
        first = min(index, max(0, len(beats) - KEY_WINDOW_BARS))
        last = min(first + KEY_WINDOW_BARS, len(beats)) - 1
        left, right = beats[first][0], beats[last][-1]
        clipped = [
            (max(start, left), min(end, right), label) for start, end, label in rows if start < right and end > left
        ]
        windows.append(key_candidates(clipped))
    current, matched = opening_mode(windows[0], rows, beats, words)
    if matched:
        for candidates in windows:
            if candidates[0][0] == current[0]:
                chosen = next(candidate for candidate in candidates if candidate[:2] == current[:2])
                candidates.remove(chosen)
                candidates.insert(0, chosen)
    track = [current] * len(beats)
    pending = None
    run = 0
    for index, candidates in enumerate(windows):
        best = candidates[0]
        prior = next(candidate for candidate in candidates if candidate[:2] == current[:2])
        if best[:2] == current[:2] or best[3] - prior[3] < KEY_CHANGE_MARGIN:
            pending, run = None, 0
        else:
            if pending != best[:2]:
                pending, run = best[:2], 0
            run += 1
            if run == KEY_CHANGE_BARS:
                first = index - KEY_CHANGE_BARS + 1
                current = windows[first][0]
                track[first : index + 1] = [current] * KEY_CHANGE_BARS
                pending, run = None, 0
        track[index] = current
    return track


def key_scale(fifths: int) -> set[int]:
    signature = dict.fromkeys(NATURALS, 0)
    for letter in "FCGDAEB"[:fifths] if fifths > 0 else "BEADGCF"[:-fifths]:
        signature[letter] = 1 if fifths > 0 else -1
    return {(natural + signature[letter]) % 12 for letter, natural in NATURALS.items()}


def spell(pitch: int, fifths: int) -> tuple[str, int, int]:
    signature = dict.fromkeys(NATURALS, 0)
    for letter in "FCGDAEB"[:fifths] if fifths > 0 else "BEADGCF"[:-fifths]:
        signature[letter] = 1 if fifths > 0 else -1
    candidates = []
    for letter, natural in NATURALS.items():
        for alter in range(-1, 2):
            if (natural + alter) % 12 == pitch % 12:
                rank = (abs(alter - signature[letter]), abs(alter), alter < 0 if fifths >= 0 else alter > 0)
                candidates.append((rank, letter, (pitch - natural - alter) // 12 - 1, alter))
    _, letter, octave, alter = min(candidates)
    return letter, octave, alter


def slash_pitch(bass: str, root: str, alter: int, fifths: int) -> tuple[str | None, int]:
    if not bass:
        return None, 0
    letter, _, bass_alter = spell(NATURALS[root] + alter + bass_interval(bass), fifths)
    return letter, bass_alter


def chord_pitches(label: str) -> set[int]:
    chord = parse_chord(label)
    if chord is None:
        return set()
    root, alter, _, bass, tones = chord
    pitches = {(NATURALS[root] + alter + tone) % 12 for tone in tones}
    if bass:
        pitches.add((NATURALS[root] + alter + bass_interval(bass)) % 12)
    return pitches


def correct_octaves(notes: list[ReadingNote]) -> list[int]:
    pitches = [note.pitch for note in notes]
    corrected = []
    for index, source_pitch in enumerate(pitches):
        pitch = source_pitch
        neighbours = (
            pitches[max(0, index - OCTAVE_NEIGHBOURS) : index] + pitches[index + 1 : index + OCTAVE_NEIGHBOURS + 1]
        )
        if neighbours:
            centre = median(neighbours)
            while abs(pitch - centre) > OCTAVE_OUTLIER_SEMITONES:
                pitch += 12 if pitch < centre else -12
        corrected.append(pitch)
    return corrected


def read_words(path: Path) -> list[Word]:
    rows = read_list(path)
    for number, row in enumerate(rows, 1):
        if not {"start", "end", "lyric", "line"} <= row.keys():
            msg = f"{path}: word {number}: expected start, end, lyric and line"
            raise ValueError(msg)
        start = finite(row["start"], str(path))
        end = finite(row["end"], str(path))
        lyric = row["lyric"]
        if end <= start or not isinstance(lyric, str) or not lyric.strip():
            msg = f"{path}: word {number}: invalid duration or lyric"
            raise ValueError(msg)
        Lyric(lyric, cast("str", row.get("syllabic", "single")))
        row["start"], row["end"] = start, end
    return [cast("Word", row) for row in rows]


def map_words(words: list[Word], notes: list[MelodyNote], beats: list[list[float]]) -> None:
    starts = [points[0] for points in beats]
    for number, word in enumerate(words):
        start = word["start"]
        candidates = [note for note in notes if abs(note.source_onset - start) <= WORD_ONSET_SECONDS]
        if candidates:
            target = min(candidates, key=lambda note: (abs(note.source_onset - start), note.source_onset))
        else:
            bar = bisect_right(starts, start) - 1
            later = [note for note in notes if bar >= 0 and start < note.source_onset < beats[bar][-1]]
            if not later:
                msg = f"words.json: word {number + 1}: no melody note for {word['lyric']!r}"
                raise ValueError(msg)
            target = min(later, key=lambda note: note.source_onset)
        target.lyrics.append((number, Lyric(word["lyric"], word.get("syllabic", "single"))))


def place_word_notes(measured: list[MelodyNote], quantized: list[MelodyNote], offsets: list[Fraction]) -> None:
    counts: dict[tuple[int, Fraction], int] = {}
    by_bar: dict[int, list[tuple[MelodyNote, MelodyNote]]] = {}
    for source, note in zip(measured, quantized, strict=True):
        if not note.lyrics:
            continue
        bar = bisect_right(offsets, source.start) - 1
        by_bar.setdefault(bar, []).append((source, note))
        key = bar, snap(source.start, 2)
        counts[key] = counts.get(key, 0) + 1
    for bar, words in by_bar.items():
        start, end = offsets[bar : bar + 2]
        if len(words) > MAX_WORDS_PER_BAR:
            msg = f"melody.json: bar {bar + 1}: more than 32 words"
            raise ValueError(msg)
        dense = len(words) > (end - start) * 4
        subdivisions = 8 if dense else 4
        step = Fraction(1, subdivisions)
        if len(words) > (end - start) * subdivisions:
            msg = f"melody.json: bar {bar + 1}: too many words for rhythmic grid"
            raise ValueError(msg)
        placed: list[Fraction] = []
        for source, _ in words:
            snapping = subdivisions if dense or counts[bar, snap(source.start, 2)] > 1 else 2
            desired = max(start, min(snap(source.start, snapping), end - step))
            onset = max(desired, placed[-1] + step) if placed else desired
            if onset >= end:
                free = min(
                    (
                        start + slot * step
                        for slot in range(int((end - start) * subdivisions))
                        if start + slot * step not in placed
                    ),
                    key=lambda candidate: (abs(candidate - desired), -candidate),
                )
                onset = placed[-1]
                placed = [at - step if at > free else at for at in placed]
            placed.append(onset)
        for (_, note), onset in zip(words, placed, strict=True):
            note.start = onset
            note.end = onset + step if dense else max(note.end, onset + step)
            note.sixteenth = True
            note.thirty_second = dense


def measured_span(note: ReadingNote, beats: list[list[float]], offsets: list[Fraction]) -> tuple[int, Fraction, Fraction]:
    starts = [points[0] for points in beats]
    start_bar, start_at = position(note.start, beats, starts, None)
    end_bar, end_at = position(note.end, beats, starts, None)
    return start_bar, offsets[start_bar] + start_at, offsets[end_bar] + end_at


def melody_pitch(pitch: int, fifths: int, rows: Rows, onset: float, duration: Fraction) -> int:
    scale = key_scale(fifths)
    tones = set().union(*(chord_pitches(label) for left, right, label in rows if left <= onset < right))
    if pitch % 12 not in scale | tones and duration < 1:
        return min(
            (candidate for candidate in range(pitch - 12, pitch + 13) if candidate % 12 in scale),
            key=lambda candidate: (abs(candidate - pitch), candidate),
        )
    return pitch


def voice_pitches(notes: list[ReadingNote]) -> list[int]:
    phrases: list[list[ReadingNote]] = []
    for note in notes:
        if not phrases or note.start - phrases[-1][-1].end > VOICE_PHRASE_GAP_SECONDS:
            phrases.append([])
        phrases[-1].append(note)
    centres = [median(note.pitch for note in phrase) for phrase in phrases]
    ordered = sorted(centres)
    gap, boundary = max(((right - left, left) for left, right in itertools.pairwise(ordered)), default=(0, 0))
    duet = gap > VOICE_GROUP_GAP_SEMITONES
    low_solo = bool(notes) and median(note.pitch for note in notes) < MIDDLE_C_MIDI
    pitches = []
    for phrase, centre in zip(phrases, centres, strict=True):
        raise_phrase = centre <= boundary if duet else low_solo
        shift = VOICE_OCTAVE_SHIFT if raise_phrase else 0
        pitches.extend(pitch + shift for pitch in correct_octaves(phrase))
    return pitches


def measure_melody(
    notes: list[ReadingNote],
    beats: list[list[float]],
    offsets: list[Fraction],
    rows: Rows,
    keys: list[int],
) -> list[MelodyNote]:
    measured = []
    for note, source_pitch in zip(notes, voice_pitches(notes), strict=True):
        start_bar, start, end = measured_span(note, beats, offsets)
        pitch = melody_pitch(source_pitch, keys[start_bar], rows, note.start, end - start)
        measured.append(MelodyNote(start, end, pitch, note.end - note.start, end - start, note.start))
    return measured


def preserve_collisions(measured: list[MelodyNote], quantized: list[MelodyNote], end: Fraction) -> None:
    onset_counts: dict[Fraction, int] = {}
    for note in quantized:
        onset_counts[note.start] = onset_counts.get(note.start, 0) + 1
    for index in range(len(measured) - 1):
        left, right = measured[index : index + 2]
        if left.lyrics or right.lyrics or snap(left.start, 2) != snap(right.start, 2):
            continue
        if (
            onset_counts[snap(left.start, 2)] != COLLISION_NOTES
            or min(left.seconds, right.seconds) < MIN_COLLISION_SECONDS
        ):
            continue
        if snap(left.start, 4) >= snap(right.start, 4) or snap(right.start, 4) >= end:
            continue
        for at in (index, index + 1):
            quantized[at].start = snap(measured[at].start, 4)
            quantized[at].sixteenth = True
        quantized[index].end = quantized[index + 1].start
        following = quantized[index + 1]
        following.end = max(following.end, following.start + Fraction(1, 4))


def merge_short_notes(quantized: list[MelodyNote]) -> None:
    while True:
        short = next(
            (
                index
                for index, note in enumerate(quantized)
                if not note.lyrics
                and min(note.duration, note.end - note.start) < Fraction(1, 2)
                and not (note.sixteenth and note.end - note.start >= Fraction(1, 4))
            ),
            None,
        )
        if short is None:
            break
        if len(quantized) == 1:
            msg = "melody.json: short note has no neighbour to merge into"
            raise ValueError(msg)
        note = quantized[short]
        neighbours = [index for index in (short - 1, short + 1) if 0 <= index < len(quantized)]
        neighbour = quantized[min(neighbours, key=lambda index: (abs(quantized[index].pitch - note.pitch), index))]
        if not neighbour.lyrics:
            neighbour.start = min(neighbour.start, note.start)
        if not neighbour.thirty_second:
            neighbour.end = max(neighbour.end, note.end)
        neighbour.duration += note.duration
        quantized.pop(short)


def prepare_melody(
    notes: list[ReadingNote],
    context: MelodyContext,
    *,
    words: list[Word],
) -> list[MelodyNote]:
    beats, offsets = context.beats, context.offsets
    measured = measure_melody(notes, beats, offsets, context.rows, context.keys)
    map_words(words, measured, beats)
    measured = [
        replace(note, lyrics=[lyric] if lyric is not None else [])
        for note in measured
        for lyric in (note.lyrics or [None])
    ]
    quantized = [
        replace(note, start=snap(note.start, 2), end=snap(note.end, 2), lyrics=list(note.lyrics)) for note in measured
    ]
    preserve_collisions(measured, quantized, offsets[-1])
    place_word_notes(measured, quantized, offsets)
    quantized.sort(key=lambda note: (note.start, bool(note.lyrics), note.source_onset))
    for left, right in itertools.pairwise(quantized):
        if left.lyrics or right.lyrics or left.sixteenth or right.sixteenth or left.start == right.start:
            left.end = min(left.end, right.start)
    merge_short_notes(quantized)
    for left, right in itertools.pairwise(quantized):
        if left.lyrics or right.lyrics:
            left.end = min(left.end, right.start)
    if any(note.end <= note.start for note in quantized if note.lyrics):
        msg = "melody.json: collapsed syllable note"
        raise ValueError(msg)
    if sum(len(note.lyrics) for note in quantized) != len(words):
        msg = "melody.json: lost syllable"
        raise ValueError(msg)
    return quantized


def append_span(
    voice: list[Event],
    start: Fraction,
    end: Fraction,
    pitch: int | None,
    fifths: int,
) -> list[Head]:
    heads = []
    while start < end:
        length = next((value for value in NOTE_LENGTHS if value <= end - start), None)
        if length is None:
            msg = f"unwritable duration {end - start}"
            raise ValueError(msg)
        x = float(start) * 100
        event_heads = []
        if pitch is not None:
            letter, octave, alter = spell(pitch, fifths)
            head = Head(x, 0.0, letter, octave, alter=alter)
            event_heads.append(head)
            heads.append(head)
        voice.append(Event(x, event_heads, length, onset=start))
        start += length
    return heads


def write_melody(bars: list[Bar], prepared: list[MelodyNote], offsets: list[Fraction], keys: list[int]) -> None:
    cursors = [Fraction(0) for _ in bars]
    for note in prepared:
        first = bisect_right(offsets, note.start) - 1
        last = min(bisect_right(offsets, note.end) - 1, len(bars) - 1)
        tied: list[Head] = []
        for index in range(first, last + 1):
            left = max(note.start, offsets[index]) - offsets[index]
            right = min(note.end, offsets[index + 1]) - offsets[index]
            if right <= left:
                continue
            if left < cursors[index]:
                msg = f"melody.json: bar {index + 1}: overlapping quantized melody"
                raise ValueError(msg)
            voice = bars[index].voices[0]
            append_span(voice, cursors[index], left, None, keys[index])
            event_index = len(voice)
            heads = append_span(voice, left, right, note.pitch, keys[index])
            if not tied and note.lyrics:
                voice[event_index].lyric = note.lyrics[0][1]
            tied.extend(heads)
            cursors[index] = right
        for previous, following in itertools.pairwise(tied):
            previous.tie_start = following.tie_stop = True
    for bar, cursor, key in zip(bars, cursors, keys, strict=True):
        append_span(bar.voices[0], cursor, bar.length, None, key)


def make_chord(label: str, onset: Fraction, fifths: int) -> TimedChord | None:
    parsed = parse_chord(label)
    if parsed is None:
        return None
    root, alter, kind, bass, _ = parsed
    bass_letter, bass_alter = slash_pitch(bass, root, alter, fifths)
    root, _, alter = spell(NATURALS[root] + alter, fifths)
    return TimedChord(float(onset) * 100, root, alter, kind, bass_letter, bass_alter, onset)


def select_line(notes: list[ReadingNote], beats: list[list[float]], offsets: list[Fraction]) -> list[MelodyNote]:
    starts = [points[0] for points in beats]
    selected: list[MelodyNote] = []
    active: list[ReadingNote] = []
    for note in sorted(notes, key=lambda note: (note.start, -note.pitch, -note.end)):
        active = [other for other in active if other.end > note.start]
        covered = any(other.pitch > note.pitch for other in active)
        simultaneous = bool(selected and selected[-1].source_onset == note.start)
        active.append(note)
        if covered or simultaneous or note.end <= starts[0] or note.start >= beats[-1][-1]:
            continue
        left, right = max(note.start, starts[0]), min(note.end, beats[-1][-1])
        _, start, end = measured_span(ReadingNote(left, right, note.pitch), beats, offsets)
        selected.append(MelodyNote(start, end, note.pitch, right - left, end - start, left))
    return selected


def join_line(selected: list[MelodyNote], first: float) -> list[MelodyNote]:
    joined: list[MelodyNote] = []
    for note in selected:
        if joined and joined[-1].pitch == note.pitch and note.start - joined[-1].end <= Fraction(1, 2):
            previous = joined[-1]
            if note.end > previous.end:
                previous.seconds = note.source_onset + note.seconds - max(previous.source_onset, first)
                previous.end = note.end
                previous.duration = previous.end - previous.start
        else:
            joined.append(note)
    for left, right in itertools.pairwise(joined):
        if left.end > right.start:
            left.end = right.start
            left.duration = left.end - left.start
            left.seconds = right.source_onset - max(left.source_onset, first)
    return joined


def reduce_line(notes: list[ReadingNote], beats: list[list[float]], offsets: list[Fraction]) -> list[MelodyNote]:
    joined = join_line(select_line(notes, beats, offsets), beats[0][0])
    groups: dict[Fraction, list[MelodyNote]] = {}
    for note in joined:
        if note.duration >= Fraction(1, 4):
            groups.setdefault(snap(note.start, 2), []).append(note)
    quantized = []
    for onset, group in sorted(groups.items()):
        collision = len(group) == COLLISION_NOTES and min(note.seconds for note in group) >= MIN_COLLISION_SECONDS
        collision = collision and snap(group[0].start, 4) < snap(group[-1].start, 4)
        retained = group if collision else [max(group, key=lambda note: (note.pitch, note.duration))]
        for note in retained:
            start = snap(note.start, 4) if collision else onset
            end = snap(note.end, 2)
            if collision:
                end = max(end, start + Fraction(1, 4))
            quantized.append(replace(note, start=start, end=min(end, offsets[-1]), sixteenth=collision))
    for left, right in itertools.pairwise(quantized):
        left.end = min(left.end, right.start)
    return [note for note in quantized if note.end - note.start >= Fraction(1, 4)]


def instrumental_lead(
    lines: dict[str, list[ReadingNote]],
    reduced: dict[str, list[MelodyNote]],
    beats: list[list[float]],
    offsets: list[Fraction],
) -> list[MelodyNote]:
    leaders = []
    for points in beats:
        left, right = points[0], points[-1]
        energies = {
            name: sum(
                min(note.end, right) - max(note.start, left) for note in notes if note.start < right and note.end > left
            )
            for name, notes in lines.items()
        }
        leader = max(energies, key=lambda name: energies[name])
        leaders.append(leader if energies[leader] > 0 else None)
    prepared = []
    first = 0
    while first < len(leaders):
        name = leaders[first]
        last = first + 1
        while last < len(leaders) and leaders[last] == name:
            last += 1
        if name is not None:
            left, right = offsets[first], offsets[last]
            prepared.extend(
                replace(note, start=max(left, note.start), end=min(right, note.end))
                for note in reduced[name]
                if note.start < right and note.end > left
            )
        first = last
    return prepared


def line_voice(
    spans: list[tuple[Fraction, Fraction, int, int]],
    fifths: int,
    length: Fraction,
    previous: dict[int, Head],
) -> tuple[list[Event], dict[int, Head]]:
    boundaries = sorted({Fraction(0), length, *(at for start, end, _, _ in spans for at in (start, end))})
    voice: list[Event] = []
    for boundary, end in itertools.pairwise(boundaries):
        start = boundary
        active = {pitch: identity for left, right, pitch, identity in spans if left <= start < right}
        pitches = sorted(active, reverse=True)[:1]
        while start < end:
            duration = next(value for value in NOTE_LENGTHS if value <= end - start)
            heads = []
            following = {}
            for pitch in pitches:
                letter, octave, alter = spell(pitch, fifths)
                head = Head(float(start) * 100, 0.0, letter, octave, alter=alter)
                identity = active[pitch]
                if identity in previous:
                    previous[identity].tie_start = head.tie_stop = True
                heads.append(head)
                following[identity] = head
            voice.append(Event(float(start) * 100, heads, duration, onset=start))
            previous = following
            start += duration
    return voice, previous


def line_staff(bar: Bar) -> Staff:
    """Give the staff an instrument line is written on, the bar's 1st other staff, adding it when the bar has none.

    Returns:
        The staff below the lead staff.

    """
    if not bar.others:
        bar.others.append(Staff())
    return bar.others[0]


def add_lines(
    score: Score,
    reduced: dict[str, list[MelodyNote]],
    sources: list[int],
    offsets: list[Fraction],
    keys: list[int],
) -> None:
    clef_pitches: dict[int, list[float]] = {}
    for name, notes in reduced.items():
        if not notes:
            continue
        centre = median(note.pitch for note in notes)
        previous: dict[int, Head] = {}
        last_written = last_source = -2
        for index, (bar, source) in enumerate(zip(score.bars, sources, strict=True)):
            spans = []
            if not any(event.lyric is not None for event in bar.voices[0]):
                left, right = offsets[source : source + 2]
                spans = [
                    (max(left, note.start) - left, min(right, note.end) - left, note.pitch, identity)
                    for identity, note in enumerate(notes)
                    if note.start < right and note.end > left
                ]
            if not spans:
                previous = {}
                continue
            staff = line_staff(bar)
            if last_written + 1 != index or last_source + 1 != source:
                previous = {}
                staff.texts.append(TimedText(0.0, 0.0, [(name[:1].upper() + name[1:], False, False)], above=True))
            voice, previous = line_voice(spans, keys[source], bar.length, previous)
            staff.voices.append(voice)
            clef_pitches.setdefault(bar.number, []).append(centre)
            last_written, last_source = index, source
    active_clef = None
    for bar in score.bars:
        if bar.number in clef_pitches:
            clef = ("F", 4, 0) if median(clef_pitches[bar.number]) < LINE_TREBLE_MIN_MIDI else ("G", 2, 0)
            if clef != active_clef:
                bar.clefs.append((2, Fraction(0), clef))
                active_clef = clef
    settle_staves(score)


def read_fold(path: Path, beats: list[list[float]]) -> FoldPlan:
    plan = cast("FoldPlan", json.loads(path.read_text(encoding="utf-8")))
    if plan["played_bar_count"] != len(beats) or len(plan["bars"]) != len(beats):
        msg = f"{path}: fold plan bar count differs from grid"
        raise ValueError(msg)
    for number, (row, points) in enumerate(zip(plan["bars"], beats, strict=True), 1):
        if row["start"] != points[0] or row["end"] != points[-1] or row["beats"] != points[:-1]:
            msg = f"{path}: bar {number} fold timing differs from grid"
            raise ValueError(msg)
    count = plan["written_bar_count"]
    if type(count) is not int or not 1 <= count <= len(beats):
        msg = f"{path}: invalid written bar count"
        raise ValueError(msg)
    mapping = plan["playback_bar_map"]
    if len(mapping) != len(beats) or any(type(bar) is not int or not 1 <= bar <= count for bar in mapping):
        msg = f"{path}: playback map does not cover every played bar"
        raise ValueError(msg)
    if set(mapping) != set(range(1, count + 1)):
        msg = f"{path}: written bars lack played occurrences"
        raise ValueError(msg)
    return plan


def cover_section(section: Section, mapping: list[int], covered: dict[int, int], path: Path) -> None:
    first, last = section["written_bars"]
    name = section["id"]
    ranges = section["played_bars"]
    if not ranges or section["times_played"] != len(ranges):
        msg = f"{path}: section {name} occurrence count differs"
        raise ValueError(msg)
    for start, end in ranges:
        if not 1 <= start <= end <= len(mapping) or end - start != last - first:
            msg = f"{path}: section {name} has invalid played bars"
            raise ValueError(msg)
        for played, written in zip(range(start, end + 1), range(first, last + 1), strict=True):
            if played in covered or mapping[played - 1] != written:
                msg = f"{path}: section coverage differs at played bar {played}"
                raise ValueError(msg)
            covered[played] = written


def fold_sections(plan: FoldPlan, path: Path) -> dict[str, Section]:
    count = plan["written_bar_count"]
    mapping = plan["playback_bar_map"]
    sections: dict[str, Section] = {}
    owners: dict[int, str] = {}
    covered: dict[int, int] = {}
    for section in sorted(plan["sections"], key=lambda row: row["written_bars"][0]):
        first, last = section["written_bars"]
        name = section["id"]
        if name in sections or not 1 <= first <= last <= count:
            msg = f"{path}: invalid or duplicate section {name}"
            raise ValueError(msg)
        sections[name] = section
        for written in range(first, last + 1):
            if written in owners:
                msg = f"{path}: overlapping written bar {written}"
                raise ValueError(msg)
            owners[written] = name
        cover_section(section, mapping, covered, path)
    if set(owners) != set(range(1, count + 1)) or len(covered) != len(mapping):
        msg = f"{path}: sections do not cover every played bar"
        raise ValueError(msg)
    return sections


def validate_traversal(plan: FoldPlan, sections: dict[str, Section], path: Path) -> None:
    traversed = []
    for step in plan["playback"]:
        section = sections[step["section"]]
        first, last = section["written_bars"]
        start, end = step["played_bars"]
        if [start, end] not in section["played_bars"] or start != len(traversed) + 1:
            msg = f"{path}: playback traversal is incomplete or unordered"
            raise ValueError(msg)
        traversed.extend(range(first, last + 1))
    if traversed != plan["playback_bar_map"]:
        msg = f"{path}: playback traversal differs from bar map"
        raise ValueError(msg)


def validate_chord_coverage(rows: Rows, beats: list[list[float]], path: Path) -> None:
    for played, points in enumerate(beats, 1):
        cursor = points[0]
        for start, end, _ in rows:
            if start >= points[-1] or end <= cursor:
                continue
            if start > cursor:
                msg = f"{path}: chords.lab: uncovered interval in played bar {played}"
                raise ValueError(msg)
            cursor = min(end, points[-1])
        if cursor != points[-1]:
            msg = f"{path}: chords.lab: missing chords in played bar {played}"
            raise ValueError(msg)


def fold_sources(plan: FoldPlan, beats: list[list[float]], path: Path) -> list[int]:
    mapping = plan["playback_bar_map"]
    sources = [mapping.index(written) for written in range(1, plan["written_bar_count"] + 1)]
    for played, written in enumerate(mapping):
        if len(beats[played]) != len(beats[sources[written - 1]]):
            msg = f"{path}: played bar {played + 1} differs from written bar length"
            raise ValueError(msg)
    return sources


def cut_fold_ties(bar: Bar, index: int, sources: list[int]) -> None:
    source = sources[index]
    for event in bar.voices[0]:
        for head in event.heads:
            if event.onset == 0 and (index == 0 or sources[index - 1] + 1 != source):
                head.tie_stop = False
            if event.onset + event.length == bar.length and (
                index == len(sources) - 1 or sources[index + 1] != source + 1
            ):
                head.tie_start = False


def divergent_tie_boundary(left: Bar, right: Bar) -> bool:
    return any((left.to_coda, left.dal_segno, left.repeat_end, right.segno, right.coda, right.repeat_start))


def cut_outgoing_ties(bar: Bar) -> None:
    for voice in all_voices(bar):
        for event in voice:
            if event.onset + event.length == bar.length:
                for head in event.heads:
                    head.tie_start = False


def cut_incoming_ties(bar: Bar) -> None:
    for voice in all_voices(bar):
        for event in voice:
            if event.onset == 0:
                for head in event.heads:
                    head.tie_stop = False


def cut_divergent_ties(bars: list[Bar]) -> None:
    for left, right in itertools.pairwise(bars):
        if divergent_tie_boundary(left, right):
            cut_outgoing_ties(left)
            cut_incoming_ties(right)


def folded_bars(
    score: Score,
    sources: list[int],
    beats: list[list[float]],
    chord_rows: Rows,
    track: list[Key],
) -> list[Bar]:
    written_bars = []
    for index, source in enumerate(sources):
        bar = deepcopy(score.bars[source])
        bar.number = index + 1
        bar.final = index == len(sources) - 1
        bar.key = track[source][0] if index == 0 or track[source][0] != track[sources[index - 1]][0] else None
        bar.time = (int(bar.length), 4) if index == 0 or bar.length != written_bars[-1].length else None
        cut_fold_ties(bar, index, sources)
        if not bar.chords or bar.chords[0].x > 0:
            time = beats[source][0]
            label = next(label for start, end, label in chord_rows if start <= time < end)
            chord = make_chord(label, Fraction(0), track[source][0])
            if chord is not None:
                bar.chords.insert(0, chord)
        written_bars.append(bar)
    return written_bars


Sign = Callable[[int, str, str], None]


def repeat_endings(repeat: Repeat, sign: Sign, count: int, path: Path) -> None:
    passes = repeat["times_played"]
    endings = repeat["endings"]
    if [ending["pass"] for ending in endings] != list(range(1, passes + 1)):
        msg = f"{path}: repeat has incomplete volta passes"
        raise ValueError(msg)
    previous = repeat["body"][-1]
    for ending in endings:
        start, end = ending["written_bars"]
        if start != previous + 1 or not start <= end <= count:
            msg = f"{path}: repeat has invalid ending bars"
            raise ValueError(msg)
        label = str(ending["pass"])
        sign(start, "volta", label)
        sign(end, "volta_stop", label)
        if ending["pass"] < passes:
            sign(end, "repeat_end", "")
        previous = end


def fold_repeats(plan: FoldPlan, sign: Sign, path: Path) -> None:
    count = plan["written_bar_count"]
    for repeat in plan["repeats"]:
        first, last = repeat["body"]
        passes = repeat["times_played"]
        if not 1 <= first <= last <= count or type(passes) is not int or passes < REPEAT_PASSES:
            msg = f"{path}: invalid repeat {repeat['id']}"
            raise ValueError(msg)
        sign(first, "repeat_start", "")
        endings = repeat["endings"]
        if endings:
            repeat_endings(repeat, sign, count, path)
        else:
            if passes != REPEAT_PASSES:
                msg = f"{path}: model cannot represent repeat count {passes} without endings"
                raise ValueError(msg)
            sign(last, "repeat_end", "")


def fold_jumps(plan: FoldPlan, sections: dict[str, Section], sign: Sign, path: Path) -> None:
    if len(plan["jumps"]) > 1:
        msg = f"{path}: model supports only one segno/coda route"
        raise ValueError(msg)
    for jump in plan["jumps"]:
        if jump["kind"] != "segno_coda" or jump["stop"] not in {"coda", "fine"}:
            msg = f"{path}: unsupported jump {jump['id']}"
            raise ValueError(msg)
        sign(sections[jump["segno"]]["written_bars"][0], "segno", "")
        sign(sections[jump["from"]]["written_bars"][-1], "dal_segno", "")
        through = sections[jump["through"]]["written_bars"][-1]
        if jump["stop"] == "coda":
            sign(through, "to_coda", "")
            sign(sections[jump["coda"]]["written_bars"][0], "coda", "")
        else:
            sign(through, "fine", "")


def fold_score(
    score: Score,
    path: Path,
    beats: list[list[float]],
    rows: Rows,
    track: list[Key],
) -> tuple[list[int], list[int]]:
    plan = read_fold(path, beats)
    sections = fold_sections(plan, path)
    validate_traversal(plan, sections, path)
    validate_chord_coverage(rows, beats, path)
    sources = fold_sources(plan, beats, path)
    written_bars = folded_bars(score, sources, beats, prepare_chords(rows, beats, path), track)

    def sign(number: int, name: str, value: str) -> None:
        if type(number) is not int or not 1 <= number <= len(written_bars):
            msg = f"{path}: {name} has invalid written bar {number}"
            raise ValueError(msg)
        setattr(written_bars[number - 1], name, value or True)

    fold_repeats(plan, sign, path)
    fold_jumps(plan, sections, sign, path)
    cut_divergent_ties(written_bars)
    score.bars = written_bars
    score.minor = track[sources[0]][1]
    return sources, plan["playback_bar_map"]


Cue = tuple[int, Fraction, str, str, str]


def read_cue(row: dict[str, object], context: str, beats: list[list[float]], mapping: list[int]) -> tuple[int, Cue]:
    if not {"bar", "beat", "text", "stem", "kind"} <= row.keys():
        msg = f"{context}: expected bar, beat, text, stem and kind"
        raise ValueError(msg)
    played = row["bar"]
    if type(played) is not int or not 1 <= played <= len(beats):
        msg = f"{context}: invalid played bar"
        raise ValueError(msg)
    onset = Fraction(str(finite(row["beat"], context))) - 1
    if not 0 <= onset < len(beats[played - 1]) - 1:
        msg = f"{context}: beat outside bar"
        raise ValueError(msg)
    text, stem, kind = row["text"], row["stem"], row["kind"]
    if not isinstance(text, str) or not text.strip():
        msg = f"{context}: expected nonempty cue text"
        raise ValueError(msg)
    if not isinstance(stem, str) or not stem.strip():
        msg = f"{context}: expected nonempty stem"
        raise ValueError(msg)
    if kind not in {"entry", "exit", "fill", "solo"}:
        msg = f"{context}: unsupported cue kind"
        raise ValueError(msg)
    return played, (mapping[played - 1], onset, text.strip(), stem, cast("str", kind))


def add_cues(score: Score, path: Path, beats: list[list[float]], mapping: list[int]) -> None:
    first = {written: mapping.index(written) + 1 for written in mapping}
    baseline = set()
    validated = []
    for number, row in enumerate(read_list(path), 1):
        played, signature = read_cue(row, f"{path}: cue {number}", beats, mapping)
        validated.append((played, signature))
        if played == first[signature[0]]:
            baseline.add(signature)
    groups: dict[tuple[int, Fraction], list[tuple[str, bool, bool]]] = {}
    for played, signature in validated:
        written, onset, text, _, kind = signature
        if played != first[written]:
            if signature in baseline:
                continue
            text = f"{text} ({played})"
        groups.setdefault((written, onset), []).append((text, False, kind in {"fill", "solo"}))
    for (written, onset), runs in sorted(groups.items()):
        joined = []
        for run in runs:
            if joined:
                joined.append((", ", False, False))
            joined.append(run)
        score.bars[written - 1].texts.append(TimedText(float(onset) * 100, 0.0, joined, above=True, onset=onset))


def validate(score: Score) -> None:
    for bar in score.bars:
        for voice in all_voices(bar):
            at = Fraction(0)
            for event in voice:
                if event.onset != at or event.length <= 0:
                    msg = f"bar {bar.number}: noncontiguous or nonpositive event"
                    raise ValueError(msg)
                if event.lyric is not None and not event.heads:
                    msg = f"bar {bar.number}: lyric on a rest"
                    raise ValueError(msg)
                at += event.length
            if at != bar.length:
                msg = f"bar {bar.number}: durations sum to {at}, expected {bar.length}"
                raise ValueError(msg)
        for chord in bar.chords:
            if not 0 <= chord.x < bar.right:
                msg = f"bar {bar.number}: chord outside bar"
                raise ValueError(msg)


def measured_bars(beats: list[list[float]], keys: list[int]) -> tuple[list[Bar], list[Fraction]]:
    bars = []
    offsets: list[Fraction] = [Fraction(0)]
    for index, points in enumerate(beats):
        length = Fraction(len(points) - 1)
        bar = Bar(index + 1, 0, 0.0, float(length) * 100, length, voices=[[]])
        if index == 0 or length != bars[-1].length:
            bar.time = (int(length), 4)
        if index == 0 or keys[index] != keys[index - 1]:
            bar.key = keys[index]
        bars.append(bar)
        offsets.append(offsets[-1] + length)
    bars[0].tempo = ("", round(60 / median(b - a for a, b in zip(beats[0], beats[0][1:], strict=False))))
    bars[-1].final = True
    return bars, offsets


def read_lines(folder: Path) -> dict[str, list[ReadingNote]]:
    lines = {path.stem.removeprefix("lines-"): read_notes(path) for path in sorted(folder.glob("lines-*.json"))}
    if any(not name or not notes for name, notes in lines.items()):
        msg = "lines-<name>.json: expected a named, nonempty pitched line"
        raise ValueError(msg)
    return lines


def prepare_lead(
    folder: Path,
    context: MelodyContext,
    *,
    words: list[Word],
) -> tuple[list[MelodyNote], dict[str, list[MelodyNote]]]:
    beats, offsets = context.beats, context.offsets
    lines = read_lines(folder)
    reduced = {name: reduce_line(notes, beats, offsets) for name, notes in lines.items()}
    notes = read_notes(folder / "melody.json")
    if notes:
        return prepare_melody(notes, context, words=words), reduced
    if lines and not words:
        return instrumental_lead(lines, reduced, beats, offsets), reduced
    msg = "melody.json: empty melody requires named lines and no sung words"
    raise ValueError(msg)


def add_chords(bars: list[Bar], rows: Rows, beats: list[list[float]], keys: list[int], path: Path) -> None:
    for start, _, label in prepare_chords(rows, beats, path):
        index, onset = mark_position(start, beats, 1)
        chord = make_chord(label, onset, keys[index])
        if chord is not None:
            bars[index].chords.append(chord)


def decode(folder: Path | str) -> Score:
    """Read measured audio readings and optional fold, lines and cues.

    Returns:
        The decoded native score.

    Raises:
        FileNotFoundError: A required reading is missing.

    """
    folder = Path(folder)
    for name in ("grid.txt", "chords.lab", "melody.json", "words.json"):
        if not (folder / name).is_file():
            raise FileNotFoundError(folder / name)
    rows = read_chords(folder / "chords.lab")
    beats = read_grid(folder / "grid.txt", rows[-1][1])
    words = read_words(folder / "words.json")
    track = key_track(rows, beats, words)
    keys = [key[0] for key in track]
    bars, offsets = measured_bars(beats, keys)
    context = MelodyContext(beats, offsets, rows, keys)
    prepared, reduced = prepare_lead(folder, context, words=words)
    write_melody(bars, prepared, offsets, keys)
    add_chords(bars, rows, beats, keys, folder / "chords.lab")
    score = Score(bars, [], [], minor=track[0][1])
    sources = list(range(len(bars)))
    mapping = list(range(1, len(bars) + 1))
    if (folder / "fold.json").is_file():
        sources, mapping = fold_score(score, folder / "fold.json", beats, rows, track)
    if reduced:
        add_lines(score, reduced, sources, offsets, keys)
    cut_divergent_ties(score.bars)
    if (folder / "cues.json").is_file():
        add_cues(score, folder / "cues.json", beats, mapping)
    validate(score)
    return score
