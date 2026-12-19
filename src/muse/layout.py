"""Calculated layout: measure a sheet's natural bar widths once and plan its lines in code.

The plan is rendered, and only what measurement shows off is corrected.
"""

from __future__ import annotations

import concurrent.futures
import copy
import functools
import hashlib
import itertools
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal, TypedDict

from muse import chordseat, launch, mode, pdfcheck, pdftext, piano, port
from muse.render import BATCHER
from muse.song import decode, song_of


class Candidate(TypedDict):
    size: float
    held: bool
    share: float
    fill: float
    good: bool
    lines: int
    lone: bool


if TYPE_CHECKING:
    from collections.abc import Callable
    from typing import Unpack

    from muse.model import Score
    from muse.song import Song


class SourceOptions(TypedDict, total=False):
    source: tuple[Score, Song] | None


LINE_SHARE = 0.93
WIDE_PAGE = 200.0
STALL_ROUNDS = 6
BALANCE_ROUNDS = 3
IMPORT_SIZE = 1.5
OVERFLOW_BREAKS = 1000
SHORT_COST = 0.15
SHORT_LINE_BAR_COUNT = 2
GROW = 1.06
GAP_REACH = 20.0
GAP_STEP = 2.0
GROW_STEPS = 40
EXTENSION = pathlib.Path(__file__).parent / "extension"
EXTENSION_URI = "extension://muse/seat"
EXTENSION_FOLDER = "museseat"
INSTALL_LOCK = threading.Lock()
EXTENSION_SECONDS = 300
TRACE_VARIABLE = "MUSE_LAYOUT_TRACE"


def extensions_root() -> pathlib.Path:
    """Where MuseScore reads user extensions; MUSE_EXTENSIONS overrides it.

    Returns:
        The extensions folder.

    """
    given = os.environ.get("MUSE_EXTENSIONS")
    return pathlib.Path(given) if given is not None and len(given) > 0 else launch.APP_DATA / "extensions"


def install_extension() -> str:
    """Install the pipeline's own extension under a name carrying a digest of its bytes.

    2 versions never share 1 copy.

    Returns:
        The address to run the installed extension by.

    """
    script = (EXTENSION / "main.js").read_bytes()
    digest = hashlib.sha256(script + (EXTENSION / "manifest.json").read_bytes()).hexdigest()[:12]
    uri = f"{EXTENSION_URI}-{digest}"
    home = extensions_root() / f"{EXTENSION_FOLDER}-{digest}"
    with INSTALL_LOCK:
        if (home / "manifest.json").exists():
            return uri
        manifest = json.loads((EXTENSION / "manifest.json").read_text(encoding="utf-8"))
        manifest["uri"] = uri
        fresh = home.with_name(f"{home.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        shutil.rmtree(fresh, ignore_errors=True)
        fresh.mkdir(parents=True)
        (fresh / "main.js").write_bytes(script)
        (fresh / "manifest.json").write_text(json.dumps(manifest, indent=4), encoding="utf-8")
        try:
            fresh.rename(home)
        except OSError as error:
            launch.require_disk(error, home)
            shutil.rmtree(fresh, ignore_errors=True)
        launch.note_installed(uri)
        shutil.rmtree(extensions_root() / EXTENSION_FOLDER, ignore_errors=True)
    return uri


def run_extension(source: pathlib.Path, target: pathlib.Path) -> None:
    """1 MuseScore launch: open the score, seat its chords by measuring its own layout, save it.

    Raises:
        DoesNotFitError: when the launch fails or writes no target.

    """
    uri = install_extension()
    if target != source:
        target.unlink(missing_ok=True)
    written = target.stat().st_mtime_ns if target.exists() else None
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".json", delete=False) as handle:
        json.dump([{"in": str(source), "out": str(target)}], handle)
        job = pathlib.Path(handle.name)
    try:
        note = launch.served(job, EXTENSION_SECONDS, extension=uri)
    finally:
        job.unlink(missing_ok=True)
    if note or not target.exists() or target.stat().st_mtime_ns == written:
        msg = f"{source.name}: the seating extension failed: {note[-300:]}"
        raise port.DoesNotFitError(msg)
    _save_leading(target)


def _save_leading(score_path: pathlib.Path) -> None:
    """Save leading space on harmony segments without a chord or rest."""
    _, text = chordseat.score_text(score_path)
    found = re.search(r'<metaTag name="museLeadingSpace">([^<]*)</metaTag>', text)
    if found is None:
        return
    spaces = iter(json.loads(found.group(1)))

    def change(name: str, text: str) -> str:
        if not name.endswith(".mscx"):
            return text

        def harmony(match: re.Match[str]) -> str:
            space = float(next(spaces))
            return match.group(0) + (f"<Segment><leadingSpace>{space}</leadingSpace></Segment>" if space else "")

        return re.sub(r"<Harmony>.*?</Harmony>", harmony, text, flags=re.DOTALL)

    rewrite(score_path, change)


POINTS_PER_MM = 72 / 25.4
CLEAR_SPACES = port.CHORD_GAP * port.CHORD_SIZE_PER_SPACE / POINTS_PER_MM


def set_tags(score_path: pathlib.Path, tags: dict[str, str]) -> None:
    """Write score tags the extension reads, replacing any earlier value of each."""

    def change(name: str, text: str) -> str:
        if not name.endswith(".mscx"):
            return text
        for key, value in tags.items():
            text = re.sub(rf'\s*<metaTag name="{key}">[^<]*</metaTag>', "", text)
            text = text.replace("<Score>", f'<Score>\n    <metaTag name="{key}">{value}</metaTag>', 1)
        return text

    rewrite(score_path, change)


def read_tag(score_path: pathlib.Path, key: str) -> str:
    """Read a score tag's value; DoesNotFitError when the extension never wrote it.

    Returns:
        The tag's value.

    Raises:
        DoesNotFitError: when the extension never wrote the tag.

    """
    _, text = chordseat.score_text(score_path)
    found = re.search(rf'<metaTag name="{key}">([^<]*)</metaTag>', text)
    if found is None:
        msg = f"{score_path.name}: the extension wrote no {key}"
        raise port.DoesNotFitError(msg)
    return str(found.group(1))


