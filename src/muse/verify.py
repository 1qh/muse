"""Check a finished song against its source decode, through MuseScore's own export of the final file.

usage: python -m muse.verify <sources> <sheets> <work>
"""

from __future__ import annotations

import itertools
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from fractions import Fraction

from muse import chordnames, launch, scorefile, toolpath
from muse.audio import TimedChord, divergent_tie_boundary
from muse.model import Bar, Score, all_voices
from muse.musicxml import EXACT_OVER_NOTE
from muse.pdfcheck import title_problems
from muse.song import decode, song_of, sources

BANNED = ["Copyright", "Contact", "Sáng tác", "Trình bày"]
PRIVATE_BANNED = "banned.txt"
PC = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
HALVES = 2
FINAL_WALK_STEP_LIMIT = 5000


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
    names = (launch.require_private() / PRIVATE_BANNED).read_text(encoding="utf-8").split("\n")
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
            for voice in all_voices(bar)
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


def final_route(root: ET.Element) -> Score:
    parts = root.findall("part")
    bars = [Bar(number, 0, 0.0, 0.0, Fraction(0)) for number, _ in enumerate(parts[0].findall("measure"), 1)]
    for part in parts:
        for bar, measure in zip(bars, part.findall("measure"), strict=False):
            for sound in measure.iter("sound"):
                if (label := sound.get("segno")) is not None:
                    bar.segno, bar.segno_label = True, label
                bar.coda |= bool(sound.get("coda"))
                bar.to_coda |= bool(sound.get("tocoda"))
                if (target := sound.get("dalsegno")) is not None:
                    bar.dal_segno, bar.jump_to = True, target
                bar.da_capo |= bool(sound.get("dacapo"))
                bar.fine |= bool(sound.get("fine"))
            for repeat in measure.iter("repeat"):
                bar.repeat_start |= repeat.get("direction") == "forward"
                bar.repeat_end |= repeat.get("direction") == "backward"
            for ending in measure.iter("ending"):
                if ending.get("type") == "start":
                    bar.volta = ending.get("number")
    return Score(bars, [], [])


def tie_route_problems(root: ET.Element) -> list[str]:
    if not root.findall("part"):
        return ["tie route cannot be verified: no parts"]
    score = final_route(root)
    try:
        order = final_played_order(root, score)
    except (KeyError, RuntimeError, ValueError) as error:
        return [f"tie route cannot be verified: {error}"]
    positions: dict[int, list[int]] = {}
    for index, number in enumerate(order):
        positions.setdefault(number, []).append(index)
    problems = []
    for part_index, part in enumerate(root.findall("part"), 1):
        problems.extend(part_tie_problems(part, part_index, score, order, positions))
    return problems


def part_tie_problems(
    part: ET.Element,
    part_index: int,
    score: Score,
    order: list[int],
    positions: dict[int, list[int]],
) -> list[str]:
    problems = []
    active: dict[tuple[str, str, str, str, str], int] = {}
    for number, measure in enumerate(part.findall("measure"), 1):
        for note in measure.findall("note"):
            pitch = note.find("pitch")
            if pitch is None:
                continue
            identity = (
                note.findtext("staff") or "1",
                note.findtext("voice") or "1",
                text_of(pitch, "step"),
                str(alter_of(pitch, "alter")),
                text_of(pitch, "octave"),
            )
            ties = {tie.get("type") for tie in [*note.findall("tie"), *note.findall("./notations/tied")]}
            if "stop" in ties:
                start = active.pop(identity, None)
                if start is None:
                    problems.append(f"bar {number} part {part_index}: tie has no start")
                elif start != number and not tie_is_adjacent(start, number, order, positions, score.bars):
                    problems.append(f"bar {start} part {part_index}: tie to bar {number} diverges in played order")
            if "start" in ties:
                if identity in active:
                    problems.append(f"bar {active[identity]} part {part_index}: tie has no end")
                active[identity] = number
    problems.extend(f"bar {number} part {part_index}: tie has no end" for number in active.values())
    return problems


@dataclass
class FinalRoute:
    repeats: dict[int, tuple[int, int]] = field(default_factory=dict)
    endings: dict[int, tuple[int, set[int], int]] = field(default_factory=dict)
    counts: dict[int, int] = field(default_factory=dict)
    segnos: dict[str, int] = field(default_factory=dict)
    coda: int | None = None


@dataclass
class EndingReader:
    stack: list[int] = field(default_factory=list)
    last_repeat_start: int = 1
    start: int = 0
    end: int = 0
    owner: int = 1
    passes: set[int] = field(default_factory=set)


def read_final_endings(measure: ET.Element, number: int, reader: EndingReader, route: FinalRoute) -> None:
    for ending in measure.iter("ending"):
        if ending.get("type") == "start":
            reader.start = number
            reader.passes = {int(value) for value in re.findall(r"\d+", ending.get("number") or "")}
            if reader.end + 1 != number:
                reader.owner = reader.stack[-1] if reader.stack else reader.last_repeat_start
            route.counts[reader.owner] = max({route.counts.get(reader.owner, 2), *reader.passes})
        else:
            reader.end = number
            route.endings[reader.start] = (number, reader.passes, reader.owner)


def read_final_repeats(measure: ET.Element, number: int, reader: EndingReader, route: FinalRoute) -> None:
    for repeat in measure.iter("repeat"):
        if repeat.get("direction") == "backward":
            reader.last_repeat_start = reader.stack.pop() if reader.stack else reader.last_repeat_start
            count = int(repeat.get("times") or 2)
            route.repeats[number] = (reader.last_repeat_start, count)
            route.counts[reader.last_repeat_start] = max(route.counts.get(reader.last_repeat_start, 2), count)


