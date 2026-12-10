"""Everything about a song that is derived rather than declared: decoder, key, target key, title."""

from __future__ import annotations

import copy
import dataclasses
import json
import operator
import os
import pathlib
import re
from fractions import Fraction

import pymupdf

from muse import audio, bravura, leland, orchestral, spelling, symbolfont, writerfile
from muse.audio import TimedChord
from muse.model import Orchestra, Score, UnknownEncodingError, is_jump
from muse.smufl import PRIVATE_USE

MAJOR = {
    "Cb": -7,
    "Gb": -6,
    "Db": -5,
    "Ab": -4,
    "Eb": -3,
    "Bb": -2,
    "F": -1,
    "C": 0,
    "G": 1,
    "D": 2,
    "A": 3,
    "E": 4,
    "B": 5,
    "F#": 6,
    "C#": 7,
}
MINOR = {
    "Ab": -7,
    "Eb": -6,
    "Bb": -5,
    "F": -4,
    "C": -3,
    "G": -2,
    "D": -1,
    "A": 0,
    "E": 1,
    "B": 2,
    "F#": 3,
    "C#": 4,
    "G#": 5,
    "D#": 6,
    "A#": 7,
}
PITCH = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
TARGETS = {True: (("Em", "E", 1), ("Am", "A", 0)), False: (("G", "G", 1), ("C", "C", 0))}
KEY = re.compile(r"([A-G][b#]?)(m?)")
OVERRIDES = "titles.json"
MUSIC_FONTS = ("Anastasia", "Bravura")
NAME_AND_KEY = 2


class SongRefusedError(ValueError):
    """A source whose name and contents disagree, or that names no usable key or title."""


@dataclasses.dataclass(frozen=True)
class Song:
    name: str
    source_key: str
    source_fifths: int
    tone: str
    fifths: int
    direction: str
    semis: int
    title: str
    orchestral: bool = False

    @property
    def score_file(self) -> str:
        return f"{self.name}/{self.name}-{self.source_key}.mscz"

    @property
    def original_pdf(self) -> str:
        return f"{self.name}/{self.name}-{self.source_key}.pdf"

    @property
    def tone_pdf(self) -> str:
        """The PDF in the favourite tone; the original itself when it already is that tone."""
        return f"{self.name}/{self.name}-{self.tone}.pdf"

    @property
    def piano_pdf(self) -> str:
        return f"{self.name}/{self.name}-{self.tone}-piano.pdf"

    def files(self) -> set[str]:
        """List exactly what the song's folder holds.

        Returns:
            The folder's file paths.

        """
        if self.orchestral:
            return {self.score_file, self.original_pdf}
        return {self.score_file, self.original_pdf, self.tone_pdf, self.piano_pdf}


WRITER_FILE = ".mscz"


def printed(path: pathlib.Path) -> pathlib.Path:
    """Find the PDF a song prints as: the source itself, or for a writer's own file the PDF beside it.

    Returns:
        The printed PDF.

    """
    return path.with_suffix(".pdf") if path.suffix == WRITER_FILE else path


PAST_EVENT = 8.0
CHORD_LETTER = 5.5
CROSSING = 2.0


def sources(folders: pathlib.Path) -> list[pathlib.Path]:
    """Find PDF and audio sources in folders joined by the path separator; a song name appears once.

    Returns:
        The source paths, sorted by name.

    Raises:
        SongRefusedError: a song name repeats across the folders.

    """
    found = sorted(
        (
            source
            for folder in str(folders).split(os.pathsep)
            for pattern in ("*.pdf", "*.audio", f"*{WRITER_FILE}")
            for source in pathlib.Path(folder).glob(pattern)
            if pattern != "*.audio" or source.is_dir()
        ),
        key=lambda p: p.name,
    )
    written = {source.with_suffix(".pdf") for source in found if source.suffix == WRITER_FILE}
    found = [source for source in found if source not in written]
    names = [pdf.stem.rsplit("-", 1)[0] for pdf in found]
    repeated = {name for name in names if names.count(name) > 1}
    if repeated:
        msg = f"song names repeat across folders: {sorted(repeated)}"
        raise SongRefusedError(msg)
    return found