@dataclass
class Sheet:
    """1 sheet of a song at 1 size: its score with line and page breaks, and where it renders."""

    src: pathlib.Path
    work: pathlib.Path
    variant: str
    size: float
    distance: float = port.BASE_DISTANCE
    source: tuple[Score, Song] | None = None
    score: Score = field(init=False)
    title: str = field(init=False)
    options: port.TransposeOptions | None = field(init=False)
    style: pathlib.Path = field(init=False)
    import_style: pathlib.Path = field(init=False)
    name: str = field(init=False)
    shares: list[float] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        if self.source is None:
            self.score = decode(self.src)
            info = song_of(self.src, self.score)
        else:
            self.score = copy.deepcopy(self.source[0])
            info = self.source[1]
        if self.variant == port.PIANO:
            piano.reduce(self.score)
        port.lift_idle_cues(self.score)
        self.title = info.title
        self.options = None if self.variant == port.ORIGINAL else port.transpose_options(info)
        self.name = f"{info.name}-{self.variant}"
        self.style = port.styled(
            self.work,
            f"{self.name}-{self.size:g}.mss",
            info.title,
            port.Sizing(self.size, self.distance),
        )
        self.import_style = port.styled(
            self.work,
            f"{self.name}-import.mss",
            info.title,
            port.Sizing(IMPORT_SIZE, self.distance),
        )

    def path(self, label: str) -> pathlib.Path:
        return self.work / f"{self.name}-{self.size:g}-{label}.mscz"

    def imported(self) -> pathlib.Path:
        return port.imported(self.score, self.work, self.name, self.import_style, clear=False)

    def starts(self) -> list[int]:
        """1-based bars that open a line.

        Returns:
            The bar numbers that open a line.

        """
        return [1] + [bar.number for bar in self.score.bars[1:] if bar.new_system]

    def set_lines(self, starts: set[int]) -> None:
        for bar in self.score.bars:
            bar.new_system = bar.number in starts and bar.number != 1
            bar.new_page = False


def rewrite(path: pathlib.Path, change: Callable[[str, str], str]) -> None:
    """Apply a text change to every score and style part of an .mscz."""
    with zipfile.ZipFile(path) as old:
        items = {name: old.read(name) for name in old.namelist()}
    for name, data in items.items():
        if name.endswith((".mss", ".mscx")):
            items[name] = change(name, data.decode("utf-8")).encode("utf-8")
    fresh = path.with_name(path.stem + "-rewrite.mscz")
    with zipfile.ZipFile(fresh, "w", zipfile.ZIP_DEFLATED) as new:
        for name, data in items.items():
            new.writestr(name, data)
    fresh.replace(path)


def unjustified(name: str, text: str) -> str:
    """Make the page so wide and the last line so unjustified that every bar prints at its natural width.

    Returns:
        The changed text.

    """
    del name
    text = re.sub(r"<pageWidth>[^<]*</pageWidth>", f"<pageWidth>{WIDE_PAGE}</pageWidth>", text)
    text = re.sub(
        r"<pagePrintableWidth>[^<]*</pagePrintableWidth>",
        f"<pagePrintableWidth>{WIDE_PAGE - 0.5}</pagePrintableWidth>",
        text,
    )
    text = re.sub(r"<lastSystemFillLimit>[^<]*</lastSystemFillLimit>", "", text)
    return (
        text.replace("</Style>", "<lastSystemFillLimit>1</lastSystemFillLimit></Style>", 1) if "</Style>" in text else text
    )


def placed(name: str, text: str) -> str:
    """Every chord symbol placed by code alone, so it never sets a bar's width or gets moved.

    Returns:
        The changed text.

    """
    if not name.endswith(".mscx"):
        return text
    return re.sub(r"<Harmony>(?!<autoplace>)", "<Harmony><autoplace>0</autoplace>", text)


def boxes(mpos: pathlib.Path) -> list[dict[str, float]]:
    return [
        {key: float(element.get(key) or 0) for key in ("x", "y", "sx", "page")}
        for element in ET.parse(mpos).getroot().iter("element")
    ]


MEASUREMENT_KEEP = 64
MEASUREMENT_LOCK = threading.Lock()


@dataclass(frozen=True)
class Measurement:
    """Immutable results of measuring the prepared scores."""

    widths: tuple[float, ...]
    shares: tuple[float, ...]
    room: float


MEASUREMENTS: OrderedDict[str, Measurement] = OrderedDict()


def _measurement_key(
    natural: pathlib.Path,
    normal: pathlib.Path,
    options: port.TransposeOptions | None,
    noted: list[int],
) -> str:
    """Identify every measurement input without ZIP timestamps.

    Returns:
        The digest of the score contents, paths, transpose options and noted bars.

    """
    digest = hashlib.sha256(
        json.dumps([str(natural.resolve()), str(normal.resolve()), options, noted], sort_keys=True).encode(),
    )
    for path in (natural, normal):
        contents = hashlib.sha256()
        with zipfile.ZipFile(path) as archive:
            for item in archive.infolist():
                contents.update(json.dumps(item.filename).encode())
                contents.update(hashlib.sha256(archive.read(item)).digest())
        digest.update(contents.digest())
    return digest.hexdigest()


def measure(sheet: Sheet) -> tuple[list[float], float]:
    """Each bar's natural width, and the room 1 line holds, in the program's own units.

    Returns:
        The natural widths and the room of 1 line.

    """
    flags = [(bar.new_system, bar.new_page) for bar in sheet.score.bars]
    sheet.set_lines({1})
    natural, normal = sheet.path("natural"), sheet.path("normal")
    for target in (natural, normal):
        port.edited(sheet.imported(), target, sheet.size, sheet.distance, sheet.score)
        rewrite(target, placed)
    rewrite(natural, unjustified)
    for bar, (line, page) in zip(sheet.score.bars, flags, strict=True):
        bar.new_system, bar.new_page = line, page
    noted = [index for index, bar in enumerate(sheet.score.bars) if piano.has_notes(bar)]
    key = _measurement_key(natural, normal, sheet.options, noted)
    with MEASUREMENT_LOCK:
        cached = MEASUREMENTS.get(key)
        if cached is not None:
            MEASUREMENTS.move_to_end(key)
            sheet.shares = list(cached.shares)
            return list(cached.widths), cached.room
    BATCHER.render(natural, [natural.with_suffix(".mpos")], sheet.options)
    BATCHER.render(normal, [normal.with_suffix(".mpos")], sheet.options)
    laid_natural = boxes(natural.with_suffix(".mpos"))
    shares, lacks = chord_shares(
        natural,
        len(laid_natural),
        noted,
        sheet.options,
    )
    space = chordseat.space_points(natural) * chordseat.MPOS_UNITS
    widths = [box["sx"] * share + lack * space for box, share, lack in zip(laid_natural, shares, lacks, strict=True)]
    sheet.shares = [width / box["sx"] for box, width in zip(laid_natural, widths, strict=True)]
    laid = boxes(normal.with_suffix(".mpos"))
    first = [box for box in laid if box["page"] == laid[0]["page"] and box["y"] == laid[0]["y"]]
    room = sum(box["sx"] for box in first)
    with MEASUREMENT_LOCK:
        MEASUREMENTS[key] = Measurement(tuple(widths), tuple(sheet.shares), room)
        while len(MEASUREMENTS) > MEASUREMENT_KEEP:
            MEASUREMENTS.popitem(last=False)
    return widths, room


