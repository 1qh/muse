"""The 1 command a finished set must pass: run every check over every song and state every failure at once.

usage: python -m muse.gate <source folders> <sheets folder> <work folder> [song names]
"""

from __future__ import annotations

import difflib
import functools
import hashlib
import itertools
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from fractions import Fraction
from functools import partial
from typing import TYPE_CHECKING

import pymupdf

from muse import (
    buildcache,
    chordnames,
    chordseat,
    fullcheck,
    inverse,
    launch,
    mode,
    navigate,
    pdfcheck,
    piano,
    port,
    render,
    scorefile,
    spelling,
    toolpath,
    verify,
)
from muse.model import all_voices
from muse.song import WRITER_FILE, Song, decode, printed, song_of, sources

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from muse.model import Bar, Score

HOMR_SECONDS = 1500
MIN_HOMR_AGREEMENT = 0.6
AUDIOCHECK_SECONDS = 1500
AUDIOCHECK_IDENTITY_SECONDS = 5
AUDIOCHECK_MISSING = "audiocheck not found: install it or set MUSE_AUDIOCHECK"
REQUIRED_ARGS = 3


def line_starts(pdf: pathlib.Path) -> list[int]:
    return sorted(set(port.system_starts(pdf)) | {1})


def line_lengths(starts: list[int], bars: int) -> list[int]:
    return [end - start for start, end in zip(starts, [*starts[1:], bars + 1], strict=True)]


def _voice_letters(measure: ET.Element) -> list[str]:
    notes: dict[tuple[int, int, Fraction], str] = {}
    onset = Fraction(0)
    previous = Fraction(0)
    divisions = int(measure.findtext("attributes/divisions", "1"))
    for node in measure:
        duration = Fraction(node.findtext("duration", "1")) / divisions
        if node.tag == "backup":
            onset -= duration
        elif node.tag == "forward":
            onset += duration
        elif node.tag == "note" and node.find("grace") is None:
            if node.find("chord") is None:
                previous = onset
                onset += duration
            step = node.findtext("pitch/step")
            if step is not None:
                identity = (int(node.findtext("staff", "1")), int(node.findtext("voice", "1")), previous)
                notes[identity] = step
    return [notes[key] for key in sorted(notes)]


def musicxml_letters(path: pathlib.Path) -> list[str]:
    """Read note letters by bar, part, staff, voice and onset, skipping grace notes.

    Returns:
        Each event's last note in canonical order.

    """
    root = ET.parse(path).getroot()
    parts = root.findall("part")
    if not parts:
        return _voice_letters(root)
    identities = [part.get("id") for part in root.findall("part-list/score-part")]
    ordered = sorted(
        parts,
        key=lambda part: identities.index(part.get("id")) if part.get("id") in identities else parts.index(part),
    )
    return [
        step
        for row in itertools.zip_longest(*(part.findall("measure") for part in ordered))
        for measure in row
        if measure is not None
        for step in _voice_letters(measure)
    ]


