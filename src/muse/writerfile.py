"""Read a song from its writer's own MuseScore file: MuseScore exports it to MusicXML, and this builds the same `Score`.

Each bar keeps its own coordinate, as an audio song's does: an event, a chord or a text sits at its onset times 100.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction

from muse import launch, leland
from muse.audio import TimedChord
from muse.model import Bar, Event, Head, InstrumentChange, Lyric, Score, Staff, StaffName, Text, settle_staves
from muse.musicxml import SHAPES, TYPES

EXPORT_SECONDS = 120
UNIT = 100
TEXT_SIZE = 10.0
NOTE_TYPES = {name: length for length, name in TYPES.items()}
SMUFL_SHAPES = {
    "noteheadDiamondBlackOld": "filleddiamond",
    "noteheadDiamondHalfOld": "diamond",
    "noteheadXHalf": "x",
    "noteheadXBlack": "x",
    "noteheadTriangleDownBlack": "filledtriangledown",
    "noteheadTriangleDownHalf": "triangledown",
}
NOTEHEADS = {written: shape for shape, written in SHAPES.items() if shape not in {"filleddiamond", "filledtriangledown"}}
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
    return ET.fromstring(escaped_ampersands(target.read_text(encoding="utf-8")))


BARE_AMPERSAND = re.compile(r"&(?![A-Za-z][A-Za-z0-9]*;|#[0-9]+;|#x[0-9A-Fa-f]+;)")


def escaped_ampersands(text: str) -> str:
    """Escape every `&` that starts no XML entity.

    MuseScore's MusicXML export writes a font name such as `UTM A&S Graceland` into an attribute unescaped, which
    no XML parser accepts; the fix belongs in MuseScoreLite's exporter, and this repair stands until it ships.

    Returns:
        The text with every bare ampersand escaped.

    """
    return BARE_AMPERSAND.sub("&amp;", text)


def placed(node: ET.Element, position: Fraction, divisions: int) -> Fraction:
    """Find where a harmony or direction sits: the cursor, moved by the offset the writer gave it.

    An offset places a chord or a word inside a held note, as a chord on beat 3 of a whole note.

    Returns:
        The onset.

    """
    return position + Fraction(number(node, "offset"), divisions)


def number(node: ET.Element | None, tag: str, default: int = 0) -> int:
    text = None if node is None else node.findtext(tag)
    return default if text is None else int(float(text))


def head_of(note: ET.Element, x: float) -> Head | None:
    """Read a note's pitch, or a drum note's display position, its shape and ties.

    Returns:
        The head, or none for a rest.

    Raises:
        WriterFileError: The note names no pitch, no unpitched step and no rest, or its pitch has no step.

    """
    pitch = note.find("pitch")
    if pitch is not None:
        step, octave, alter = pitch.findtext("step"), number(pitch, "octave"), number(pitch, "alter")
    elif (unpitched := note.find("unpitched")) is not None:
        step, octave, alter = unpitched.findtext("display-step"), number(unpitched, "display-octave"), 0
    elif note.find("rest") is not None:
        return None
    else:
        msg = "a note with no pitch, no unpitched display step and no rest"
        raise WriterFileError(msg)
    if step is None or not step.strip():
        msg = "a note whose pitch names no step"
        raise WriterFileError(msg)
    shape = "normal"
    notehead = note.find("notehead")
    if notehead is not None:
        shape = SMUFL_SHAPES.get(notehead.get("smufl") or "", NOTEHEADS.get(notehead.text or "", "normal"))
        if notehead.get("filled") == "yes" and shape in {"diamond", "triangledown"}:
            shape = "filled" + shape
    ties = {tie.get("type") for tie in note.findall("tie")}
    return Head(
        x,
        0.0,
        step,
        octave,
        None,
        shape,
        tie_start="start" in ties,
        tie_stop="stop" in ties,
        alter=alter,
        parentheses=notehead is not None and notehead.get("parentheses") == "yes",
    )


MARKS = frozenset({"staccato", "tenuto", "scoop", "arpeggiate", "tremolo", "inverted-mordent"})


def marks_into(notations: ET.Element, event: Event) -> None:
    """Carry every mark a note's notations hold: accents, fermata, trill, the writer's marks, slurs, glissandos."""
    event.accent = notations.find("articulations/accent") is not None
    event.fermata = notations.find("fermata") is not None
    event.trill = notations.find("ornaments/trill-mark") is not None
    event.marks = [
        "arpeggiate-up" if mark.tag == "arpeggiate" and mark.get("direction") == "up" else mark.tag
        for mark in notations.iter()
        if mark.tag in MARKS
    ]
    event.marks += [f"glissando-{glide.get('type')}" for glide in notations.iter("glissando")]
    grouped = [tuplet.get("type") for tuplet in notations.iter("tuplet") if tuplet.get("type") in {"start", "stop"}]
    if grouped:
        event.tuplet_state = grouped[0]
    slurs = {slur.get("type") for slur in notations.iter("slur")}
    for head in event.heads[:1]:
        head.slur_start, head.slur_stop = "start" in slurs, "stop" in slurs


def event_of(note: ET.Element, divisions: int, onset: Fraction, beams: list[int]) -> Event:
    """Read 1 note or rest as an event at its onset, with its length, tuplet ratio, beam and marks.

    Returns:
        The event.

    """
    x = float(onset) * UNIT
    head = head_of(note, x)
    dots = len(note.findall("dot"))
    kind = NOTE_TYPES.get(note.findtext("type") or "", Fraction(0))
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
        marks_into(notations, event)
    lyric = note.find("lyric")
    sung = None if lyric is None else lyric.findtext("text")
    if lyric is not None and sung is not None and sung.strip():
        event.lyric = Lyric(sung, lyric.findtext("syllabic") or "single")
    return event


DEGREE_SIGNS = {-2: "bb", -1: "b", 0: "", 1: "#", 2: "##"}
DEGREE_WORDS = {"add": "add", "alter": "", "subtract": "no"}


def degrees_of(harmony: ET.Element) -> str:
    """Spell a chord's degrees as the writer printed them after its kind.

    An added 11th reads `add11`, a flat 5th `b5`, an omitted 3rd `no3`; MuseScore exports the kind's text without them.

    Returns:
        The degrees' spelling, empty for a chord with none.

    Raises:
        WriterFileError: a degree names no value or an unknown type.

    """
    spelled = ""
    for degree in harmony.iter("degree"):
        value, kind = degree.findtext("degree-value"), (degree.findtext("degree-type") or "").strip()
        if value is None or not value.strip() or kind not in DEGREE_WORDS:
            msg = f"a chord degree with value {value!r} and type {kind!r}, which the reader does not know"
            raise WriterFileError(msg)
        sign = DEGREE_SIGNS[number(degree, "degree-alter")] if kind != "subtract" else ""
        spelled += DEGREE_WORDS[kind] + sign + value.strip()
    return spelled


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
    spelled = text is not None and len(text) > 0
    if not spelled and value not in KIND_VALUES:
        msg = f"a chord at beat {onset} has the kind {value!r}, which the reader does not know"
        raise WriterFileError(msg)
    written = (text if text is not None and spelled else KIND_VALUES[value]) + degrees_of(harmony)
    bass = harmony.find("bass")
    return TimedChord(
        float(onset) * UNIT,
        step,
        number(root, "root-alter"),
        leland.CHORD_KIND.get(written, written),
        None if bass is None else bass.findtext("bass-step"),
        number(bass, "bass-alter"),
        onset,
    )


JUMP_SOUNDS = ("dalsegno", "dacapo", "tocoda", "fine")


def sound_into(sound: ET.Element, bar: Bar) -> None:
    """Read a direction's sound into its bar: a segno by its label, a coda, a jump by its target, Fine, a tempo."""
    if (label := sound.get("segno")) is not None:
        bar.segno, bar.segno_label = True, label
    bar.coda |= sound.get("coda") is not None
    bar.to_coda |= sound.get("tocoda") is not None
    if (target := sound.get("dalsegno")) is not None:
        bar.dal_segno, bar.jump_to = True, target
    if sound.get("dacapo") is not None:
        bar.da_capo, bar.jump_to = True, "start"
    bar.fine |= sound.get("fine") is not None
    if (tempo := sound.get("tempo")) is not None:
        bar.tempo = ("", float(tempo))