def chord_shares(
    natural: pathlib.Path,
    bars: int,
    noted: list[int],
    options: port.TransposeOptions | None = None,
) -> tuple[list[float], list[float]]:
    """Measure cross-bar shares and local room in the printed key.

    The extension measures it.

    Returns:
        Each bar's share and summed pair lacks in staff spaces.

    Raises:
        DoesNotFitError: when the extension reports crowding or measures the wrong bar count.

    """
    probe = natural.with_name(natural.stem + "-chords.mscz")
    if options is None:
        shutil.copyfile(natural, probe)
    else:
        BATCHER.render(natural, [probe], options)
    set_tags(
        probe,
        {
            "museMode": "measure",
            "museChordGap": f"{CLEAR_SPACES:.4f}",
            "museNoted": ",".join(str(i) for i in noted) or "-1",
        },
    )
    run_extension(probe, probe)
    crowded = read_tag(probe, "museSeatError")
    if crowded:
        msg = f"{natural.name}: measuring chord room: {crowded}"
        raise port.DoesNotFitError(msg)
    shares = [float(value) for value in read_tag(probe, "museChordShare").split(",")]
    if len(shares) != bars:
        msg = f"{natural.name}: the extension measured {len(shares)} bars of {bars}"
        raise port.DoesNotFitError(msg)
    lacks = [sum(float(pair[1]) for pair in pairs) for pairs in json.loads(read_tag(probe, "museChordLack"))]
    if len(lacks) != bars:
        msg = f"{natural.name}: the extension measured lacks for {len(lacks)} bars of {bars}"
        raise port.DoesNotFitError(msg)
    return shares, lacks


def blocks_of(score: Score, variant: str | None) -> list[list[int]]:
    """0-based bars of each section; a section of 1 bar joins the block after it.

    That block's mark or label then sits second rather than the bar standing alone.

    Returns:
        The bars of each block.

    """
    del variant
    blocks = [list(block) for block in port.sections(score)]
    joined: list[list[int]] = []
    for block in blocks:
        previous = joined[-1] if joined else None
        if previous is not None and len(previous) == 1:
            previous.extend(block)
        else:
            joined.append(block)
    return joined


def _plan_block(
    block: list[int],
    boundaries: set[int],
    wide: set[int],
    judged: Callable[..., tuple[int, float]],
) -> set[int]:
    count = len(block)
    best: dict[int, tuple[int, int, float, int]] = {0: (0, 0, 0.0, -1)}
    for end in range(1, count + 1):
        for begin in range(end):
            if any(block[begin] < edge <= block[end - 1] for edge in boundaries):
                continue
            before = best.get(begin)
            if before is None:
                continue
            breaks, cost = judged(
                block[begin:end],
                opens_block=begin == 0,
                ends_block=end == count,
                lone_allowed=count == 1 or (end - begin == 1 and block[begin] in wide),
            )
            option = (before[0] + breaks, before[1] + 1, before[2] + cost, begin)
            current = best.get(end)
            if current is None or option[:3] < current[:3]:
                best[end] = option
    starts: set[int] = set()
    at = count
    while at > 0:
        chosen = best[at]
        starts.add(block[chosen[3]])
        at = chosen[3]
    return starts


def _repeat_boundaries(score: Score) -> set[int]:
    starts, ends = port.repeat_edges(score)
    return {number - 1 for number in starts} | {number for number in ends if number < len(score.bars)}


def _forced_single_bars(blocks: list[list[int]], boundaries: set[int]) -> set[int]:
    forced: set[int] = set()
    for block in blocks:
        edges = sorted({block[0], block[-1] + 1, *(edge for edge in boundaries if block[0] < edge <= block[-1])})
        forced.update(first for first, stop in itertools.pairwise(edges) if stop - first == 1)
    return forced


def plan(score: Score, widths: list[float], room: float, variant: str | None = None) -> set[int]:
    """1-based line starts: per section, the break set with fewest rule breaks.

    Ties go to fewest lines, then the most even fill.

    Returns:
        The 1-based bars that open a line.

    """
    cap = room * LINE_SHARE
    wide = {index for index, bar_width in enumerate(widths) if bar_width >= port.WIDE_BAR_SHARE * cap}
    tied = [port.tied_out(bar) for bar in score.bars]
    empty = [not piano.has_notes(bar) for bar in score.bars]
    chorded = [bool(bar.chords) or bar.source_line for bar in score.bars]
    boundaries = _repeat_boundaries(score)
    blocks = blocks_of(score, variant)
    wide.update(_forced_single_bars(blocks, boundaries))
    score.wide_bars = {index + 1 for index in wide}

    def width(line: list[int]) -> float:
        """Measure a line's width once its empty bars are evened to the widest of them, as they will be.

        An empty bar widens for its own chords and its line's empty bars follow.

        Returns:
            The line's width.

        """
        widest = max((widths[i] for i in line if empty[i]), default=0.0)
        return sum(widest if empty[i] else widths[i] for i in line)

    def judged(line: list[int], *, opens_block: bool, ends_block: bool, lone_allowed: bool) -> tuple[int, float]:
        used = width(line)
        lone = len(line) == 1 and not lone_allowed
        breaks = (
            OVERFLOW_BREAKS * (used > cap and len(line) > 1)
            + OVERFLOW_BREAKS * lone
            + (not opens_block and not chorded[line[0]])
            + (not ends_block and tied[line[-1]])
        )
        cost = ((cap - used) / cap) ** 2 if used <= cap else 0.0
        if len(line) == SHORT_LINE_BAR_COUNT:
            cost += SHORT_COST
        return breaks, cost

    starts: set[int] = set()
    for block in blocks:
        starts.update(_plan_block(block, boundaries, wide, judged))
    return {index + 1 for index in starts}


