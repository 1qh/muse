"""Read a song from its writer's own MuseScore file: MuseScore exports it to MusicXML, and this builds the same `Score`.

Each bar keeps its own coordinate, as an audio song's does: an event, a chord or a text sits at its onset times 100.
"""

from __future__ import annotations

import pathlib
import tempfile
import xml.etree.ElementTree as ET
from fractions import Fraction

from muse import launch
from muse.audio import TimedChord
from muse.leland import CHORD_KIND
from muse.model import Bar, Event, Head, Issue, Lyric, Score, Text

EXPORT_SECONDS = 120
UNIT = 100
TEXT_SIZE = 10.0
TYPES = {
    "breve": Fraction(8),
    "whole": Fraction(4),
    "half": Fraction(2),
    "quarter": Fraction(1),
    "eighth": Fraction(1, 2),
    "16th": Fraction(1, 4),
    "32nd": Fraction(1, 8),
    "64th": Fraction(1, 16),
}
SHAPES = {
    "noteheadDiamondBlackOld": "filleddiamond",
    "noteheadDiamondHalfOld": "diamond",
    "noteheadXHalf": "x",
    "noteheadXBlack": "x",
    "noteheadTriangleDownBlack": "triangledown",
    "noteheadTriangleDownHalf": "triangledown",
}
NOTEHEADS = {"x": "x", "diamond": "diamond", "inverted triangle": "triangledown", "circle-x": "circlex"}
BAR_STYLES = {"light-heavy": "final", "light-light": "double"}
KIND_VALUES = {
    "major": "",
    "minor": "m",
    "augmented": "aug",
    "diminished": "dim",
    "dominant": "7",
    "major-seventh": "maj7",
    "minor-seventh": "m7",
    "diminished-seventh": "dim7",
    "augmented-seventh": "aug7",
    "half-diminished": "m7(b5)",
    "major-minor": "mmaj7",
    "major-sixth": "6",
    "minor-sixth": "m6",
    "dominant-ninth": "9",
    "major-ninth": "maj9",
    "minor-ninth": "m9",
    "dominant-11th": "11",
    "minor-11th": "m11",
    "dominant-13th": "13",
    "suspended-second": "sus2",
    "suspended-fourth": "sus4",
    "power": "5",
}


class WriterFileError(ValueError):
    """A writer's file the reader cannot carry whole into the score model."""


def export(path: pathlib.Path, folder: pathlib.Path) -> ET.Element:
    """Have MuseScore export the writer's file to MusicXML and parse it.

    Returns:
        The MusicXML root.

    Raises:
        WriterFileError: MuseScore wrote no MusicXML.

    """
    target = folder / f"{path.stem}.musicxml"
    launch.mscore(["-o", str(target), str(path)], EXPORT_SECONDS, check=True)
    if not target.exists():
        msg = f"{path.name}: MuseScore wrote no MusicXML"
        raise WriterFileError(msg)
    return ET.parse(target).getroot()


def number(node: ET.Element | None, tag: str, default: int = 0) -> int:
    text = None if node is None else node.findtext(tag)
    return default if text is None else int(float(text))


def head_of(note: ET.Element, x: float) -> Head | None:
    """Read a note's pitch, or a drum note's display position, its shape and ties.

    Returns:
        The head, or none for a rest.

    """
    pitch = note.find("pitch")
    if pitch is not None:
        step, octave, alter = pitch.findtext("step") or "C", number(pitch, "octave"), number(pitch, "alter")
    elif (unpitched := note.find("unpitched")) is not None:
        step, octave, alter = unpitched.findtext("display-step") or "C", number(unpitched, "display-octave"), 0
    else:
        return None
    shape = "normal"
    if (notehead := note.find("notehead")) is not None:
        shape = SHAPES.get(notehead.get("smufl") or "", NOTEHEADS.get(notehead.text or "", "normal"))
    ties = {tie.get("type") for tie in note.findall("tie")}
    return Head(x, 0.0, step, octave, None, shape, tie_start="start" in ties, tie_stop="stop" in ties, alter=alter)