def direction_into(direction: ET.Element, bar: Bar, onset: Fraction) -> None:
    """Read 1 direction into its bar: a jump or sign by its sound, a tempo, a rehearsal mark, or words as a text."""
    sound = direction.find("sound")
    jump = sound is not None and any(sound.get(k) is not None for k in JUMP_SOUNDS)
    if sound is not None:
        sound_into(sound, bar)
    for kind in direction.findall("direction-type"):
        mark = kind.find("rehearsal")
        label = None if mark is None else mark.text
        if label is not None and label.strip():
            bar.rehearsal.append(label.strip())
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
        number_text = ending.get("number")
        if number_text is None or not number_text.strip():
            msg = "a volta with no number; MusicXML requires one"
            raise WriterFileError(msg)
        if ending.get("type") == "start":
            bar.volta = number_text.split(",")[0].strip()
        else:
            bar.volta_stop = number_text.split(",")[0].strip()
    style = BAR_STYLES.get(barline.findtext("bar-style") or "")
    if style == "double":
        bar.double = True


@dataclasses.dataclass(frozen=True)
class Instrument:
    """1 instrument of the part list: its name, MusicXML id and MIDI program (0-based, as MuseScore stores it).

    The program is None when the part list gives none; an instrument change to it is refused rather than played as piano.
    """

    name: str
    musicxml_id: str
    program: int | None