def render(sheet: Sheet, label: str, *, seated: bool = False) -> tuple[pathlib.Path, pathlib.Path]:
    """Render the sheet as its score now breaks it; a seated render keeps the chord offsets already written.

    Returns:
        The score path and the rendered probe.

    Raises:
        DoesNotFitError: when a seated render finds no seated score.

    """
    score_path = sheet.path(label)
    if seated and not score_path.exists():
        msg = f"{score_path.name}: no seated score to render; its edits would be lost"
        raise port.DoesNotFitError(msg)
    if not seated:
        port.edited(sheet.imported(), score_path, sheet.size, sheet.distance, sheet.score)
        rewrite(score_path, placed)
    probe = score_path.with_name(score_path.stem + "-layout.pdf")
    BATCHER.render(score_path, [probe, probe.with_suffix(".mpos")], sheet.options)
    return score_path, probe


def candidate(
    src: pathlib.Path,
    work: pathlib.Path,
    variant: str,
    size: float,
    *,
    source: tuple[Score, Song] | None = None,
) -> Candidate:
    """1 size planned and rendered once: whether its lines held, how full its pages are, and its short-line share.

    Returns:
        The candidate's measurements.

    """
    with BATCHER.worker():
        sheet = Sheet(src, work, variant, size) if source is None else Sheet(src, work, variant, size, source=source)
        widths, room = measure(sheet)
        sheet.set_lines(plan(sheet.score, widths, room, sheet.variant))
        _, probe = render(sheet, "plan")
        wanted = sheet.starts()
        held = sorted({1, *port.system_starts(probe)}) == wanted
        lines = port.rows(sheet.score)
        good = held
        return {
            "size": size,
            "held": held,
            "share": port.short_line_share(lines),
            "fill": port.page_fill(probe),
            "good": good,
            "lines": len(lines),
            "lone": bool(piano.lone_lines(wanted, len(sheet.score.bars), sheet.score.wide_bars)),
        }


def ranked(fit: list[Candidate]) -> list[float]:
    """Every sheet's sizes by fewest lines, then those filling their pages, then largest.

    A dense sheet reads more of the song per glance.

    Returns:
        The sizes, best first.

    """
    return [
        c["size"]
        for c in sorted(
            fit,
            key=lambda c: (c["size"] < port.SIZE_FLOORS[0], c["lines"], c["fill"] < port.PAGE_FILL, -c["size"]),
        )
    ]


def choose(found: list[Candidate], variant: str) -> list[float]:
    """Sizes to finish, best first, within the base short-line share, then the wider one.

    Each tier ranks by fewest lines, then filling their pages, then largest.

    Returns:
        The sizes to finish, best first.

    """
    del variant
    order: list[float] = []
    for share in (port.MAX_SHORT_SHARE, port.RELAXED_SHORT_SHARE):
        fit = [c for c in found if c["good"] and not c["lone"] and c["share"] <= share]
        order += [size for size in ranked(fit) if size not in order]
    return order


def overflow_reasons(sheet: Sheet, probe: pathlib.Path) -> list[str]:
    """Name every cause that makes a line overflow: a line MuseScore wrapped, chords printed merged, and each crowding.

    Returns:
        Each cause in words, the line it is on named by its first bar.

    """
    extra = set(port.system_starts(probe)) - set(sheet.starts())
    wrapped = [
        f"MuseScore wrapped the line from bar {row[0]}"
        for row in port.rows(sheet.score)
        if any(row[0] < bar <= row[-1] for bar in extra)
    ]
    merged = [f"chords print merged on the line from bar {first}" for first in sorted(merged_rows(sheet.score, probe))]
    return wrapped + merged + port.crowded_reasons(probe)


def overflowing(sheet: Sheet, probe: pathlib.Path, *, seated: bool) -> set[int]:
    """0-based bars of every line the render wrapped, and once seated, every line still crowded.

    Returns:
        The 0-based bars that overflow.

    """
    wanted, got = sheet.starts(), sorted({1, *port.system_starts(probe)})
    extra = set(got) - set(wanted)
    crowded = port.crowded_rows(probe, wanted) | merged_rows(sheet.score, probe) if seated and not extra else set()
    bad: set[int] = set()
    wrapped: list[int] = []
    for row in port.rows(sheet.score):
        if any(row[0] < bar <= row[-1] for bar in extra):
            wrapped.append(row[0])
            bad |= {bar - 1 for bar in row}
        elif row[0] in crowded:
            bound = {bar - 1 for bar in row if bar - 1 < len(sheet.shares) and sheet.shares[bar - 1] > 1}
            bad |= bound or {bar - 1 for bar in row}
    if _tracing() and crowded:
        kept = f"{probe.stem}-crowded-{time.monotonic_ns()}"
        shutil.copyfile(probe, probe.with_name(kept + ".pdf"))
        if probe.with_suffix(".mpos").exists():
            shutil.copyfile(probe.with_suffix(".mpos"), probe.with_name(kept + ".mpos"))
    if _tracing() and bad:
        sys.stdout.write(
            f"{sheet.name} {sheet.size}: wrapped lines {wrapped}, crowded lines {sorted(crowded)}, seated {seated}, "
            f"why {overflow_reasons(sheet, probe)[:6]}\n",
        )
        sys.stdout.flush()
    return bad


def merged_rows(score: Score, probe: pathlib.Path) -> set[int]:
    """First bar of every line printing fewer chords than the score holds.

    2 chords that touch print as 1 word, the tightest crowding of all.

    Returns:
        The first bar of every merged line.

    """
    rows = [row for row in port.rows(score) if any(score.bars[number - 1].chords for number in row)]
    lines = chordseat.page_lines(probe)
    if len(rows) != len(lines):
        return set()
    return {
        row[0]
        for row, line in zip(rows, lines, strict=True)
        if sum(len(score.bars[number - 1].chords) for number in row) > len(line["chords"])
    }


SIGN_REACH = 1.0
SIGN_REACH_MARGIN = 0.25
INK_LIMIT = 5.0