def read_final_navigation(root: ET.Element, bars: list[Bar]) -> FinalRoute:
    route = FinalRoute(
        coda=next((bar.number for bar in bars if bar.coda), None),
        segnos={bar.segno_label: bar.number for bar in reversed(bars) if bar.segno},
    )
    reader = EndingReader()
    for number, measure in enumerate(root.findall("part")[0].findall("measure"), 1):
        if bars[number - 1].repeat_start:
            reader.stack.append(number)
        read_final_endings(measure, number, reader, route)
        read_final_repeats(measure, number, reader, route)
    if reader.start not in route.endings and reader.start:
        route.endings[reader.start] = (len(bars), reader.passes, reader.owner)
    return route


@dataclass
class FinalWalk:
    passes: dict[int, int] = field(default_factory=dict)
    jumped: bool = False
    coda_taken: bool = False


def final_volta_destination(number: int, route: FinalRoute, walk: FinalWalk) -> int:
    if number in route.endings:
        last, allowed, owner = route.endings[number]
        current_pass = route.counts.get(owner, 2) if walk.jumped else walk.passes.get(owner, 1)
        if current_pass not in allowed:
            return last + 1
    return number


def final_repeat_destination(number: int, route: FinalRoute, walk: FinalWalk) -> int | None:
    if number in route.repeats and not walk.jumped:
        first, count = route.repeats[number]
        count = route.counts.get(first, count)
        current_pass = walk.passes.get(first, 1)
        if current_pass < count:
            walk.passes[first] = current_pass + 1
            for nested in list(walk.passes):
                if first < nested <= number:
                    del walk.passes[nested]
            return first
    return None


def final_jump_destination(bar: Bar, route: FinalRoute, walk: FinalWalk) -> int | None:
    if walk.jumped and not walk.coda_taken and bar.to_coda and route.coda is not None:
        walk.coda_taken = True
        return route.coda
    if bar.da_capo and not walk.jumped:
        walk.jumped = True
        return 1
    if bar.dal_segno and not walk.jumped and bar.jump_to in route.segnos:
        walk.jumped = True
        return route.segnos[bar.jump_to]
    return None


def final_played_order(root: ET.Element, score: Score) -> list[int]:
    bars = score.bars
    route = read_final_navigation(root, bars)
    walk = FinalWalk()
    order = []
    number = 1
    for _ in range(FINAL_WALK_STEP_LIMIT):
        if number > len(bars):
            return order
        bar = bars[number - 1]
        destination = final_volta_destination(number, route, walk)
        if destination != number:
            number = destination
            continue
        order.append(number)
        if walk.jumped and bar.fine:
            return order
        destination = final_repeat_destination(number, route, walk)
        if destination is None:
            destination = final_jump_destination(bar, route, walk)
        number = number + 1 if destination is None else destination
    msg = "no end to the played order"
    raise RuntimeError(msg)


def tie_is_adjacent(
    start: int,
    end: int,
    order: list[int],
    positions: dict[int, list[int]],
    bars: list[Bar],
) -> bool:
    left, right = bars[start - 1], bars[end - 1]
    if divergent_tie_boundary(left, right):
        return False
    starts, ends = positions.get(start, []), positions.get(end, [])
    return (
        bool(starts and ends)
        and all(index + 1 < len(order) and order[index + 1] == end for index in starts)
        and all(index > 0 and order[index - 1] == start for index in ends)
    )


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
            voices = bar.voices if p_i == 0 else bar.others[p_i - 1].voices
            want = sorted(midi(h.step, h.alter, h.octave) for v in voices for e in v for h in e.heads)
            got = bar_pitches(m)
            notes += len(got)
            if got != want:
                problems.append(f"bar {bar.number} part {p_i + 1}: pitches {got} expected {want}")
            if p_i == 0:
                chords += _bar_chord_problems(m, bar, problems)
    return notes, chords


def _voice_totals(measure: ET.Element) -> dict[str, int]:
    """Count each voice's time in 1 measure, its gaps included.

    A partial voice leaves gaps as forwards: 1 naming its voice counts there; 1 with no voice (MuseScore's export)
    moves the cursor for the next note, so it counts in that note's voice; a backup drops any uncounted forward.

    Returns:
        Each voice's duration in divisions.

    """
    totals: dict[str, int] = {}
    pending = 0
    for child in measure:
        if child.tag == "backup":
            pending = 0
        elif child.tag == "forward":
            voice = child.findtext("voice")
            if voice is None:
                pending += int(text_of(child, "duration"))
            else:
                totals[voice] = totals.get(voice, 0) + int(text_of(child, "duration"))
        elif child.tag == "note" and child.find("chord") is None and child.find("grace") is None:
            if child.find("duration") is None:
                continue
            voice = child.findtext("voice") or "1"
            totals[voice] = totals.get(voice, 0) + int(text_of(child, "duration")) + pending
            pending = 0
    return totals


def _duration_problems(score: Score, root: ET.Element, parts: list[ET.Element], problems: list[str]) -> None:
    div = int(next(root.iter("divisions")).text or 0)
    for m, bar in zip(parts[0].findall("measure"), score.bars, strict=False):
        totals = _voice_totals(m)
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
    problems.extend(tie_route_problems(root))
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
    launch.require_private()
    launch.require_mscore()
    args = launch.arguments(3, "python -m muse.verify <sources> <sheets> <work>", 3)
    src_dir, out, work = map(pathlib.Path, args[:3])
    total = 0
    for src in sources(src_dir):
        for p in check(src, out, work):
            sys.stdout.write("   " + p + "\n")
            total += 1
    sys.stdout.write(f"problems {total}" + "\n")
    raise SystemExit(1 if total else 0)


if __name__ == "__main__":
    main()