def agreement(ours: list[str], where: list[int], theirs: list[str]) -> tuple[float, list[int]]:
    """Share of our notes the other reading agrees with, and the bars where they part.

    Returns:
        The agreeing share and the sorted bars where the readings part.

    """
    matcher = difflib.SequenceMatcher(None, ours, theirs, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    bars = {where[min(a, len(where) - 1)] for tag, a, _, _, _ in matcher.get_opcodes() if tag != "equal" and where}
    return (matched / len(ours) if ours else 1.0), sorted(bars)


def homr_command() -> str | None:
    return os.environ.get("MUSE_HOMR") or toolpath.which("homr")


def audiocheck_command() -> str | None:
    return toolpath.which(os.environ.get("MUSE_AUDIOCHECK") or "audiocheck")


def audiocheck_identity() -> str:
    """Read the judging code's digest from the resolved checker.

    Returns:
        The checker's hexadecimal identity.

    Raises:
        RuntimeError: the checker is missing or does not return a valid identity in time.

    """
    command = audiocheck_command()
    if command is None:
        raise RuntimeError(AUDIOCHECK_MISSING)
    try:
        done = launch.checked([command, "--identity"], AUDIOCHECK_IDENTITY_SECONDS)
    except (launch.FailedRunError, subprocess.TimeoutExpired) as error:
        msg = f"{command!r} --identity failed: {error}"
        raise RuntimeError(msg) from error
    if re.fullmatch(rb"[0-9a-fA-F]{64}(?:\r?\n)?", done.stdout) is None:
        msg = f"{command!r} --identity must print exactly 64 hex characters"
        raise RuntimeError(msg)
    return done.stdout.decode("ascii").strip().lower()


def audio_recording(src: pathlib.Path) -> pathlib.Path:
    recordings = sorted(path for path in src.glob("recording.*") if path.is_file())
    if len(recordings) != 1:
        msg = f"{src}: expected exactly one recording.<ext>, found {len(recordings)}"
        raise ValueError(msg)
    return recordings[0]


def render_audio(final: pathlib.Path, wav: pathlib.Path, midi: pathlib.Path) -> None:
    """Export the audio cross-check's evidence in a dedicated MuseScore launch.

    Raises:
        RenderFailedError: MuseScore left an output missing or empty.

    """
    outputs = [wav, midi]
    for out in outputs:
        out.unlink(missing_ok=True)
    with tempfile.TemporaryDirectory(prefix="audiocheck-") as folder:
        job = pathlib.Path(folder) / "render.json"
        job.write_text(json.dumps([{"in": str(final), "out": [str(out) for out in outputs]}]), encoding="utf-8")
        done = launch.heavy(
            [launch.mscore_command(), "-j", str(job)],
            render.JOB_SECONDS,
            check=True,
            env=launch.mscore_environment(),
        )
    missing = [str(out) for out in outputs if not out.is_file() or not out.stat().st_size]
    if missing:
        output = "\n".join(text.strip() for text in (done.stdout, done.stderr) if text.strip())
        msg = f"missing or empty {missing}: {output or 'MuseScore printed nothing'}"
        raise render.RenderFailedError(msg)


def audiocheck_findings(src: pathlib.Path, final: pathlib.Path, work: pathlib.Path) -> tuple[list[str], str]:
    command = audiocheck_command()
    if command is None:
        return [AUDIOCHECK_MISSING], ""
    recording = audio_recording(src)
    grid = src / "grid.txt"
    if not grid.is_file():
        return [f"{grid}: missing audio grid"], ""
    folder = work / f"{final.stem}-audiocheck"
    folder.mkdir(parents=True, exist_ok=True)
    wav, midi = folder / "rendered.wav", folder / "rendered.mid"
    render_audio(final, wav, midi)
    argv = [command, str(recording), str(grid), str(wav), str(midi)]
    try:
        done = launch.heavy(argv, AUDIOCHECK_SECONDS)
    except subprocess.TimeoutExpired as error:
        return [f"audiocheck timed out: {error}"], ""
    output = "\n".join(text.strip() for text in (done.stdout, done.stderr) if text.strip())
    if done.returncode:
        return [output or f"audiocheck exited {done.returncode} without output"], ""
    return [], f"audiocheck passed{': ' + output if output else ''}"


def homr_reading(src: pathlib.Path, page_no: int, work: pathlib.Path, command: str) -> pathlib.Path:
    """Homr's reading of 1 source page, cached by the source's own bytes.

    Returns:
        The path of the MusicXML reading.

    """
    digest = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
    folder = work / "homr" / digest
    folder.mkdir(parents=True, exist_ok=True)
    image = folder / f"page{page_no + 1}.png"
    result = image.with_suffix(".musicxml")
    if not result.exists():
        pymupdf.open(src)[page_no].get_pixmap(dpi=300).save(image)
        launch.heavy([command, image.name], HOMR_SECONDS, check=True, cwd=folder)
    return result


def homr_groups(src: pathlib.Path, score: Score) -> list[tuple[list[int], list[Bar]]]:
    """Pair the printed pages homr reads with the bars they hold.

    A PDF source pairs each page with its own bars; a writer's file has no pages, so every printed page pairs with
    the whole song, aligned once.

    Returns:
        Each group's page numbers and bars.

    """
    if src.suffix == WRITER_FILE:
        return [(list(range(len(pymupdf.open(printed(src))))), score.bars)]
    return [([at], [bar for bar in score.bars if bar.page == at]) for at in sorted({bar.page for bar in score.bars})]


def model_letters(bars: Iterable[Bar]) -> tuple[list[str], list[int]]:
    """Read model events by bar, staff, voice and onset.

    Returns:
        Note letters and their bar numbers.

    """
    letters: list[str] = []
    where: list[int] = []
    for bar in bars:
        events = (event for voice in all_voices(bar) for event in sorted(voice, key=lambda note: note.onset))
        for event in events:
            if event.heads and not event.grace:
                letters.append(event.heads[-1].step)
                where.append(bar.number)
    return letters, where


def homr_findings(src: pathlib.Path, score: Score, work: pathlib.Path) -> tuple[list[str], str]:
    command = homr_command()
    if command is None:
        return ["homr not found: install it or set MUSE_HOMR"], ""
    ours: list[str] = []
    where: list[int] = []
    theirs: list[str] = []
    page = printed(src)
    for pages, bars in homr_groups(src, score):
        letters, numbers = model_letters(bars)
        ours += letters
        where += numbers
        for page_no in pages:
            theirs += musicxml_letters(homr_reading(page, page_no, work, command))
    share, bars = agreement(ours, where, theirs)
    failures = [f"homr agrees on only {share:.0%} of notes"] if share < MIN_HOMR_AGREEMENT else []
    return failures, f"homr agrees on {share:.0%}; differs near bars {bars}"


def folder_problems(out: pathlib.Path, songs: list[Song]) -> list[str]:
    """Check that the sheets repo holds exactly the songs' folders, and each folder exactly its files.

    Returns:
        Every missing and every stray file.

    """
    wanted: set[str] = set()
    for song in songs:
        wanted |= song.files()
    held = {
        str(p.relative_to(out))
        for p in out.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(out).parts and p.name != ".DS_Store"
    }
    return [f"missing {name}" for name in sorted(wanted - held)] + [f"stray {name}" for name in sorted(held - wanted)]


def piano_problems(src: pathlib.Path, sheet: pathlib.Path) -> list[str]:
    """1 staff, notes only in the kept parts, every other rest hidden, every chord present.

    Returns:
        Every way the piano sheet departs from that.

    """
    original = decode(src)
    parts = piano.kept_parts(original)
    kept = {n for part in parts for n in range(part.first, part.last + 1)}
    root = scorefile.root_of(sheet)
    staves = scorefile.staves(root)
    problems = [f"{len(staves)} staves"] if len(staves) != 1 else []
    bars = scorefile.read(sheet)[0]
    if len(bars) != len(original.bars):
        problems.append(f"{len(bars)} bars, source has {len(original.bars)}")
    for number, (held, measure, bar) in enumerate(zip(bars, staves[0].findall("Measure"), original.bars, strict=False), 1):
        if held.pitches and number not in kept:
            problems.append(f"bar {number}: notes outside the kept parts")
        if number not in kept and any(rest.findtext("visible") != "0" for rest in measure.iter("Rest")):
            problems.append(f"bar {number}: rest not hidden")
        if len(held.chords) != len(bar.chords):
            problems.append(f"bar {number}: {len(held.chords)} chords, source has {len(bar.chords)}")
    return problems


def _guarded(failures: list[str], label: str, step: Callable[[], list[str]]) -> None:
    try:
        failures.extend(f"{label}: {problem}" for problem in step())
    except launch.MachineUnavailableError:
        raise
    except (
        port.DoesNotFitError,
        RuntimeError,
        OSError,
        TypeError,
        ValueError,
        AssertionError,
        LookupError,
        AttributeError,
    ) as error:
        launch.require_disk(error, pathlib.Path.cwd())
        failures.append(f"{label}: could not run: {str(error)[:160]}")


type Guard = Callable[[str, Callable[[], list[str]]], None]


def _score_file_checks(guarded: Guard, src: pathlib.Path, out: pathlib.Path, work: pathlib.Path, song: Song) -> None:
    guarded("verify", lambda: verify.check(src, out, work))
    guarded("navigate", lambda: navigate.check(src, out, work)[2])
    guarded("tone", lambda: inverse.check(src, out, work))
    guarded("chord beats", lambda: verify.chord_beat_problems(src, out / song.score_file))
    guarded("signs built in", lambda: scorefile.builtin_sign_problems(out / song.score_file))
    guarded("empty texts", lambda: scorefile.empty_text_problems(out / song.score_file))
    guarded("chord file", lambda: chordnames.chord_path_problems(out / song.score_file))


def _judge_pdf(guarded: Guard, notes: list[str], final: pathlib.Path, song: Song, wanted: int) -> None:
    short = final.stem.rsplit("-", 1)[-1]

    def signs() -> list[str]:
        printed = len(pdfcheck.sign_sizes(final)[0])
        return [f"{wanted} signs in the score, {printed} printed"] if printed < wanted else []

    guarded(f"pdf {short}", lambda: pdfcheck.all_problems(final, song.title))
    guarded(f"words {short}", lambda: verify.pdf_words_problems(final, song.title))
    guarded(f"pages {short}", lambda: port.balance_problems(final, line_starts(final)))
    guarded(f"signs {short}", signs)
    notes.append(f"{final.name}: {len(pymupdf.open(final))} pages")


def _ties(notes: list[str], out: pathlib.Path, song: Song, score: Score) -> list[str]:
    wrong: list[str] = []
    for final in sorted({out / song.original_pdf, out / song.tone_pdf}):
        starts = line_starts(final)
        bad, long_runs = port.tie_findings(starts, [port.tied_out(bar) for bar in score.bars])
        lengths = line_lengths(starts, len(score.bars))
        short = sum(1 for length in lengths if length <= port.SHORT_LINE_BARS)
        notes.append(f"{final.name}: {short} of {len(lengths)} lines hold 2 bars or fewer")
        wrong += port.short_line_problems([
            list(range(first, first + length)) for first, length in zip(starts, lengths, strict=True)
        ])
        notes.extend(long_runs)
        wrong += bad
    return wrong


def _even_bar_checks(guarded: Guard, src: pathlib.Path, out: pathlib.Path, work: pathlib.Path, song: Song) -> None:
    sheet = work / f"{song.name}-piano-final.mscz"
    guarded("piano", lambda: piano_problems(src, sheet))
    guarded("even bars piano", lambda: even_bars(src, sheet, out / song.piano_pdf, work, reduced=True))
    guarded(
        "even bars original",
        lambda: even_bars(src, out / song.score_file, out / song.original_pdf, work, reduced=False),
    )
    if song.direction:
        guarded(
            "even bars tone",
            lambda: even_bars(src, work / f"{song.name}-{port.TONE}.mscz", out / song.tone_pdf, work, reduced=False),
        )


def _line_checks(guarded: Guard, out: pathlib.Path, work: pathlib.Path, song: Song, score: Score) -> None:
    sheet = work / f"{song.name}-piano-final.mscz"
    guarded("chord spelling piano", lambda: spelling.problems(sheet))
    guarded("chord spelling original", lambda: spelling.problems(out / song.score_file))
    guarded("repeat edges piano", lambda: port.repeat_file_problems(sheet))
    guarded("repeat edges original", lambda: port.repeat_file_problems(out / song.score_file))
    if song.direction:
        guarded("chord spelling tone", lambda: spelling.problems(work / f"{song.name}-{port.TONE}.mscz"))
        guarded("repeat edges tone", lambda: port.repeat_file_problems(work / f"{song.name}-{port.TONE}.mscz"))
    guarded("line start piano", lambda: port.chord_starts(sheet, score))
    guarded("line start original", lambda: port.chord_starts(out / song.score_file, score))
    guarded("lone bar width piano", lambda: port.lone_bar_problems(sheet, measured(out / song.piano_pdf, work)))
    guarded(
        "lone bar width original",
        lambda: port.lone_bar_problems(out / song.score_file, measured(out / song.original_pdf, work)),
    )
    if song.direction:
        guarded("line start tone", lambda: port.chord_starts(work / f"{song.name}-{port.TONE}.mscz", score))
        guarded(
            "lone bar width tone",
            lambda: port.lone_bar_problems(work / f"{song.name}-{port.TONE}.mscz", measured(out / song.tone_pdf, work)),
        )
    guarded("chord seat piano", lambda: chordseat.problems(sheet, measured(out / song.piano_pdf, work)))
    guarded(
        "chord seat original",
        lambda: chordseat.problems(out / song.score_file, measured(out / song.original_pdf, work)),
    )
    if song.direction:
        guarded(
            "chord seat tone",
            lambda: chordseat.problems(work / f"{song.name}-{port.TONE}.mscz", measured(out / song.tone_pdf, work)),
        )


def _homr(notes: list[str], src: pathlib.Path, score: Score, work: pathlib.Path) -> list[str]:
    wrong, note = homr_findings(src, score, work)
    if note:
        notes.append(note)
    return wrong


def _audiocheck(notes: list[str], src: pathlib.Path, final: pathlib.Path, work: pathlib.Path) -> list[str]:
    wrong, note = audiocheck_findings(src, final, work)
    if note:
        notes.append(note)
    return wrong


def check_song(src: pathlib.Path, out: pathlib.Path, work: pathlib.Path) -> tuple[list[str], list[str]]:
    failures: list[str] = []
    notes: list[str] = []
    guarded = partial(_guarded, failures)
    info = song_of(src)
    if info.orchestral:
        return fullcheck.problems(src, out, work, info)
    score = decode(src)
    song = song_of(src, score)
    _score_file_checks(guarded, src, out, work, song)
    wanted = sum(bar.segno or bar.coda for bar in score.bars)
    for final in sorted({out / song.original_pdf, out / song.tone_pdf, out / song.piano_pdf}):
        guarded(f"bass {final.name}", partial(pdfcheck.bass_problems, final))
        _judge_pdf(guarded, notes, final, song, wanted)
    guarded("lines", partial(_ties, notes, out, song, score))
    _even_bar_checks(guarded, src, out, work, song)
    port.transpose_options(song)
    _line_checks(guarded, out, work, song, score)
    if src.suffix == ".audio":
        guarded("audiocheck", partial(_audiocheck, notes, src, out / song.score_file, work))
    else:
        guarded("homr", partial(_homr, notes, src, score, work))
    return failures, notes


def measured(pdf: pathlib.Path, work: pathlib.Path) -> pathlib.Path:
    """Copy a final PDF beside the program's measure positions for it, outside the sheets folder.

    Returns:
        The path of the copy.

    Raises:
        DoesNotFitError: No render that drew the PDF left measure positions for it.

    """
    folder = work / "measured"
    folder.mkdir(parents=True, exist_ok=True)
    copy = folder / pdf.name
    shutil.copyfile(pdf, copy)
    target = copy.with_suffix(".mpos")
    drawn = port.paired(work, pdf.name)
    if not port.pairs(drawn, pdf):
        msg = f"{pdf.name}: no measure positions from the render that drew it"
        raise port.DoesNotFitError(msg)
    shutil.copyfile(drawn, target)
    return copy


def even_bars(
    src: pathlib.Path,
    score_path: pathlib.Path,
    pdf: pathlib.Path,
    work: pathlib.Path,
    *,
    reduced: bool,
) -> list[str]:
    """Empty bars of 1 line are equal on every sheet: chord text never sets a width.

    Returns:
        Every uneven-bar problem.

    """
    score = decode(src)
    if reduced:
        piano.reduce(score)
    probe = measured(pdf, work)
    widened = (
        ({bar.number for bar in score.bars if len(bar.chords) > 1} | chord_bound_bars(score_path, probe))
        if mode.PRINT
        else set()
    )
    return chordseat.uneven(score_path, probe, {bar.number for bar in score.bars if piano.has_notes(bar)} | widened)


BARLINE_LEAD = 2.0


def chord_bound_bars(score_path: pathlib.Path, pdf: pathlib.Path) -> set[int]:
    """Find 1-based bars whose chords, never the line, set their width.

    A bar is found when its chords leave a gap within the even-bars tolerance of the clear chord gap,
    between 2 of their own chords or before the next bar's first.

    Returns:
        The 1-based numbers of those bars.

    """
    text = chordseat.score_text(score_path)[1]
    rows = [row for row, chords in zip(chordseat.bar_rows(text), chordseat.rows_of(text), strict=True) if chords]
    found = set()
    lines: list[chordseat.LineRecord] = chordseat.matched(text, pdf)
    for row, line in zip(rows, lines, strict=False):
        edges = [line["opening"], *line["bars"]]
        if len(edges) - 1 != len(row):
            continue
        boxes = sorted(zip(line["lefts"], line["rights"], strict=True))
        clear = chordseat.CHORD_GAP * line["size"]
        for at, bar in enumerate(row[:-1]):
            mine = [box for box in boxes if edges[at] - BARLINE_LEAD <= box[0] < edges[at + 1] - BARLINE_LEAD]
            after = [box for box in boxes if edges[at + 1] - BARLINE_LEAD <= box[0] < edges[at + 2] - BARLINE_LEAD][:1]
            chain = mine + after
            gaps = [nxt[0] - box[1] for box, nxt in itertools.pairwise(chain)]
            if mine and gaps and min(gaps) <= clear + chordseat.EQUAL_TOLERANCE:
                found.add(bar)
    return found


def gate_key(src: pathlib.Path) -> str:
    """Build the key a gate pass is recorded under: the source, the code and the private lists it judges against.

    Returns:
        The cache key.

    """
    private = launch.require_private()
    lists = "".join(
        buildcache.file_digest(path)
        for path in sorted(private.glob("*.txt")) + sorted(private.glob("*.json"))
        if path.is_file()
    )
    if src.suffix != ".audio":
        return buildcache.key_of(src, repr(song_of(src)), buildcache.code_files(), lists)
    checker = audiocheck_identity()
    evidence = repr([
        (str(path.relative_to(src)), buildcache.file_digest(path)) for path in sorted(src.rglob("*")) if path.is_file()
    ])
    extra = repr(("audio", lists, evidence, checker))
    return buildcache.key_of(audio_recording(src), repr(song_of(src)), buildcache.code_files(), extra)


def cached_check(src: pathlib.Path, out: pathlib.Path, work: pathlib.Path) -> tuple[list[str], list[str], bool]:
    """Check 1 song, reusing a recorded pass.

    A pass stays valid while the source, code, style, private lists and every checked file are unchanged;
    a failure is always re-run.

    Returns:
        The failures, the notes, and whether the recorded pass was reused.

    """
    info = song_of(src)
    outputs = sorted(path for path in (out / info.name).iterdir() if path.is_file()) + (
        [] if info.orchestral else [work / f"{info.name}-piano-final.mscz"]
    )
    if not info.orchestral and info.direction:
        outputs.append(work / f"{info.name}-{port.TONE}.mscz")
    key = gate_key(src)
    state = buildcache.load(info.name)
    if buildcache.fresh(state.get("gate"), key, outputs, root=out):
        return [], list(state["gate"]["notes"]), True
    failures, notes = check_song(src, out, work)
    state = buildcache.load(info.name)
    state.pop("gate", None)
    if not failures:
        state["gate"] = buildcache.record(key, outputs, notes=notes, root=out)
    buildcache.save(info.name, state)
    return failures, notes, False


@functools.cache
def chord_name_problems(work: pathlib.Path) -> list[str]:
    """Every short spelling plays as proved, and transposes, with the sheets' own style; checked once per process.

    Returns:
        Every playback and transposition problem.

    """
    style = port.styled(work, "chord-check.mss", "x", port.Sizing(1.5, 11.0))
    program = launch.mscore_command()
    return [
        *chordnames.playback_problems(program, style, work, run=chordnames.checked_run),
        *chordnames.transposes(program, style, work, chordnames.checked_run),
    ]


def verdicts(
    src_dir: pathlib.Path,
    out: pathlib.Path,
    work: pathlib.Path,
    names: tuple[str, ...] = (),
) -> dict[str, list[str]]:
    """Each song folder's own failures, its files included.

    Returns:
        The failures of each song folder, by song name.

    Raises:
        MachineUnavailableError: a tool the gate runs cannot start or the machine refuses it, which no song causes.

    """
    work.mkdir(parents=True, exist_ok=True)
    found: dict[str, list[str]] = {}
    chord_trouble = chord_name_problems(work)
    for src in sources(src_dir):
        info = song_of(src)
        if names and info.name not in names:
            continue
        files = info.files()
        folder = out / info.name
        held = (
            {f"{info.name}/{p.name}" for p in folder.iterdir() if p.is_file() and p.name != ".DS_Store"}
            if folder.exists()
            else set()
        )
        found[info.name] = [f"missing {name}" for name in sorted(files - held)] + [
            f"stray {name}" for name in sorted(held - files)
        ]
        if not found[info.name]:
            try:
                found[info.name] = chord_trouble + cached_check(src, out, work)[0]
            except launch.MachineUnavailableError:
                raise
            except (
                port.DoesNotFitError,
                RuntimeError,
                OSError,
                TypeError,
                ValueError,
                AssertionError,
                LookupError,
                AttributeError,
            ) as error:
                launch.require_disk(error, work)
                found[info.name] = [f"refused: {error}"]
        sys.stdout.write(f"{info.name}: {len(found[info.name])} failures\n")
        for failure in found[info.name]:
            sys.stdout.write(f"  FAIL: {failure}\n")
        sys.stdout.flush()
    return found


def require_gate_tools(found: list[pathlib.Path] | None) -> None:
    """Refuse a gate run missing a tool its songs need; unnamed songs mean any kind may run, so every kind's tools."""
    required: list[tuple[str, str | None]] = []
    if found is None or any(src.suffix != ".audio" for src in found):
        required.append(("homr", homr_command()))
    required.append(("pdftotext", toolpath.which("pdftotext")))
    if found is None or any(src.suffix == ".audio" for src in found):
        required.append(("audiocheck", audiocheck_command()))
    launch.require_tools(*required)


def main() -> None:
    launch.ignore_terminal_stops()
    launch.require_private()
    launch.require_mscore()
    args = launch.arguments(0, "python -m muse.gate <source folders> <sheets folder> <work folder> [song names]")
    wanted = args[3:]
    found = (
        [src for src in sources(pathlib.Path(args[0])) if not wanted or src.stem.rsplit("-", 1)[0] in wanted]
        if len(args) >= REQUIRED_ARGS
        else []
    )
    require_gate_tools(found if len(args) >= REQUIRED_ARGS else None)
    args = launch.arguments(3, "python -m muse.gate <source folders> <sheets folder> <work folder> [song names]")
    src_dir, out, work = map(pathlib.Path, args[:3])
    buildcache.require_own_state(out)
    work.mkdir(parents=True, exist_ok=True)
    total = 0
    trouble = folder_problems(out, [song_of(src) for src in sources(src_dir)])
    for problem in trouble:
        sys.stdout.write(f"  FAIL: folders: {problem}\n")
    total += len(trouble)
    for src in found:
        began = time.monotonic()
        try:
            failures, notes, cached = cached_check(src, out, work)
        except (
            port.DoesNotFitError,
            RuntimeError,
            OSError,
            TypeError,
            ValueError,
            AssertionError,
            LookupError,
            AttributeError,
        ) as error:
            failures, notes, cached = [f"refused: {error}"], [], False
        elapsed = time.monotonic() - began
        sys.stdout.write(f"{src.stem}: {len(failures)} failures {elapsed:.1f}s{' cached' if cached else ''}\n")
        for note in notes:
            sys.stdout.write(f"  note: {note}\n")
        for failure in failures:
            sys.stdout.write(f"  FAIL: {failure}\n")
        total += len(failures)
    sys.stdout.write(f"failures {total}\n")
    raise SystemExit(1 if total else 0)


if __name__ == "__main__":
    main()