RESPONSE_FLOOR = 0.2
RESPONSE_CEILING = 5.0
MOVED_ASK_FLOOR = 0.01
LACK_RESPONSE = 0.001


def next_bias(
    bias: list[float],
    gaps: list[float | None],
    spaces: list[float],
    before: list[float] | None = None,
    gaps_before: list[float | None] | None = None,
) -> list[float]:
    """Each chord's correction plus its measured gap in staff spaces, scaled by how far its last correction moved its ink.

    A gap past the ink limit is left out: only a mispaired chord is that far off.

    Returns:
        Each chord's next correction.

    """
    found = []
    for at, (gap, space) in enumerate(zip(gaps, spaces, strict=True)):
        was = bias[at] if at < len(bias) else 0.0
        step = (gap or 0.0) / space
        asked = was - before[at] if before is not None and at < len(before) else 0.0
        old = gaps_before[at] if gaps_before is not None and at < len(gaps_before) else None
        if gap is not None and old is not None and abs(asked) > MOVED_ASK_FLOOR:
            response = (old - gap) / space / asked
            if RESPONSE_FLOOR <= response <= RESPONSE_CEILING:
                step /= response
        found.append(was + step if abs(step) <= INK_LIMIT else was)
    return found


@dataclass
class _InkState:
    probe: pathlib.Path
    reach: float
    bias: list[float] = field(default_factory=list)
    inks: list[float] = field(default_factory=list)
    before: list[float] | None = None
    gaps_before: list[float | None] | None = None
    lacks: list[float] = field(default_factory=list)
    blocked: set[int] = field(default_factory=set)
    observed: set[tuple[float, ...]] = field(default_factory=set)
    positions: tuple[float, ...] = ()


def _tracing() -> bool:
    return bool(os.environ.get(TRACE_VARIABLE, ""))


def _round_tags(state: _InkState, noted: list[int] | None) -> dict[str, str]:
    tags = {
        "museSignReach": f"{state.reach:.4f}",
        "museChordGap": f"{CLEAR_SPACES:.4f}",
        "museInkBias": ",".join(f"{b:.4f}" for b in state.bias),
        "museInkWidth": ",".join(f"{w:.4f}" for w in state.inks),
        "musePairLack": ",".join(f"{lack:.4f}" for lack in state.lacks),
    }
    if noted is not None:
        tags["museNoted"] = ",".join(str(i) for i in noted) or "-1"
        tags["museEven"] = "0"
        tags["museWiden"] = "1" if mode.PRINT else "0"
    return tags


def _pair_feedback(
    rows: list[list[tuple[int, bool]]],
    lines: list[chordseat.LineRecord],
    space: float,
) -> tuple[list[float], list[bool]]:
    lacks: list[float] = []
    local: list[bool] = []
    for row, line in zip([row for row in rows if row], lines, strict=True):
        for index, _ in enumerate(row):
            local.append(index > 0 and row[index][0] == row[index - 1][0])
            lack = 0.0
            if index:
                lack = max(0.0, line["rights"][index - 1] + line["size"] * chordseat.CHORD_GAP - line["lefts"][index])
            lacks.append(lack / space + (0.1 if lack > 0 else 0.0))
    return lacks, local


def _ink_positions(rows: list[list[tuple[int, bool]]], lines: list[chordseat.LineRecord]) -> tuple[float, ...]:
    """Record placement errors without unrelated line translations.

    Returns:
        Measured errors rounded below the placement tolerance.

    """
    return (
        tuple(
            round(gap, 3) if gap is not None and abs(gap - chordseat.GAP) > chordseat.TOLERANCE else 0.0
            for gap in chordseat.gaps(rows, lines)
        )
        + tuple(
            round(max(0.0, line["rights"][index - 1] + line["size"] * chordseat.CHORD_GAP - left), 3)
            for line in lines
            for index, left in enumerate(line["lefts"])
            if index
        )
        + tuple(
            round(right - line["bars"][index], 3) for line in lines for index, right in enumerate(line.get("bars", [])[1:])
        )
    )


def _sign_positions(probe: pathlib.Path) -> tuple[float, ...]:
    """Measure sign movement relative to the words it overlaps.

    Returns:
        Relative frame edges while words remain covered.

    """
    positions: list[float] = []
    for page in pdftext.read(probe):
        frames = chordseat.sign_frames(page)
        for _, word in pdfcheck.ink_words(page) if frames else []:
            for frame in frames:
                common = frame & word
                if common.width > pdfcheck.SIGN_WORD_OVERLAP and common.height > pdfcheck.SIGN_WORD_OVERLAP:
                    positions.extend((round(frame.x1 - word.x0, 3), round(frame.y1 - word.y0, 3)))
    return tuple(positions)


def _ink_round(
    score_path: pathlib.Path,
    rendered: Callable[[], pathlib.Path],
    holds: Callable[[pathlib.Path], bool],
    noted: list[int] | None,
    state: _InkState,
) -> Literal["refused", "settled", "again"]:
    _, previous = chordseat.score_text(score_path)
    leading = re.findall(r'<metaTag name="museLeadingTried">([^<]*)</metaTag>', previous)
    set_tags(score_path, _round_tags(state, noted))
    run_extension(score_path, score_path)
    state.probe = rendered()
    if not holds(state.probe):
        return "refused"
    _, text = chordseat.score_text(score_path)
    rows = chordseat.rows_of(text)
    lines = chordseat.matched(text, state.probe)
    if [len(line["chords"]) for line in lines] != [len(row) for row in rows if row]:
        _, current = chordseat.score_text(score_path)
        if re.findall(r'<metaTag name="museLeadingTried">([^<]*)</metaTag>', current) != leading:
            return "again"
        return "refused"
    state.positions = _ink_positions(rows, lines)
    gaps = chordseat.gaps(rows, lines)
    space = chordseat.space_points(score_path)
    spaces = [space] * len(gaps)
    if _tracing():
        off = [
            (at + 1, round(gap, 2))
            for at, gap in enumerate(gaps)
            if gap is not None and abs(gap - chordseat.GAP) > chordseat.TOLERANCE
        ]
        sys.stdout.write(f"{score_path.name}: seating round, chords off target {off}" + "\n")
        sys.stdout.flush()
    state.bias, state.before, state.gaps_before = (
        next_bias(state.bias, gaps, spaces, state.before, state.gaps_before),
        state.bias,
        gaps,
    )
    state.inks = [width / space for width, space in zip(chordseat.ink_widths(rows, lines), spaces, strict=True)]
    lacks, local = _pair_feedback(rows, lines, space)
    state.blocked.update(
        index
        for index, lack in enumerate(lacks)
        if local[index] and state.lacks and state.lacks[index] > 0 and abs(lack - state.lacks[index]) <= LACK_RESPONSE
    )
    state.lacks = [lack if index not in state.blocked else 0.0 for index, lack in enumerate(lacks)]
    evened = noted is not None and chordseat.equalize(score_path, state.probe, {index + 1 for index in noted})
    if evened:
        state.lacks = [0.0] * len(state.lacks)
        state.probe = rendered()
        if not holds(state.probe):
            return "refused"
    overlaps = pdfcheck.sign_word_overlaps(state.probe) + [
        width for _, width in chordseat.jump_crossings(score_path, state.probe)
    ]
    if overlaps:
        state.positions += tuple(round(width, 3) for width in overlaps) + _sign_positions(state.probe)
        state.reach += max(overlaps) / spaces[0] + SIGN_REACH_MARGIN
    if (
        not evened
        and not overlaps
        and all(gap is None or abs(gap - chordseat.GAP) <= chordseat.TOLERANCE for gap in gaps)
        and not pdfcheck.chord_collisions(state.probe)
    ):
        return "settled"
    return "again"