def encoding(path: pathlib.Path) -> str:
    """Pick which decoder reads this PDF, judged by its fonts and music glyphs; an unknown one is refused by name.

    Returns:
        The decoder's name.

    Raises:
        UnknownEncodingError: no decoder knows the PDF's fonts or glyphs.

    """
    if path.suffix == ".audio":
        return "audio"
    if path.suffix == WRITER_FILE:
        return "writerfile"
    doc = pymupdf.open(path)
    fonts = sorted({font[3] for page in doc for font in page.get_fonts()})
    if "Leland" in {name.split("+")[-1] for name in fonts}:
        return "leland"
    if any(name.split("+")[-1].startswith("Bravura") for name in fonts):
        return "bravura"
    if any(name.split("+")[-1].startswith("Anastasia") for name in fonts):
        return "symbolfont"
    codes = {ord(c) for page in doc for c in page.get_text()}
    if {symbolfont.STAFF, 0xF026} <= codes:
        return "symbolfont"
    msg = f"{path.name}: unknown music encoding, fonts {fonts}"
    raise UnknownEncodingError(msg)


def settle_chord_bars(score: Score) -> Score:
    """Move each chord past every note and rest of its bar, whose name crosses the barline, to the next bar's first note.

    Returns:
        The same score, its chords settled.

    """
    for bar, following in zip(score.bars, score.bars[1:], strict=False):
        if following.new_system or following.new_page:
            continue
        events = [event.x for voice in bar.voices for event in voice if not event.bar_rest]
        for chord in list(bar.chords):
            name = (
                len(chord.root)
                + (1 if chord.root_alter else 0)
                + len(chord.kind)
                + (1 + len(chord.bass) if chord.bass is not None and chord.bass else 0)
            )
            taken = bool(following.chords) and min(c.x for c in following.chords) - following.left < PAST_EVENT
            if (
                events
                and max(events) < chord.x - PAST_EVENT
                and chord.x + name * CHORD_LETTER > bar.right + CROSSING
                and not taken
            ):
                bar.chords.remove(chord)
                following.chords.insert(0, chord)
    return score


def is_orchestral(path: pathlib.Path) -> bool:
    """Tell whether a source is a full score: the folder it sits in says so.

    Returns:
        Whether the source sits in the full-score folder.

    """
    return path.suffix != ".audio" and path.parent.name == orchestral.FOLDER


def orchestra_of(path: pathlib.Path) -> Orchestra:
    """Decode a full score's every part, its mode from the source's file name.

    Returns:
        The full score.

    Raises:
        SongRefusedError: the source is not in the full-score folder.

    """
    if not is_orchestral(path):
        msg = f"{path.name}: not in the {orchestral.FOLDER} folder, so not a full score"
        raise SongRefusedError(msg)
    found = orchestral.decode(path)
    key = KEY.fullmatch(path.stem.rsplit("-", 1)[-1])
    found.minor = None if key is None else key[2] == "m"
    return found


CORRECTIONS_FILE = "corrections.json"
UNPRINTED_SIGNS = frozenset({"coda", "fine"})


def _unprinted_sign(score: Score, entry: dict[str, object], where: str) -> None:
    bar = score.bars[int(str(entry["bar"])) - 1]
    sign = str(entry["sign"])
    if sign not in UNPRINTED_SIGNS:
        msg = f"{where}: the sign {sign!r} is none the model carries unprinted"
        raise SongRefusedError(msg)
    setattr(bar, sign, True)
    bar.unprinted.add(sign)


def _chord_onset(score: Score, entry: dict[str, object], where: str) -> None:
    bar = score.bars[int(str(entry["bar"])) - 1]
    index, onset = int(str(entry["index"])), Fraction(str(entry["onset"]))
    if not 0 <= index < len(bar.chords) or not 0 <= onset < bar.length:
        msg = f"{where}: chord {index} of {len(bar.chords)} to onset {onset} in a bar of {bar.length}"
        raise SongRefusedError(msg)
    chord = bar.chords[index]
    if not isinstance(chord, TimedChord):
        msg = f"{where}: chord {index} carries no onset to move"
        raise SongRefusedError(msg)
    chord.onset, chord.x = onset, float(onset) * writerfile.UNIT
    bar.chords.sort(key=lambda item: item.x)


def _jump_target(score: Score, entry: dict[str, object], where: str) -> None:
    number = int(str(entry["segno"]))
    if not 1 <= number <= len(score.bars) or not score.bars[number - 1].segno:
        msg = f"{where}: segno bar {number} holds no segno"
        raise SongRefusedError(msg)
    bar = score.bars[int(str(entry["bar"])) - 1]
    if not bar.dal_segno or bar.da_capo:
        msg = f"{where}: jump-target requires a D.S. jump"
        raise SongRefusedError(msg)
    target = score.bars[number - 1]
    occupied = {other.segno_label for other in score.bars if other.segno and other is not target}
    label = target.segno_label if target.segno_label.startswith(f"segno-bar-{number}") else f"segno-bar-{number}"
    while label in occupied:
        label += "-target"
    target.segno_label = bar.jump_to = label


