"""Read what a saved MuseScore file actually holds, in either format, bar by bar."""

from __future__ import annotations

import dataclasses
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction
from typing import TYPE_CHECKING

from muse import jumps

if TYPE_CHECKING:
    import pathlib

DURATIONS = {
    "long": Fraction(4),
    "breve": Fraction(2),
    "whole": Fraction(1),
    "half": Fraction(1, 2),
    "quarter": Fraction(1, 4),
    "eighth": Fraction(1, 8),
    "16th": Fraction(1, 16),
    "32nd": Fraction(1, 32),
    "64th": Fraction(1, 64),
}
GRACE = ("acciaccatura", "appoggiatura", "grace4", "grace16", "grace32", "grace8after", "grace16after", "grace32after")


@dataclasses.dataclass
class FileBar:
    pitches: list[int] = dataclasses.field(default_factory=list)
    chords: list[tuple[Fraction, int, int, str]] = dataclasses.field(default_factory=list)
    signs: list[str] = dataclasses.field(default_factory=list)
    jumps: list[tuple[str, str, str]] = dataclasses.field(default_factory=list)
    length: Fraction = Fraction(0)


def root_of(path: pathlib.Path) -> ET.Element:
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist() if n.endswith(".mscx") and "/" not in n)
        return ET.fromstring(z.read(name))


def staves(root: ET.Element) -> list[ET.Element]:
    score = root.find("Score")
    if score is None:
        raise AssertionError
    return [s for s in score.findall("Staff") if s.find("Measure") is not None]


def length_of(event: ET.Element, scale: Fraction) -> Fraction:
    if any(event.find(tag) is not None for tag in GRACE):
        return Fraction(0)
    text = event.findtext("duration")
    if text is not None and text and event.findtext("durationType") == "measure":
        return Fraction(text)
    base = DURATIONS.get(event.findtext("durationType") or "", Fraction(0))
    dots = int(event.findtext("dots") or 0)
    return base * (2 - Fraction(1, 2**dots)) * scale


def read_bar(measure: ET.Element) -> FileBar:
    bar = FileBar()
    for marker in measure.iter("Marker"):
        bar.signs.append(marker.findtext("label") or "")
    for jump in measure.iter("Jump"):
        bar.jumps.append((
            jump.findtext("jumpTo") or "",
            jump.findtext("playUntil") or "",
            jump.findtext("continueAt") or "",
        ))
    for voice in measure.findall("voice"):
        at = _read_voice(voice, bar)
        bar.length = max(bar.length, at)
    return bar


def _read_voice(voice: ET.Element, bar: FileBar) -> Fraction:
    at = Fraction(0)
    scale = Fraction(1)
    for node in voice:
        if node.tag == "location":
            at += Fraction(node.findtext("fractions") or "0")
        elif node.tag == "Tuplet":
            scale = Fraction(int(node.findtext("normalNotes") or 1), int(node.findtext("actualNotes") or 1))
        elif node.tag == "endTuplet":
            scale = Fraction(1)
        elif node.tag == "Harmony":
            info = node.find("harmonyInfo")
            holder = info if info is not None else node
            bar.chords.append((
                at * 4,
                int(holder.findtext("root") or -1),
                int(holder.findtext("base") or holder.findtext("bass") or -1),
                holder.findtext("name") or "",
            ))
        elif node.tag in {"Chord", "Rest"}:
            if node.tag == "Chord":
                bar.pitches += [int(n.findtext("pitch") or 0) for n in node.findall("Note")]
            at += length_of(node, scale)
    return at


def read(path: pathlib.Path) -> list[list[FileBar]]:
    """Read 1 list of bars per staff.

    Returns:
        The bars of every staff.

    """
    return [[read_bar(m) for m in staff.findall("Measure")] for staff in staves(root_of(path))]