def _settle(
    score_path: pathlib.Path,
    rendered: Callable[[], pathlib.Path],
    noted: list[int] | None,
    state: _InkState,
) -> None:
    observed: set[tuple[float, ...]] = set()
    while True:
        state.probe = current_render(score_path, state.probe, rendered)
        _, text = chordseat.score_text(score_path)
        rows = chordseat.rows_of(text)
        lines = chordseat.matched(text, state.probe)
        if [len(line["chords"]) for line in lines] != [len(row) for row in rows if row]:
            break
        positions = _ink_positions(rows, lines)
        if positions in observed:
            break
        observed.add(positions)
        gaps = chordseat.gaps(rows, lines)
        off = [
            (at + 1, round(gap, 2))
            for at, gap in enumerate(gaps)
            if gap is not None and abs(gap - chordseat.GAP) > chordseat.TOLERANCE
        ]
        noted_bars = {index + 1 for index in noted} if noted is not None else set()
        uneven = chordseat.uneven(score_path, state.probe, noted_bars) if noted is not None else []
        if _tracing():
            sys.stdout.write(f"{score_path.name}: settling, chords off target {off}, uneven {uneven}" + "\n")
            sys.stdout.flush()
        if not off and not uneven:
            break
        if uneven:
            if chordseat.equalize(score_path, state.probe, noted_bars):
                state.probe = rendered()
                continue
            if not off:
                break
        spaces = [chordseat.space_points(score_path)] * len(gaps)
        state.bias, state.before, state.gaps_before = (
            next_bias(state.bias, gaps, spaces, state.before, state.gaps_before),
            state.bias,
            gaps,
        )
        set_tags(
            score_path,
            {
                "museSignReach": f"{state.reach:.4f}",
                "museInkBias": ",".join(f"{b:.4f}" for b in state.bias),
                "museInkWidth": ",".join(f"{w:.4f}" for w in state.inks),
                "museEven": "0",
                "musePairLack": ",".join("0" for _ in gaps),
            },
        )
        run_extension(score_path, score_path)
        state.probe = rendered()


def seat_inked(
    score_path: pathlib.Path,
    rendered: Callable[[], pathlib.Path],
    holds: Callable[[pathlib.Path], bool],
    noted: list[int] | None = None,
) -> pathlib.Path:
    """Fit each bar's chords through the extension, even empty bars and seat chords.

    Each round passes it every chord's measured ink offset and ink width, until the ink sits on target.

    Returns:
        The render of the seated score.

    """
    state = _InkState(probe=score_path, reach=SIGN_REACH)
    while True:
        outcome = _ink_round(score_path, rendered, holds, noted, state)
        if outcome == "refused":
            return state.probe
        if outcome == "settled" or state.positions in state.observed:
            break
        state.observed.add(state.positions)
    _settle(score_path, rendered, noted, state)
    probe = current_render(score_path, state.probe, rendered)
    collisions = pdfcheck.chord_collisions(probe)
    verdict = f"chords still crowd in {len(collisions)} pairs" if collisions else ""
    requested = read_tag(score_path, "musePairLack")
    clear_pairs = not collisions and bool(requested) and any(float(value) > 0 for value in requested.split(","))
    if read_tag(score_path, "museSeatError") != verdict or clear_pairs:

        def change(name: str, text: str) -> str:
            if not name.endswith(".mscx"):
                return text
            text = re.sub(
                r'(<metaTag name="museSeatError">)[^<]*',
                lambda match: match.group(1) + verdict,
                text,
            )
            if clear_pairs:
                text = re.sub(
                    r'(<metaTag name="musePairLack">)[^<]*',
                    lambda match: match.group(1) + ",".join("0" for _ in requested.split(",")),
                    text,
                )
            return text

        rewrite(score_path, change)
    return current_render(score_path, probe, rendered)


def current_render(score_path: pathlib.Path, probe: pathlib.Path, rendered: Callable[[], pathlib.Path]) -> pathlib.Path:
    """Return the render of the score file as it now stands.

    A file written after its render is rendered again, so nothing judges a print that is not its own.

    Returns:
        The current render.

    """
    return rendered() if score_path.stat().st_mtime_ns > probe.stat().st_mtime_ns else probe


def seat(sheet: Sheet, score_path: pathlib.Path) -> pathlib.Path:
    """Seat a sheet's final score in place, every round judged on a fresh render of the saved score.

    Returns:
        The render of the seated score.

    """
    noted = [index for index, bar in enumerate(sheet.score.bars) if piano.has_notes(bar)]
    return seat_inked(
        score_path,
        lambda: render(sheet, "final", seated=True)[1],
        lambda probe: sheet.starts() == sorted({1, *port.system_starts(probe)}),
        noted,
    )


@dataclass
class Carried:
    """What 1 size carries between line gaps: the widths its plans learned, and whether a finished size beats it."""

    learned: list[list[float]] = field(default_factory=list)
    beaten: Callable[[int], bool] = lambda _lines: False


