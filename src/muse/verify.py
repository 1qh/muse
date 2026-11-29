"""Check a finished song against its source decode, through MuseScore's own export of the final file."""

from __future__ import annotations

import itertools
import os
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction
from typing import TYPE_CHECKING

from muse import chordnames, launch, scorefile, toolpath
from muse.audio import TimedChord
from muse.musicxml import EXACT_OVER_NOTE
from muse.pdfcheck import title_problems
from muse.song import decode, song_of, sources

if TYPE_CHECKING:
    from muse.model import Bar, Score

BANNED = ["Copyright", "Contact", "Sáng tác", "Trình bày"]
PRIVATE_BANNED = "banned.txt"
PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
HALVES = 2


def midi(step: str, alter: int, octave: int) -> int:
    return 12 * (octave + 1) + PC[step] + alter


def text_of(node: ET.Element, tag: str) -> str:
    return node.findtext(tag) or ""


def alter_of(node: ET.Element, tag: str) -> int:
    return int(float(node.findtext(tag) or 0))


def bar_pitches(m: ET.Element) -> list[int]:
    got = []
    for n in m.findall("note"):
        pitch = n.find("pitch")
        if pitch is not None:
            got.append(midi(text_of(pitch, "step"), alter_of(pitch, "alter"), int(text_of(pitch, "octave"))))
    return sorted(got)


def bar_roots(m: ET.Element) -> list[tuple[int, int]]:
    got = []
    for h in m.findall("harmony"):
        r, b = h.find("root"), h.find("bass")
        if r is None:
            raise AssertionError
        root = (PC[text_of(r, "root-step")] + alter_of(r, "root-alter")) % 12
        got.append((root, -1 if b is None else (PC[text_of(b, "bass-step")] + alter_of(b, "bass-alter")) % 12))
    return sorted(got)


def stored_chord_names(final: pathlib.Path) -> list[str]:
    with zipfile.ZipFile(final) as z:
        text = z.read(next(n for n in z.namelist() if n.endswith(".mscx"))).decode()
    return sorted(re.findall(r"<Harmony>(?:(?!</Harmony>).)*?<name>(.*?)</name>", text, re.DOTALL))


def pdf_words_problems(pdf: pathlib.Path, title: str) -> list[str]:
    """Find credit, contact or stray text in a finished PDF, and check the title sits where it belongs.

    Returns:
        Every problem found; empty when the PDF is clean.

    """
    executable = toolpath.which("pdftotext")
    text = launch.checked([executable or "pdftotext", str(pdf), "-"], None).stdout.decode()
    problems = [f"banned text in {pdf.name}: {word}" for word in BANNED if word.lower() in text.lower()]
    names = (pathlib.Path(os.environ["MUSE_PRIVATE"]) / PRIVATE_BANNED).read_text(encoding="utf-8").split("\n")
    problems.extend(f"banned text in {pdf.name}: {word}" for word in names if word.strip() and word in text)
    if re.search(r"\d{9,}", text):
        problems.append(f"long digit run in {pdf.name}")
    return problems + title_problems(pdf, title)


def chord_beat_problems(src: pathlib.Path, path: pathlib.Path) -> list[str]:
    """Check saved chord order and beats against nearby written events in the source.

    Returns:
        Every bar whose chords sit off their beats.

    """
    score = decode(src)
    problems = []
    staff = next(iter(scorefile.read(path)))
    for bar, held in zip(score.bars, staff, strict=False):
        events = [
            event
            for voice in [*bar.voices, *bar.voices2]
            for event in voice
            if not event.bar_rest and not event.hidden and not event.grace
        ]
        want: list[Fraction | None] = []
        for chord in sorted(bar.chords, key=lambda chord: chord.x):
            if isinstance(chord, TimedChord):
                want.append(chord.onset)
                continue
            nearest = min(events, key=lambda event: abs(event.x - chord.x), default=None)
            want.append(nearest.onset if nearest is not None and abs(nearest.x - chord.x) <= EXACT_OVER_NOTE else None)
        if len(want) == 1 and not isinstance(bar.chords[0], TimedChord):
            lone = want[0]
            want = [lone if lone is not None and lone * HALVES >= bar.length else Fraction()]
        got = [onset for onset, *_ in held.chords]
        valid = len(got) == len(want) and all(Fraction() <= onset < bar.length for onset in got)
        valid = valid and all(left < right for left, right in itertools.pairwise(got))
        valid = valid and all(due is None or onset == due for onset, due in zip(got, want, strict=False))
        if not valid:
            due_on = [str(onset) if onset is not None else "in order" for onset in want]
            problems.append(f"bar {bar.number}: chords on {[str(x) for x in got]}, due on {due_on}")
    return problems


def tempo_text(final: pathlib.Path) -> str:
    """Read the number the score's tempo mark prints.

    Returns:
        The printed tempo number, or empty when the score has no tempo mark.

    """
    with zipfile.ZipFile(final) as z:
        name = next(n for n in z.namelist() if n.endswith(".mscx") and "/" not in n)
        found = re.search(r"<Tempo>.*?=\s*([\d.]+)\s*</text>", z.read(name).decode("utf-8"), re.DOTALL)
    return str(found[1]) if found is not None else ""


