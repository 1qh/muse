"""Chord spelling from the key and chord degrees; note spellings remain untouched."""

from __future__ import annotations

import dataclasses
import re
from typing import TYPE_CHECKING

from muse import chordnames, scorefile
from muse.model import LETTERS, Chord

if TYPE_CHECKING:
    import pathlib
    import xml.etree.ElementTree as ET

    from muse.model import Score

PITCHES = (0, 2, 4, 5, 7, 9, 11)
NATURAL_TPC = (14, 16, 18, 13, 15, 17, 19)
SEVENTH = 7


def tpc(step: str, alter: int) -> int:
    text = step.replace("♭", "b").replace("♯", "#")
    if re.fullmatch(r"[A-G][b#]*", text) is None:
        msg = f"invalid chord letter: {step!r}"
        raise ValueError(msg)
    return NATURAL_TPC[LETTERS.index(text[0])] + 7 * (alter + text.count("#") - text.count("b"))


def pitch(value: int) -> int:
    return (value - 14) * 7 % 12


def note(value: int) -> tuple[str, int]:
    index = next(index for index, natural in enumerate(NATURAL_TPC) if (value - natural) % 7 == 0)
    return LETTERS[index], (value - NATURAL_TPC[index]) // 7


def in_key(value: int, fifths: int) -> int:
    return next((candidate for candidate in range(13 + fifths, 20 + fifths) if pitch(candidate) == pitch(value)), value)


def degree(root: int, number: int, semitones: int) -> int:
    step, _ = note(root)
    index = (LETTERS.index(step) + number - 1) % len(LETTERS)
    alter = (pitch(root) + semitones - PITCHES[index] + 6) % 12 - 6
    return tpc(LETTERS[index], alter)


def _quality(text: str) -> tuple[dict[int, int], str, int]:
    tones = {1: 0, 3: 4, 5: 7}
    diminished = False
    half = False
    if text.startswith(("dim", "o", "0", "ø")):
        prefix = "dim" if text.startswith("dim") else text[0]
        half = prefix in {"0", "ø"}
        diminished = not half
        tones = {1: 0, 3: 3, 5: 6}
        text = text[len(prefix) :]
        if half:
            tones[7] = 10
    elif text.startswith(("aug", "+")):
        prefix = "aug" if text.startswith("aug") else "+"
        tones[5] = 8
        text = text[len(prefix) :]
    elif text.startswith("m") and not text.startswith("maj"):
        tones[3] = 3
        text = text[1:]
    return tones, text, 9 if diminished else 10


def _chord_token(tones: dict[int, int], token: str, seventh: int) -> None:
    if token.startswith("sus"):
        number = int(token[3:] or "4")
        tones.pop(3, None)
        tones[number] = PITCHES[(number - 1) % len(PITCHES)]
        return
    if token.startswith(("no", "omit")):
        tones.pop(int(token.removeprefix("no").removeprefix("omit")), None)
        return
    added = token.startswith("add")
    bare = token.removeprefix("add")
    alteration = 1 if bare.startswith("#") else -1 if bare.startswith("b") else 0
    number = int(bare.lstrip("b#"))
    if number >= SEVENTH and not added and not alteration:
        tones[SEVENTH] = seventh
        for extension in (9, 11, 13):
            if extension <= number:
                tones[extension] = PITCHES[(extension - 1) % len(PITCHES)]
    else:
        tones[number] = PITCHES[(number - 1) % len(PITCHES)] + alteration


def chord_degrees(kind: str) -> dict[int, int]:
    """Read chord degrees, retaining their diatonic identities.

    Returns:
        Semitones by chord degree.

    Raises:
        ValueError: The quality contains an unknown token.

    """
    text = chordnames.stored(kind).replace("(", "").replace(")", "").replace("♭", "b").replace("♯", "#")
    tones, text, seventh = _quality(text)
    if text.startswith(("maj", "M", "^")):
        seventh = 11
        text = text[3:] if text.startswith("maj") else text[1:]
    if text == "5":
        return {1: 0, 5: 7}
    tokens = re.findall(r"(?:add|sus|no|omit)?[b#]?(?:13|11|[2-9])|sus", text)
    if "".join(tokens) != text:
        msg = f"unknown chord quality: {kind!r}"
        raise ValueError(msg)
    for token in tokens:
        _chord_token(tones, token, seventh)
    return tones


def spelled(chord: Chord, fifths: int) -> Chord:
    """Spell chord roots and basses by their harmonic roles.

    Returns:
        The chord with corrected letters and unchanged pitches.

    """
    root = in_key(tpc(chord.root, chord.root_alter), fifths)
    step, alter = note(root)
    result = dataclasses.replace(chord, root=step, root_alter=alter)
    if chord.bass is not None:
        bass = tpc(chord.bass, chord.bass_alter)
        tones = [degree(root, number, semitones) for number, semitones in chord_degrees(chord.kind).items()]
        bass = next((tone for tone in tones if pitch(tone) == pitch(bass)), in_key(bass, fifths))
        result.bass, result.bass_alter = note(bass)
    return result


def normalize(score: Score) -> None:
    fifths = 0
    for bar in score.bars:
        if bar.key is not None:
            fifths = bar.key
        bar.chords = [spelled(chord, fifths) for chord in bar.chords]


def name(chord: Chord) -> str:
    def accidental(alter: int) -> str:
        return "#" * alter if alter > 0 else "b" * -alter

    bass = f"/{chord.bass}{accidental(chord.bass_alter)}" if chord.bass is not None else ""
    return f"{chord.root}{accidental(chord.root_alter)}{chord.kind}{bass}"


def _harmony_chord(element: ET.Element) -> Chord | None:
    info = element.find("harmonyInfo")
    held = element if info is None else info
    root = held.findtext("root")
    if root is None:
        return None
    step, alter = note(int(root))
    bass = held.findtext("base")
    if bass is None:
        bass = held.findtext("bass")
    bass_step, bass_alter = note(int(bass)) if bass is not None else (None, 0)
    return Chord(0.0, step, alter, held.findtext("name", ""), bass_step, bass_alter)


def problems(path: pathlib.Path) -> list[str]:
    """Judge every saved harmony using the key in force and both slash bass fields.

    Returns:
        Findings with bar, staff and chord names.

    """
    failures: list[str] = []
    for staff_number, staff in enumerate(scorefile.staves(scorefile.root_of(path)), 1):
        fifths = 0
        for number, measure in enumerate(staff.findall("Measure"), 1):
            for element in measure.iter():
                if element.tag == "KeySig":
                    value = element.findtext("concertKey")
                    if value is None:
                        value = element.findtext("accidental")
                    if value is not None:
                        fifths = int(value)
                elif element.tag == "Harmony":
                    chord = _harmony_chord(element)
                    if chord is None:
                        continue
                    wanted = spelled(chord, fifths)
                    if chord != wanted:
                        failures.append(f"bar {number} staff {staff_number}: chord {name(chord)} must be {name(wanted)}")
    return failures