def instruments_of(root: ET.Element) -> dict[str, Instrument]:
    """Read every score-instrument of the part list with the MIDI program its midi-instrument gives (1-based there).

    Returns:
        Each instrument by its id.

    """
    programs: dict[str | None, int] = {}
    for midi in root.iter("midi-instrument"):
        text = midi.findtext("midi-program")
        if text is not None and text.strip():
            programs[midi.get("id")] = int(text) - 1
    return {
        each.get("id", ""): Instrument(
            each.findtext("instrument-name") or "",
            each.findtext("instrument-sound") or "",
            programs.get(each.get("id")),
        )
        for each in root.iter("score-instrument")
    }


@dataclasses.dataclass
class Reading:
    """Carry divisions per quarter, bar length, staff count and the part list's instruments between measures."""

    divisions: int = 1
    length: Fraction = dataclasses.field(default_factory=lambda: Fraction(4))
    staves: int = 1
    instruments: dict[str, Instrument] = dataclasses.field(default_factory=dict)


@dataclasses.dataclass
class Measure:
    """1 measure being read: its bar, its events per staff and voice, its beams and its time cursor."""

    bar: Bar
    voices: dict[tuple[str, str], list[Event]] = dataclasses.field(default_factory=dict)
    beams: list[int] = dataclasses.field(default_factory=list)
    position: Fraction = dataclasses.field(default_factory=Fraction)
    last_onset: Fraction = dataclasses.field(default_factory=Fraction)


def attributes_into(node: ET.Element, measure: Measure, reading: Reading) -> None:
    """Read divisions, clefs, key and time; a time change sets this bar's length and every later bar's.

    Raises:
        WriterFileError: A clef has no sign.

    """
    reading.divisions = number(node, "divisions", reading.divisions)
    reading.staves = max(reading.staves, number(node, "staves", 1))
    if (key := node.find("key")) is not None:
        measure.bar.key = number(key, "fifths")
    if (time := node.find("time")) is not None:
        beats, beat_type = number(time, "beats", 4), number(time, "beat-type", 4)
        reading.length = Fraction(4 * beats, beat_type)
        measure.bar.time, measure.bar.length = (beats, beat_type), reading.length
    for written in node.findall("clef"):
        sign = written.findtext("sign")
        if sign is None:
            msg = "a clef with no sign"
            raise WriterFileError(msg)
        clef = (sign, number(written, "line", 2), number(written, "clef-octave-change"))
        if clef != ("G", 2, 0) or measure.bar.number != 1 or measure.position:
            measure.bar.clefs.append((int(written.get("number", "1")), measure.position, clef))


def note_into(node: ET.Element, measure: Measure, reading: Reading) -> None:
    """Read 1 note into its staff and voice: a chord note joins the event before it, any other advances the cursor."""
    staff, voice = node.findtext("staff") or "1", node.findtext("voice") or "1"
    reading.staves = max(reading.staves, int(staff))
    chord = node.find("chord") is not None
    onset = measure.last_onset if chord else measure.position
    event = event_of(node, reading.divisions, onset, measure.beams)
    held = measure.voices.setdefault((staff, voice), [])
    if chord and held:
        held[-1].heads += event.heads
        return
    held.append(event)
    measure.last_onset = onset
    if node.find("grace") is None:
        measure.position = onset + Fraction(number(node, "duration"), reading.divisions)