def event_of(note: ET.Element, divisions: int, onset: Fraction, beams: list[int]) -> Event:
    """Read 1 note or rest as an event at its onset, with its length, tuplet ratio, beam and marks.

    Returns:
        The event.

    """
    x = float(onset) * UNIT
    head = head_of(note, x)
    dots = len(note.findall("dot"))
    kind = TYPES.get(note.findtext("type") or "", Fraction(0))
    nominal = kind * (2 - Fraction(1, 2**dots)) if kind else Fraction(number(note, "duration"), divisions)
    grace = note.find("grace") is not None
    event = Event(x, [head] if head else [], nominal, dots, note.findtext("stem"), grace=grace, onset=onset)
    if (modification := note.find("time-modification")) is not None:
        event.tuplet = True
        event.ratio = Fraction(number(modification, "normal-notes", 1), number(modification, "actual-notes", 1))
    rest = note.find("rest")
    if rest is not None and rest.get("measure") == "yes":
        event.bar_rest = True
    beam = note.find("beam")
    if beam is not None and beam.get("number") == "1":
        if beam.text == "begin":
            beams.append(len(beams) + 1)
        event.beam = beams[-1] if beams else None
        event.beam_state = beam.text
    notations = note.find("notations")
    if notations is not None:
        event.accent = notations.find("articulations/accent") is not None
        event.fermata = notations.find("fermata") is not None
        event.trill = notations.find("ornaments/trill-mark") is not None
        event.marks = [mark.tag for mark in notations.iter() if mark.tag in {"staccato", "tenuto", "arpeggiate"}]
    lyric = note.find("lyric")
    if lyric is not None and lyric.findtext("text"):
        event.lyric = Lyric(lyric.findtext("text") or "", lyric.findtext("syllabic") or "single")
    return event


def chord_of(harmony: ET.Element, onset: Fraction) -> TimedChord:
    """Read 1 chord symbol at its onset, its kind as the writer spelled it.

    Returns:
        The timed chord.

    Raises:
        WriterFileError: the chord names no root.

    """
    root = harmony.find("root")
    step = None if root is None else root.findtext("root-step")
    if step is None:
        msg = f"a chord at beat {onset} names no root"
        raise WriterFileError(msg)
    kind = harmony.find("kind")
    if kind is None:
        msg = f"a chord at beat {onset} names no kind"
        raise WriterFileError(msg)
    text = kind.get("text")
    value = (kind.text or "").strip()
    if not text and value not in KIND_VALUES:
        msg = f"a chord at beat {onset} has the kind {value!r}, which the reader does not know"
        raise WriterFileError(msg)
    written = text or KIND_VALUES[value]
    bass = harmony.find("bass")
    return TimedChord(
        float(onset) * UNIT,
        step,
        number(root, "root-alter"),
        CHORD_KIND.get(written, written),
        None if bass is None else bass.findtext("bass-step"),
        number(bass, "bass-alter"),
        onset,
    )


def direction_into(direction: ET.Element, bar: Bar, onset: Fraction) -> None:
    """Read 1 direction into its bar: a jump or sign by its sound, a tempo, a rehearsal mark, or words as a text."""
    sound = direction.find("sound")
    jump = sound is not None and any(sound.get(k) is not None for k in ("dalsegno", "dacapo", "tocoda", "fine"))
    if sound is not None:
        if (label := sound.get("segno")) is not None:
            bar.segno, bar.segno_label = True, label
        if sound.get("coda") is not None:
            bar.coda = True
        if sound.get("tocoda") is not None:
            bar.to_coda = True
        if (target := sound.get("dalsegno")) is not None:
            bar.dal_segno, bar.jump_to = True, target
        if sound.get("dacapo") is not None:
            bar.da_capo, bar.jump_to = True, "start"
        if sound.get("fine") is not None:
            bar.fine = True
        if (tempo := sound.get("tempo")) is not None:
            bar.tempo = ("", float(tempo))
    for kind in direction.findall("direction-type"):
        if (mark := kind.find("rehearsal")) is not None and mark.text:
            bar.rehearsal.append(mark.text.strip())
        if kind.find("segno") is not None:
            bar.segno = True
        if kind.find("coda") is not None:
            bar.coda = True
        words = kind.find("words")
        said = "" if words is None else (words.text or "").strip()
        if words is not None and said and not jump:
            bold, italic = words.get("font-weight") == "bold", words.get("font-style") == "italic"
            size = float(words.get("font-size") or TEXT_SIZE)
            above = direction.get("placement") != "below"
            bar.texts.append(Text(float(onset) * UNIT, 0.0, [(said, bold, italic)], above, size=size))