def finish(
    src: pathlib.Path,
    work: pathlib.Path,
    variant: str,
    size: float,
    beaten: Callable[[int], bool] = lambda _lines: False,
    **options: Unpack[SourceOptions],
) -> tuple[Score, pathlib.Path, float, float, int]:
    """1 size finished at the base line gap, then at wider gaps while text below 1 line meets the next line's chords.

    Stops with `BeatenError` once a plan's line count shows another finished size already beats this one.

    Returns:
        The finished score, its path, size, line gap and page count.

    Raises:
        DoesNotFitError: when no line gap passes.

    """
    source = options.get("source")
    refusal: port.DoesNotFitError | None = None
    carried = Carried(beaten=beaten)
    for step in range(int(GAP_REACH / GAP_STEP) + 1):
        try:
            sizing = port.Sizing(size, port.BASE_DISTANCE + step * GAP_STEP)
            if source is None:
                return finish_at(src, work, variant, sizing, carried)
            return finish_at(src, work, variant, sizing, carried, source=source)
        except port.DoesNotFitError as error:
            if "text on text" not in str(error):
                raise
            refusal = error
            sys.stdout.write(
                f"gap step {src.stem} {variant} {size} {port.BASE_DISTANCE + step * GAP_STEP}: {error}" + "\n",
            )
            sys.stdout.flush()
    if refusal is None:
        msg = f"{src.stem} at {size}: no line gap was tried"
        raise port.DoesNotFitError(msg)
    raise refusal


def uneven_empty_bars(sheet: Sheet, score_path: pathlib.Path, probe: pathlib.Path) -> list[str]:
    """Apply the gate's even-bars rule in strict mode: the empty bars of 1 line are equal.

    Print mode lets a bar widen for its own chords, which the gate alone measures.

    Returns:
        The uneven-bar problems.

    """
    if mode.PRINT:
        return []
    return chordseat.uneven(score_path, probe, {bar.number for bar in sheet.score.bars if piano.has_notes(bar)})


def _fitted(sheet: Sheet, score_path: pathlib.Path) -> tuple[set[int], pathlib.Path]:
    _, probe = render(sheet, "final")
    bad = overflowing(sheet, probe, seated=False)
    if not bad:
        if port.balance(sheet.score, probe):
            _, probe = render(sheet, "final")
            bad = overflowing(sheet, probe, seated=False)
        if not bad and (broken := port.line_rule_reasons(sheet.score, sheet.variant)):
            msg = f"{sheet.name} at {sheet.size}: {broken[:3]}"
            raise port.DoesNotFitError(msg)
        if not bad:
            probe = seat(sheet, score_path)
            bad = overflowing(sheet, probe, seated=True)
        for _ in range(BALANCE_ROUNDS):
            if bad or not port.page_problems(sheet.score, probe) or not port.balance(sheet.score, probe):
                break
            render(sheet, "final")
            probe = seat(sheet, score_path)
            bad = overflowing(sheet, probe, seated=True)
    return bad, probe


def _grown(
    sheet: Sheet,
    widths: list[float],
    room: float,
    bad: set[int],
    tried: set[frozenset[int]],
) -> list[float] | None:
    grown = widths
    for _ in range(GROW_STEPS):
        grown = [width * GROW if index in bad else width for index, width in enumerate(grown)]
        if frozenset(plan(sheet.score, grown, room, sheet.variant)) not in tried:
            return grown
    return None


def _final_problems(sheet: Sheet, score_path: pathlib.Path, probe: pathlib.Path) -> list[str]:
    problems = (
        pdfcheck.all_problems(probe, sheet.title)
        + chordseat.problems(score_path, probe)
        + chordseat.crowded_line_texts(score_path, probe)
        + port.line_rule_reasons(sheet.score, sheet.variant)
        + uneven_empty_bars(sheet, score_path, probe)
        + port.page_problems(sheet.score, probe)
    )
    problems += port.short_line_problems(port.rows(sheet.score))
    problems += port.chord_starts(score_path, sheet.score)
    problems += port.lone_bar_problems(score_path, probe)
    return problems


def progress(best: int, stalled: int, count: int) -> tuple[int, int]:
    """Track a replanning search by its fewest overflowing bars, and how many plans since it last fell.

    Returns:
        The fewest overflowing bars so far and the plans made since that number last fell.

    """
    return (count, 0) if count < best else (best, stalled + 1)


def finish_at(
    src: pathlib.Path,
    work: pathlib.Path,
    variant: str,
    sizing: port.Sizing,
    carried: Carried | None = None,
    **options: Unpack[SourceOptions],
) -> tuple[Score, pathlib.Path, float, float, int]:
    """1 size and line gap from plan to a seated sheet that passes every final check.

    Every plan has at least the lines of the plan before it, so a plan another finished size already beats ends the
    size with `BeatenError`.

    A line that will not hold grows its estimate and the whole plan is made again.

    Returns:
        The finished score, its path, size, line gap and page count.

    Raises:
        DoesNotFitError: when lines still overflow or a final check fails.
        BeatenError: when a plan has no fewer lines than a finished size that comes first.

    """
    size, distance = sizing
    sheet = Sheet(src, work, variant, size, distance, source=options.get("source"))
    widths, room = measure(sheet)
    carried = carried or Carried()
    if carried.learned:
        widths = carried.learned[-1]
    score_path = sheet.path("final")
    tried: set[frozenset[int]] = set()
    best, stalled = sys.maxsize, 0
    while True:
        sheet.set_lines(plan(sheet.score, widths, room, sheet.variant))
        tried.add(frozenset(sheet.starts()))
        if carried.beaten(len(sheet.starts())):
            msg = f"{sheet.name} at {size}: {len(sheet.starts())} planned lines cannot beat a finished size"
            raise BeatenError(msg)
        bad, probe = _fitted(sheet, score_path)
        if _tracing():
            sys.stdout.write(
                f"{sheet.name} {size}: starts {sheet.starts()} overflowing {sorted(b + 1 for b in bad)}" + "\n",
            )
            sys.stdout.flush()
        if not bad:
            break
        best, stalled = progress(best, stalled, len(bad))
        if stalled >= STALL_ROUNDS:
            msg = (
                f"{sheet.name} at {size}: lines still overflow, {best} bars at best, with no fewer in {STALL_ROUNDS} plans"
            )
            raise port.DoesNotFitError(msg)
        grown = _grown(sheet, widths, room, bad, tried)
        if grown is None:
            msg = (
                f"{sheet.name} at {size}: bars {sorted(b + 1 for b in bad)} overflow and no plan can move them: "
                f"{overflow_reasons(sheet, probe)[:3]}"
            )
            raise port.DoesNotFitError(
                msg,
            )
        widths = grown
        carried.learned.append(widths)
    probe = current_render(score_path, probe, lambda: render(sheet, "final", seated=True)[1])
    problems = _final_problems(sheet, score_path, probe)
    if problems:
        msg = f"{sheet.name} at {size}: {problems[:3]}"
        raise port.DoesNotFitError(msg)
    if _tracing():
        sys.stdout.write(f"{sheet.name} {size}: finished {len(sheet.starts())} lines\n")
        sys.stdout.flush()
    return sheet.score, score_path, size, sheet.distance, len(pdftext.read(probe))