def instrument_change_into(node: ET.Element, measure: Measure, reading: Reading) -> None:
    """Read a measure-level instrument change at the cursor, with the part list's instrument and program.

    Raises:
        WriterFileError: The change names an instrument the part list lacks, or one with no MIDI program or sound id.

    """
    change = node.find("instrument-change")
    if change is None:
        return
    instrument = reading.instruments.get(change.get("id", ""))
    if instrument is None:
        msg = f"bar {measure.bar.number}: instrument change to {change.get('id')!r}, absent from the part list"
        raise WriterFileError(msg)
    if instrument.program is None or not instrument.musicxml_id:
        msg = f"bar {measure.bar.number}: instrument change to {instrument.name!r} with no MIDI program or sound id"
        raise WriterFileError(msg)
    measure.bar.instrument_changes.append(
        InstrumentChange(
            measure.position,
            "",
            instrument.name,
            instrument.name,
            instrument.musicxml_id,
            instrument.program,
        ),
    )


def measure_of(node: ET.Element, at: int, reading: Reading) -> Bar:
    """Read 1 measure into its bar.

    Returns:
        The bar.

    """
    measure = Measure(Bar(at, 0, 0.0, 0.0, reading.length))
    bar = measure.bar
    for child in node:
        if child.tag == "attributes":
            attributes_into(child, measure, reading)
        elif child.tag == "print":
            bar.new_system |= child.get("new-system") == "yes"
        elif child.tag in {"backup", "forward"}:
            step = Fraction(number(child, "duration"), reading.divisions)
            measure.position += step if child.tag == "forward" else -step
        elif child.tag == "harmony":
            bar.chords.append(chord_of(child, placed(child, measure.position, reading.divisions)))
        elif child.tag == "direction":
            direction_into(child, bar, placed(child, measure.position, reading.divisions))
        elif child.tag == "sound":
            instrument_change_into(child, measure, reading)
        elif child.tag == "barline":
            barline_into(child, bar)
        elif child.tag == "note":
            note_into(child, measure, reading)
    bar.right = float(bar.length) * UNIT
    bar.voices = [events for (staff, _), events in sorted(measure.voices.items()) if staff == "1"]
    bar.others = [
        Staff([events for (staff, _), events in sorted(measure.voices.items()) if int(staff) == number])
        for number in range(2, reading.staves + 1)
    ]
    return bar


MAX_STAVES_AFTER_FIRST = 1


def sounds(part: ET.Element) -> bool:
    """Tell a part that holds at least 1 note, not only rests: MuseScore marks every hidden-when-empty staff alike.

    Returns:
        Whether the part holds a note.

    """
    return any(note.find("rest") is None for note in part.iter("note"))


def other_part_into(part: ET.Element, bars: list[Bar], name: str) -> None:
    """Append a part of 1 staff to every bar.

    Raises:
        WriterFileError: The named part has another bar count or more than 1 staff.

    """
    measures = part.findall("measure")
    if len(measures) != len(bars):
        msg = f"{name}: {len(measures)} bars against {len(bars)}"
        raise WriterFileError(msg)
    reading = Reading()
    for bar, node in zip(bars, measures, strict=True):
        other = measure_of(node, bar.number, reading)
        if reading.staves > MAX_STAVES_AFTER_FIRST:
            msg = f"{name}: bar {bar.number} holds {reading.staves} staves; a part after the first must hold 1 staff"
            raise WriterFileError(msg)
        bar.others.append(Staff(other.voices, other.texts))
        bar.clefs.extend((len(bar.others) + 1, onset, clef) for _, onset, clef in other.clefs)


def read(root: ET.Element, name: str) -> Score:
    """Read every part holding a note into its staff in score order; a part of rests only never prints.

    Returns:
        The score.

    Raises:
        WriterFileError: No kept part or bar exists, or an added part has more than 1 staff.

    """
    parts = [part for part in root.findall("part") if sounds(part)]
    if not parts:
        msg = f"{name}: no part holds a note"
        raise WriterFileError(msg)
    reading = Reading(instruments=instruments_of(root))
    bars = [measure_of(node, at, reading) for at, node in enumerate(parts[0].findall("measure"), 1)]
    if not bars:
        msg = f"{name}: no bars"
        raise WriterFileError(msg)
    score = Score(bars, [], [])
    settle_staves(score)
    names = {part.get("id"): part for part in root.findall("part-list/score-part")}
    for part in parts[1:]:
        listed = names.get(part.get("id"))
        staff_name = StaffName(
            "" if listed is None else listed.findtext("part-name", ""),
            "" if listed is None else listed.findtext("part-abbreviation", ""),
        )
        other_part_into(part, bars, f"{name}: part {part.get('id')!r} ({staff_name.name})")
        score.others.append(staff_name)
    bars[-1].final = True
    return score


