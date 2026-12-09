"""Compare MuseScore's unrolled playing order with the order the source's signs imply.

usage: python -m muse.navigate <sources> <sheets> <work>
"""

from __future__ import annotations

import dataclasses
import pathlib
import sys
import xml.etree.ElementTree as ET
from typing import TYPE_CHECKING

from muse import launch
from muse.model import all_voices
from muse.song import decode, song_of, sources
from muse.verify import midi

if TYPE_CHECKING:
    from muse.model import Bar, Score

WALK_STEP_LIMIT = 5000


@dataclasses.dataclass
class JumpPass:
    """The active jump's end, continuation, repeat policy and departure bar."""

    ending: str | None = None
    continuation: str | None = None
    play_repeats: bool = False
    departure: int | None = None

    @property
    def skip_repeats(self) -> bool:
        return self.ending is not None and not self.play_repeats

    def take(self, bar: Bar, passed: set[int]) -> None:
        self.departure = bar.number
        self.ending = bar.jump_until or "any"
        self.continuation = bar.jump_continue
        self.play_repeats = bar.jump_play_repeats
        if self.play_repeats:
            passed.clear()

    def finish(self) -> None:
        self.ending = None
        self.play_repeats = False

    def release(self, bar: Bar) -> None:
        if bar.number == self.departure and self.ending in {"end", "any"}:
            self.finish()

    def coda_at(self, bar: Bar, codas: dict[str, int]) -> int | None:
        if bar.to_coda and self.ending in {bar.to_coda_label, "any"}:
            return codas.get(self.continuation if self.continuation is not None else "codab")
        return None


def jump_target(bar: Bar, segnos: dict[str, list[int]]) -> int | None:
    """Find where a bar's jump lands: bar 1 for D.C., its labelled segno for D.S.

    Returns:
        The target bar number, or None for a bar with no jump.

    """
    if bar.da_capo:
        return 1
    if bar.dal_segno:
        candidates = segnos.get(bar.jump_to, [])
        return next((number for number in reversed(candidates) if number <= bar.number), None)
    return None


def segno_targets(bars: list[Bar]) -> dict[str, list[int]]:
    """Index every segno by label without discarding duplicate destinations.

    Returns:
        The bar numbers under each label, in score order.

    """
    segnos: dict[str, list[int]] = {}
    for bar in bars:
        if bar.segno:
            segnos.setdefault(bar.segno_label, []).append(bar.number)
    return segnos


def expected_order(score: Score) -> list[int]:
    """Walk bar numbers by labelled signs and each jump's repeat setting.

    Returns:
        The bar numbers in playing order.

    Raises:
        RuntimeError: the walk never reaches the last bar.

    """
    bars = score.bars
    by_number: dict[int, Bar] = {b.number: b for b in bars}
    order: list[int] = []
    i = 1
    repeat_from = 1
    passed: set[int] = set()
    state = JumpPass()
    taken: set[int] = set()
    codas = {b.coda_label: b.number for b in reversed(bars) if b.coda}
    segnos = segno_targets(bars)
    guard = 0
    while i <= len(bars):
        guard += 1
        if guard > WALK_STEP_LIMIT:
            msg = "no end to the walk"
            raise RuntimeError(msg)
        bar = by_number[i]
        if bar.repeat_start:
            repeat_from = i
        if bar.volta == "1" and (state.skip_repeats or repeat_from in passed):
            while not by_number[i].repeat_end:
                i += 1
            i += 1
            continue
        order.append(i)
        if bar.fine and state.ending in {bar.fine_label, "any"}:
            return order
        coda = state.coda_at(bar, codas)
        if coda is not None:
            i = coda
            state.finish()
            continue
        state.release(bar)
        if bar.repeat_end and not state.skip_repeats and repeat_from not in passed:
            passed.add(repeat_from)
            i = repeat_from
            continue
        target = jump_target(bar, segnos)
        if target is not None and i not in taken:
            taken.add(i)
            state.take(bar, passed)
            i = target
            continue
        i += 1
    return order


def signature(bar: Bar, semis: int) -> list[int]:
    return sorted(midi(h.step, h.alter, h.octave) + semis for v in all_voices(bar) for e in v for h in e.heads)


def check(src: pathlib.Path, out: pathlib.Path, work: pathlib.Path) -> tuple[int, int, list[str]]:
    score = decode(src)
    info = song_of(src, score)
    song, semis = info.name, 0
    final = out / info.score_file
    mscx = work / f"{song}-unrolled.mscx"
    launch.mscore(["--unroll-repeats", "-o", str(mscx), str(final)], 240, check=True)
    root = ET.parse(mscx).getroot()
    staves = [st for st in root.iter("Staff") if st.find("Measure") is not None]
    played: list[list[int]] = [
        sorted(int(p.text or 0) for m in row for n in m.iter("Note") for p in n.findall("pitch"))
        for row in zip(*(st.findall("Measure") for st in staves), strict=False)
    ]
    by_number = {b.number: b for b in score.bars}
    order = expected_order(score)
    problems = []
    if len(order) != len(played):
        problems.append(f"played {len(played)} bars, signs imply {len(order)}")
    for pos, (number, got) in enumerate(zip(order, played, strict=False)):
        if signature(by_number[number], semis) != got:
            problems.append(f"position {pos + 1}: signs imply bar {number}, played content differs")
            break
    return len(order), len(played), problems


def main() -> None:
    launch.ignore_terminal_stops()
    launch.require_mscore()
    args = launch.arguments(3, "python -m muse.navigate <sources> <sheets> <work>", 3)
    src_dir, out, work = map(pathlib.Path, args[:3])
    bad = 0
    for src in sources(src_dir):
        implied, played, problems = check(src, out, work)
        sys.stdout.write(f"{src.stem}: implied {implied} played {played} problems {len(problems)}\n")
        for p in problems:
            sys.stdout.write("   " + p + "\n")
        bad += len(problems)
    raise SystemExit(1 if bad else 0)


if __name__ == "__main__":
    main()