def _text_run(score: Score, entry: dict[str, object], where: str) -> None:
    bar = score.bars[int(str(entry["bar"])) - 1]
    before, after = str(entry["before"]), str(entry["after"])
    found = [(text, index) for text in bar.texts for index, run in enumerate(text.runs) if run[0] == before]
    if len(found) != 1 or not after.strip():
        msg = f"{where}: text-run requires 1 match for {before!r}, found {len(found)}, and nonempty replacement"
        raise SongRefusedError(msg)
    text, index = found[0]
    _, bold, italic = text.runs[index]
    text.runs[index] = after, bold, italic


ROUTE_FLAGS = frozenset({"jump_play_repeats", "segno", "coda", "to_coda", "fine"})
ROUTE_LABELS = frozenset({"segno_label", "coda_label", "to_coda_label", "fine_label", "jump_to"})


def _route(score: Score, entry: dict[str, object], where: str) -> None:
    bar = score.bars[int(str(entry["bar"])) - 1]
    fields = entry.get("fields")
    if not isinstance(fields, dict) or not fields:
        msg = f"{where}: route requires nonempty fields"
        raise SongRefusedError(msg)
    for field, value in fields.items():
        if not (
            (field in ROUTE_FLAGS and isinstance(value, bool))
            or (field in ROUTE_LABELS and isinstance(value, str) and value.strip())
        ):
            msg = f"{where}: invalid route field {field!r}: {value!r}"
            raise SongRefusedError(msg)
    for field, value in fields.items():
        setattr(bar, field, value)


def _ending(score: Score, entry: dict[str, object], where: str) -> None:
    departure = score.bars[int(str(entry["bar"])) - 1]
    exit_bar, cadence = int(str(entry["exit"])), int(str(entry["cadence"]))
    if not departure.dal_segno or not 1 <= exit_bar <= len(score.bars) or not 1 <= cadence <= len(score.bars):
        msg = f"{where}: ending requires a D.S. departure, an exit and a cadence within the score"
        raise SongRefusedError(msg)
    label = f"ending-{len(score.bars) + 1}"
    occupied = {
        getattr(bar, f"{sign}_label")
        for bar in score.bars
        for sign in ("segno", "coda", "to_coda", "fine")
        if getattr(bar, sign)
    }
    if collision := occupied & {label, f"{label}-exit"}:
        msg = f"{where}: ending label {sorted(collision)!r} already exists"
        raise SongRefusedError(msg)
    final = copy.deepcopy(score.bars[cadence - 1])
    final.number = len(score.bars) + 1
    for field in ("repeat_start", "repeat_end", "segno", "to_coda", "fine", "dal_segno", "da_capo", "volta_stop"):
        setattr(final, field, False)
    final.volta = None
    final.unprinted = {"coda"}
    final.coda, final.coda_label = True, label
    final.final, final.new_system, final.source_line = True, False, False
    score.bars[-1].final = False
    score.bars[exit_bar - 1].to_coda = True
    score.bars[exit_bar - 1].to_coda_label = f"{label}-exit"
    departure.jump_until, departure.jump_continue = f"{label}-exit", label
    score.bars.append(final)


CORRECTIONS = {
    "sign": _unprinted_sign,
    "chord-onset": _chord_onset,
    "jump-target": _jump_target,
    "text-run": _text_run,
    "route": _route,
    "ending": _ending,
}


def apply_corrections(path: pathlib.Path, score: Score) -> None:
    """Correct the writer's slips listed in the source folder's corrections file, each by its kind.

    Raises:
        SongRefusedError: an entry names a bar the score lacks or a kind no correction carries.

    """
    listed = path.parent / CORRECTIONS_FILE
    if not listed.exists():
        return
    for entry in json.loads(listed.read_text(encoding="utf-8")).get(path.stem, []):
        number, kind = int(entry["bar"]), str(entry["kind"])
        where = f"{listed}: {path.stem} bar {number}"
        if kind not in CORRECTIONS or not 1 <= number <= len(score.bars):
            msg = f"{where}: a {kind!r} correction, of {len(score.bars)} bars"
            raise SongRefusedError(msg)
        CORRECTIONS[kind](score, entry, where)


def settle_jump_ends(score: Score) -> None:
    """Give a jump with no printed end the end its score's signs imply: the coda when a To Coda exists, else Fine."""
    to_coda = any(bar.to_coda for bar in score.bars)
    fine = any(bar.fine for bar in score.bars)
    for bar in score.bars:
        if is_jump(bar) and bar.jump_until is None:
            bar.jump_until = "coda" if to_coda else "fine" if fine else None