def barline_into(barline: ET.Element, bar: Bar) -> None:
    repeat = barline.find("repeat")
    if repeat is not None:
        bar.repeat_start |= repeat.get("direction") == "forward"
        bar.repeat_end |= repeat.get("direction") == "backward"
    ending = barline.find("ending")
    if ending is not None:
        if ending.get("type") == "start":
            bar.volta = (ending.get("number") or "1").split(",")[0].strip()
        else:
            bar.volta_stop = (ending.get("number") or "1").split(",")[0].strip()
    style = BAR_STYLES.get(barline.findtext("bar-style") or "")
    if style == "double":
        bar.double = True


def read(root: ET.Element, name: str) -> Score:
    """Build the score model from a writer's file exported to MusicXML: 1 part, its 1st staff and any 2nd.

    Returns:
        The score.

    Raises:
        WriterFileError: the file holds more than 1 part.

    """
    parts = root.findall("part")
    if len(parts) != 1:
        msg = f"{name}: {len(parts)} parts; a lead sheet reads 1 part of 1 or 2 staves"
        raise WriterFileError(msg)
    bars: list[Bar] = []
    flags: list[Issue] = []
    divisions, length = 1, Fraction(4)
    second = False
    for at, measure in enumerate(parts[0].findall("measure"), 1):
        bar = Bar(at, 0, 0.0, 0.0, length)
        voices: dict[tuple[str, str], list[Event]] = {}
        beams: list[int] = []
        position = Fraction(0)
        last_onset = Fraction(0)
        for node in measure:
            if node.tag == "attributes":
                divisions = number(node, "divisions", divisions)
                if (key := node.find("key")) is not None:
                    bar.key = number(key, "fifths")
                if (time := node.find("time")) is not None:
                    beats, beat_type = number(time, "beats", 4), number(time, "beat-type", 4)
                    bar.time, length = (beats, beat_type), Fraction(4 * beats, beat_type)
                    bar.length = length
            elif node.tag == "print" and node.get("new-system") == "yes":
                bar.new_system = True
            elif node.tag == "backup":
                position -= Fraction(number(node, "duration"), divisions)
            elif node.tag == "forward":
                position += Fraction(number(node, "duration"), divisions)
            elif node.tag == "harmony":
                bar.chords.append(chord_of(node, position))
            elif node.tag == "direction":
                direction_into(node, bar, position)
            elif node.tag == "barline":
                barline_into(node, bar)
            elif node.tag == "note":
                staff, voice = node.findtext("staff") or "1", node.findtext("voice") or "1"
                second |= staff != "1"
                onset = last_onset if node.find("chord") is not None else position
                event = event_of(node, divisions, onset, beams)
                held = voices.setdefault((staff, voice), [])
                if node.find("chord") is not None and held:
                    held[-1].heads += event.heads
                else:
                    held.append(event)
                    last_onset = onset
                    if node.find("grace") is None:
                        position = onset + Fraction(number(node, "duration"), divisions)
        bar.right = float(bar.length) * UNIT
        bar.voices = [events for (staff, _), events in sorted(voices.items()) if staff == "1"]
        bar.voices2 = [events for (staff, _), events in sorted(voices.items()) if staff != "1"]
        bars.append(bar)
    if not bars:
        msg = f"{name}: no bars"
        raise WriterFileError(msg)
    bars[-1].final = True
    return Score(bars, [], flags, second)


def decode(path: pathlib.Path) -> Score:
    """Read a writer's MuseScore file into the score model.

    Returns:
        The score.

    """
    with tempfile.TemporaryDirectory(prefix="writerfile-") as folder:
        root = export(path, pathlib.Path(folder))
    return read(root, path.name)