def difference(a: pathlib.Path, b: pathlib.Path) -> list[str]:
    """Where 2 files disagree about notes, chords, chord beats, signs or jumps: everything a file plays.

    Returns:
        Every disagreement found.

    """
    one, two = read(a), read(b)
    problems = []
    if len(one) != len(two):
        return [f"{len(one)} staves against {len(two)}"]
    for number, (left, right) in enumerate(zip(one, two, strict=True), 1):
        if len(left) != len(right):
            problems.append(f"staff {number}: {len(left)} bars against {len(right)}")
            continue
        for index, (x, y) in enumerate(zip(left, right, strict=True), 1):
            if sorted(x.pitches) != sorted(y.pitches):
                problems.append(f"bar {index} staff {number}: notes differ")
            if sorted(x.chords) != sorted(y.chords):
                problems.append(f"bar {index}: chords differ {sorted(x.chords)} {sorted(y.chords)}")
            if sorted(x.signs) != sorted(y.signs):
                problems.append(f"bar {index}: signs differ {x.signs} {y.signs}")
            if sorted(x.jumps) != sorted(y.jumps):
                problems.append(f"bar {index}: jumps differ {x.jumps} {y.jumps}")
    return problems


def boxed_sign_problems(element: ET.Element) -> list[str]:
    """Check that a jump sign other than Fine and D.C. prints its symbol alone, in its colored box.

    Returns:
        The element's word and box problems; none for Fine and D.C., which stay the sheet's words, unboxed.

    """
    if any(element.findtext(tag) == value for tag, value in jumps.WORD_SIGNS):
        return []
    problems: list[str] = []
    found = element.find("text")
    words = "".join([found.text or "", *(child.tail or "" for child in found)]).strip() if found is not None else ""
    if words:
        problems.append(f"jump sign carries words: {words}")
    box = element.find("frameFgColor")
    kind = {s.text or "" for s in element.iter("sym")}
    if element.findtext("frameType") != "1" or box is None:
        problems.append(f"jump sign {sorted(kind)} has no box")
    elif (box.get("r") == "220") != ("segno" in kind) or (box.get("b") == "220") != ("coda" in kind):
        problems.append(f"jump sign {sorted(kind)} has the wrong box color")
    return problems


def builtin_sign_problems(path: pathlib.Path) -> list[str]:
    """Segno and coda must be the application's own symbols, sized by its own size setting.

    Returns:
        Every sign problem found.

    """
    problems: list[str] = []
    root = root_of(path)
    for marker in root.iter("Marker"):
        label = marker.findtext("label")
        if label not in {"segno", "codab"}:
            continue
        text = marker.find("text")
        symbols = [s.text for s in text.iter("sym")] if text is not None else []
        wanted = "segno" if label == "segno" else "coda"
        if wanted not in symbols:
            problems.append(f"{label} is not the built-in sign")
        if root.get("version", "").startswith("4") and marker.findtext("markerType") != label:
            problems.append(f"{label} has no marker type, so it prints as an end-of-bar marker")
        if marker.find("family") is not None:
            problems.append(f"{label} forces a font")
    for element in [*root.iter("Marker"), *root.iter("Jump")]:
        problems += boxed_sign_problems(element)
    return problems


TEXT_ELEMENTS = ("StaffText", "SystemText", "Tempo", "RehearsalMark", "Expression")


def empty_text_problems(path: pathlib.Path) -> list[str]:
    """Every text element with nothing to print: MuseScore still places it and reserves room for it.

    Returns:
        Every empty text element found.

    """
    problems = []
    for number, staff in enumerate(staves(root_of(path)), 1):
        for bar, measure in enumerate(staff.findall("Measure"), 1):
            for tag in TEXT_ELEMENTS:
                for element in measure.iter(tag):
                    shown = element.find("text")
                    if shown is None or ("".join(shown.itertext()).strip() or shown.find(".//sym") is not None):
                        continue
                    problems.append(f"staff {number} bar {bar}: an empty {tag}")
    return problems