MOST_AT_ONCE = 3
SHEETS_AT_ONCE = 3


def finished_at_once() -> int:
    """Count the sizes of 1 sheet finished side by side: 1 when songs share the cores, up to 3 when 1 song has them.

    Songs already fill every core in a whole build, so sizes finished side by side only add work the stop spares;
    a song built alone leaves cores idle that finishing several sizes at once uses.

    Returns:
        How many sizes of 1 sheet finish at once.

    """
    return max(1, min(MOST_AT_ONCE, launch.slots() // SHEETS_AT_ONCE))


def _collect(
    size: float,
    future: concurrent.futures.Future[tuple[Score, pathlib.Path, float, float, int]],
    began: float,
    planned: int | None,
    sink: tuple[dict[float, tuple[Score, pathlib.Path, float, float, int]], list[str], threading.Lock],
) -> str:
    """Record 1 size's outcome: finished into `done`, refused into `refusals`, stopped as beaten into neither.

    Returns:
        The line to print.

    """
    done, refusals, lock = sink
    took = time.monotonic() - began
    error = future.exception()
    if isinstance(error, BeatenError):
        return f"stopped after {took:.0f} s: {error}"
    if isinstance(error, port.DoesNotFitError):
        refusals.append(str(error))
        return f"refused after {took:.0f} s, planned {planned} lines: {error}"
    with lock:
        done[size] = future.result()
    return f"finished {size} after {took:.0f} s: planned {planned} lines, finished {len(port.rows(done[size][0]))}"


class BeatenError(Exception):
    """A size stopped because another finished size already has fewer lines, or as many and comes first."""


def best_finished(
    order: list[float],
    planned: dict[float, int],
    finished: Callable[[float, Callable[[int], bool]], tuple[Score, pathlib.Path, float, float, int]],
) -> tuple[tuple[Score, pathlib.Path, float, float, int] | None, list[str]]:
    """Finish sizes `finished_at_once()` at a time, fewest planned lines first, and keep the fewest finished lines.

    A plan's line count bounds its finished count from below, so the size likeliest to win finishes first and every size
    it beats stops early: one not yet started is skipped, and a running one is stopped at its next plan, once its lines
    cannot beat the best finished. Ties go to the size earlier in `order`, so the choice is the one finishing every size
    1 by 1 in `order` would make.

    Returns:
        The best finished sheet, or none, and every refusal.

    """
    done: dict[float, tuple[Score, pathlib.Path, float, float, int]] = {}
    refusals: list[str] = []
    rank = {size: at for at, size in enumerate(order)}
    lock = threading.Lock()

    def beaten(size: float, lines: int) -> bool:
        with lock:
            return any((len(port.rows(sheet[0])), rank[other]) < (lines, rank[size]) for other, sheet in done.items())

    waiting = sorted(order, key=lambda size: (planned.get(size, 0), rank[size]))
    running: dict[concurrent.futures.Future[tuple[Score, pathlib.Path, float, float, int]], float] = {}
    began: dict[float, float] = {}
    at_once = finished_at_once()
    with concurrent.futures.ThreadPoolExecutor(max_workers=at_once) as pool:
        while waiting or running:
            while waiting and len(running) < at_once:
                size = waiting.pop(0)
                if beaten(size, planned.get(size, 0)):
                    continue
                running[pool.submit(finished, size, functools.partial(beaten, size))] = size
                began[size] = time.monotonic()
            if not running:
                break
            ready, _ = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
            for future in ready:
                size = running.pop(future)
                note = _collect(size, future, began[size], planned.get(size), (done, refusals, lock))
                sys.stdout.write(note + "\n")
                sys.stdout.flush()
    if not done:
        return None, refusals
    winner = min(done, key=lambda size: (len(port.rows(done[size][0])), rank[size]))
    return done[winner], refusals


def lay(src: pathlib.Path, work: pathlib.Path, variant: str) -> tuple[Score, pathlib.Path, float, float, int]:
    """Every candidate size planned side by side in shared jobs; the best is finished, the next only if it cannot be.

    Returns:
        The best finished score, its path, size, line gap and page count.

    Raises:
        DoesNotFitError: when no size passes.

    """
    source = None
    if src.suffix == ".audio":
        score = decode(src)
        source = (score, song_of(src, score))
    sizes = port.sizes_between(port.SIZE_FLOORS[-1], port.SIZE_CAP)
    trial = (
        (lambda size: candidate(src, work, variant, size))
        if source is None
        else (lambda size: candidate(src, work, variant, size, source=source))
    )
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(sizes)) as pool:
        found = list(pool.map(trial, sizes))
    if _tracing():
        sys.stdout.write(f"{src.stem} {variant}: candidates {json.dumps(found)}\n")
        sys.stdout.flush()
    planned = {c["size"]: c["lines"] for c in found}
    best, refusals = best_finished(
        choose(found, variant),
        planned,
        lambda size, beaten: (
            finish(src, work, variant, size, beaten)
            if source is None
            else finish(src, work, variant, size, beaten, source=source)
        ),
    )
    if best is not None:
        return best
    summary = [
        (c["size"], "held" if c["held"] else "wrapped", f"short {c['share']:.0%}", "lone bar" if c["lone"] else "")
        for c in found
    ]
    msg = f"{src.stem} {variant}: no size passes: {refusals[:3] or summary}"
    raise port.DoesNotFitError(msg)