def expected_keys(score: Score, fifths: int) -> set[int]:
    """Collect the song's key and every key change it makes.

    Each is moved by the same fifths that take its first key to the given one.

    Returns:
        The moved keys, in fifths.

    """
    first = next((bar.key for bar in score.bars if bar.key is not None), fifths)
    return {fifths, *(bar.key - first + fifths for bar in score.bars if bar.key is not None)}


def same_keys(found: set[str], wanted: set[int]) -> bool:
    """Compare 2 key sets, counting enharmonic spellings as 1: a key and the key 12 fifths away sound alike.

    Returns:
        Whether both sets hold the same keys.

    """
    return {int(k) % 12 for k in found} == {k % 12 for k in wanted}


def _shape_problems(score: Score, root: ET.Element, final: pathlib.Path, fifths: int) -> list[str]:
    problems = []
    counts = [len(p.findall("measure")) for p in root.findall("part")]
    if any(c != len(score.bars) for c in counts):
        problems.append(f"bar count {counts} vs {len(score.bars)}")
    keys = {text for k in root.iter("fifths") if (text := k.text) is not None and text}
    if not same_keys(keys, expected_keys(score, fifths)):
        problems.append(f"key {keys}")
    tempo = next((b.tempo for b in score.bars if b.tempo), None)
    if tempo and tempo_text(final) != f"{tempo[1]:g}":
        problems.append(f"tempo prints {tempo_text(final)}, the sheet says {tempo[1]:g}")
    return problems


def _bar_chord_problems(m: ET.Element, bar: Bar, problems: list[str]) -> int:
    want_c = sorted(
        ((PC[c.root] + c.root_alter) % 12, -1 if c.bass is None or not c.bass else (PC[c.bass] + c.bass_alter) % 12)
        for c in bar.chords
    )
    got_c = bar_roots(m)
    if want_c != got_c:
        problems.append(f"bar {bar.number}: chords {got_c} expected {want_c}")
    return len(got_c)


def _content_problems(score: Score, parts: list[ET.Element], problems: list[str]) -> tuple[int, int]:
    notes = chords = 0
    for p_i, part in enumerate(parts):
        for m, bar in zip(part.findall("measure"), score.bars, strict=False):
            voices = bar.voices if p_i == 0 else bar.voices2
            want = sorted(midi(h.step, h.alter, h.octave) for v in voices for e in v for h in e.heads)
            got = bar_pitches(m)
            notes += len(got)
            if got != want:
                problems.append(f"bar {bar.number} part {p_i + 1}: pitches {got} expected {want}")
            if p_i == 0:
                chords += _bar_chord_problems(m, bar, problems)
    return notes, chords


def _duration_problems(score: Score, root: ET.Element, parts: list[ET.Element], problems: list[str]) -> None:
    div = int(next(root.iter("divisions")).text or 0)
    for m, bar in zip(parts[0].findall("measure"), score.bars, strict=False):
        totals: dict[str, int] = {}
        for n in m.findall("note"):
            if n.find("chord") is None and n.find("grace") is None and n.find("duration") is not None:
                v = n.findtext("voice") or "1"
                totals[v] = totals.get(v, 0) + int(text_of(n, "duration"))
        for v, t in totals.items():
            if Fraction(t, div) != bar.length:
                problems.append(f"bar {bar.number} voice {v}: {Fraction(t, div)} quarters vs {bar.length}")


def check(src: pathlib.Path, out: pathlib.Path, work: pathlib.Path) -> list[str]:
    """Check the latest score and its PDF, in the original tone, against the source decode.

    Returns:
        Every problem found; empty when the song matches its source.

    """
    score = decode(src)
    info = song_of(src, score)
    song, fifths = info.name, info.source_fifths
    final = out / info.score_file
    xml = work / f"{song}-final.musicxml"
    launch.mscore(["-o", str(xml), str(final)], 240, check=True)
    root = ET.parse(xml).getroot()
    parts = root.findall("part")
    problems = _shape_problems(score, root, final, fifths)
    notes, chords = _content_problems(score, parts, problems)
    _duration_problems(score, root, parts, problems)
    if stored_chord_names(final) != sorted(chordnames.stored(c.kind) for bar in score.bars for c in bar.chords if c.kind):
        problems.append("stored chord names differ from the source")
    sys.stdout.write(
        f"{song}: bars {len(score.bars)} notes {notes} chords {chords} corrections {len(score.corrections)}"
        f" flags {len(score.flags)} problems {len(problems)}" + "\n",
    )
    return problems


def main() -> None:
    launch.ignore_terminal_stops()
    launch.require_mscore()
    src_dir, out, work = map(pathlib.Path, sys.argv[1:4])
    total = 0
    for src in sources(src_dir):
        for p in check(src, out, work):
            sys.stdout.write("   " + p + "\n")
            total += 1
    sys.stdout.write(f"problems {total}" + "\n")
    raise SystemExit(1 if total else 0)


if __name__ == "__main__":
    main()