def decode(path: pathlib.Path) -> Score:
    """Read a writer's MuseScore file into the score model.

    Returns:
        The score.

    Raises:
        WriterFileError: A bar's instrument changes and the file's InstrumentChange texts differ in count.

    """
    with tempfile.TemporaryDirectory(prefix="writerfile-") as folder:
        root = export(path, pathlib.Path(folder))
    score = read(root, path.name)
    native_routes(path, score)
    words = change_words(path)
    for bar in score.bars:
        texts = words.get(bar.number, [])
        if len(texts) != len(bar.instrument_changes):
            held = len(bar.instrument_changes)
            msg = f"{path.name}: bar {bar.number} holds {held} instrument changes, the file {len(texts)}"
            raise WriterFileError(msg)
        bar.instrument_changes = [
            dataclasses.replace(change, words=text) for change, text in zip(bar.instrument_changes, texts, strict=True)
        ]
    return score


def change_words(path: pathlib.Path) -> dict[int, list[str]]:
    """Read each measure's InstrumentChange texts from the writer's file itself, the only place they are exact.

    Returns:
        The texts per 1-based measure of the first staff, in order.

    Raises:
        WriterFileError: The file holds no score.

    """
    with zipfile.ZipFile(path) as archive:
        name = next((n for n in archive.namelist() if n.endswith(".mscx")), None)
        if name is None:
            msg = f"{path.name}: no score inside"
            raise WriterFileError(msg)
        score = ET.fromstring(escaped_ampersands(archive.read(name).decode("utf-8")))
    staff = score.find("Score/Staff")
    found: dict[int, list[str]] = {}
    for number, measure in enumerate([] if staff is None else staff.iter("Measure"), 1):
        for change in measure.iter("InstrumentChange"):
            text = change.find("text")
            found.setdefault(number, []).append("".join(text.itertext()).strip() if text is not None else "")
    return found


def native_routes(path: pathlib.Path, score: Score) -> None:
    """Read marker labels and jump playback properties from the native score, never its printed words.

    Raises:
        WriterFileError: The native lead staff has another measure count or multiple jumps in one measure.

    """
    with zipfile.ZipFile(path) as archive:
        name = next(n for n in archive.namelist() if n.endswith(".mscx") and "/" not in n)
        root = ET.fromstring(escaped_ampersands(archive.read(name).decode("utf-8")))
    staff = root.find("Score/Staff")
    measures = [] if staff is None else staff.findall("Measure")
    if len(measures) != len(score.bars):
        msg = f"{path.name}: native lead staff has {len(measures)} measures against {len(score.bars)}"
        raise WriterFileError(msg)
    targets = {node.findtext("jumpTo") for measure in measures for node in measure.iter("Jump")}
    continuations = {node.findtext("continueAt") for measure in measures for node in measure.iter("Jump")}
    ends = {node.findtext("playUntil") for measure in measures for node in measure.iter("Jump")}
    stops = {
        node.findtext("playUntil")
        for measure in measures
        for node in measure.iter("Jump")
        if not bool(node.findtext("continueAt"))
    }
    for bar, measure in zip(score.bars, measures, strict=True):
        bar.segno = bar.coda = bar.to_coda = bar.fine = bar.dal_segno = bar.da_capo = False
        for marker in measure.iter("Marker"):
            label = marker.findtext("label", "")
            if label == "segno" or label in targets:
                bar.segno, bar.segno_label = True, label
            elif label == "codab" or label in continuations:
                bar.coda, bar.coda_label = True, label
            elif label == "fine" or label in stops:
                bar.fine, bar.fine_label = True, label
            elif label == "coda" or label in ends:
                bar.to_coda, bar.to_coda_label = True, label
        jumps = list(measure.iter("Jump"))
        if len(jumps) > 1:
            msg = f"{path.name}: bar {bar.number} holds {len(jumps)} jumps"
            raise WriterFileError(msg)
        for jump in jumps:
            bar.jump_to = jump.findtext("jumpTo", "")
            bar.da_capo, bar.dal_segno = bar.jump_to == "start", bar.jump_to != "start"
            bar.jump_until = jump.findtext("playUntil") or None
            bar.jump_continue = jump.findtext("continueAt", "")
            bar.jump_play_repeats = jump.findtext("playRepeats", "0") == "1"