def decode(path: pathlib.Path) -> Score:
    if is_orchestral(path):
        msg = f"{path.name}: a full score is read by orchestra_of, never as a lead sheet"
        raise SongRefusedError(msg)
    decoders = {"bravura": bravura.decode, "leland": leland.decode, "symbolfont": symbolfont.decode}
    decoder = encoding(path)
    if decoder == "audio":
        score = audio.decode(path)
    elif decoder == "writerfile":
        score = writerfile.decode(path)
    else:
        score = settle_chord_bars(decoders[decoder](str(path)))
    found = KEY.fullmatch(path.stem.rsplit("-", 1)[-1])
    score.minor = None if found is None else found[2] == "m"
    for bar in score.bars:
        bar.source_line = bar.new_system
    apply_corrections(path, score)
    settle_jump_ends(score)
    spelling.normalize(score)
    return score


def target_of(root: str, *, minor: bool) -> tuple[str, int, str, int]:
    """Find the nearest target key by semitones.

    Returns:
        The target's name, fifths, direction and signed semitones.

    """
    pitch = PITCH[root[0]] + {"": 0, "b": -1, "#": 1}[root[1:]]
    options = []
    for name, target_root, fifths in TARGETS[minor]:
        semis = (PITCH[target_root] - pitch + 6) % 12 - 6
        options.append((abs(semis), name, fifths, semis))
    _, name, fifths, semis = min(options)
    return name, fifths, "up" if semis > 0 else "down" if semis < 0 else "", semis


def title_of(path: pathlib.Path) -> str:
    """Read the largest text on page 1, title-cased when the sheet prints it in capitals.

    Returns:
        The title.

    Raises:
        SongRefusedError: page 1 carries no title text.

    """
    if path.suffix == ".audio":
        msg = f"{path.name}: audio title must be supplied in {OVERRIDES}"
        raise SongRefusedError(msg)
    spans = []
    for block in pymupdf.open(printed(path))[0].get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            for span in line["spans"]:
                name = span["font"].split("+")[-1]
                has_letter = any(c.isalpha() and ord(c) < PRIVATE_USE.start for c in span["text"])
                if has_letter and not name.startswith(MUSIC_FONTS):
                    spans.append((span["size"], span["text"].strip()))
    if not spans:
        msg = f"{path.name}: no title text; add it to {OVERRIDES}"
        raise SongRefusedError(msg)
    text = max(spans, key=operator.itemgetter(0))[1]
    return str(text.title() if text.isupper() else text)


def song_of(path: pathlib.Path, score: Score | None = None) -> Song:
    parts = path.stem.rsplit("-", 1)
    found = KEY.fullmatch(parts[-1]) if len(parts) == NAME_AND_KEY else None
    if not found:
        msg = f"{path.name}: name must end in -<key>, such as Name-Cm"
        raise SongRefusedError(msg)
    root, minor = found[1], found[2] == "m"
    table = MINOR if minor else MAJOR
    if root not in table:
        msg = f"{path.name}: {parts[-1]} is not a usable key"
        raise SongRefusedError(msg)
    full = is_orchestral(path)
    if full:
        concert_key_problem(path, orchestra_of(path), table[root], parts[-1])
    else:
        _printed_key_problem(path, score, table[root], parts[-1])
    tone, fifths, direction, semis = target_of(root, minor=minor)
    overrides_path = path.parent / OVERRIDES
    overrides = json.loads(overrides_path.read_text(encoding="utf-8")) if overrides_path.exists() else {}
    title = str(overrides.get(parts[0]) or title_of(path))
    return Song(parts[0], parts[-1], table[root], tone, fifths, direction, semis, title, full)


def _printed_key_problem(path: pathlib.Path, score: Score | None, fifths: int, named: str) -> None:
    decoded = score or decode(path)
    printed = decoded.bars[0].key if decoded.bars else None
    if printed != fifths:
        msg = f"{path.name}: name says {named} ({fifths} fifths), the sheet prints {printed} fifths"
        raise SongRefusedError(
            msg,
        )


def concert_key_problem(path: pathlib.Path, score: Orchestra, fifths: int, named: str) -> None:
    """Refuse a full score whose parts disagree with the concert key its name states.

    Each part sounding as written prints that key, or no key at all as timpani do,
    and each transposing part prints it moved by its transposition.

    Raises:
        SongRefusedError: a part prints another key, or no part prints the named one.

    """
    wrong = [
        f"{part.name} {part.key}"
        for part in score.parts
        if part.key != orchestral.written_key(fifths, part.transposition)
        and not (part.transposition is None and part.key == 0)
    ]
    if wrong or not any(part.transposition is None and part.key == fifths for part in score.parts):
        msg = f"{path.name}: name says {named} ({fifths} fifths), parts print {wrong or 'no such key'}"
        raise SongRefusedError(msg)
