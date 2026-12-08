"""Everything that fails in seconds, before any build: code checks stop the chain, a song's own failure stops that song.

usage: python -m muse.preflight <sources>
"""

from __future__ import annotations

import pathlib
import subprocess
import sys
from typing import TYPE_CHECKING

from muse import buildcache, launch, oracle, piano
from muse.song import decode, is_orchestral, orchestra_of, song_of, sources

if TYPE_CHECKING:
    from collections.abc import Callable

CODE_CHECKS = (
    ("tests", (sys.executable, "-m", "pytest", "-q", "-x")),
    ("lint", (sys.executable, "-m", "ruff", "check", "-q", "src", "tests")),
    ("types", (sys.executable, "-m", "mypy", "src")),
    ("control anchors", (sys.executable, "tests/mutate.py", "--anchors")),
)
_PREFLIGHT_ERRORS = (Exception,)


def _checked_problem(src: pathlib.Path) -> str:
    if is_orchestral(src):
        orchestra_of(src)
        buildcache.key_of(src, repr(song_of(src)), buildcache.code_files())
        return ""
    score = decode(src)
    info = song_of(src, score)
    source = src
    files = buildcache.code_files()
    if src.suffix == ".audio":
        recordings = sorted(path for path in src.glob("recording.*") if path.is_file() and path.suffix != ".")
        if not recordings:
            return f"{src.name}: missing recording.<ext>"
        source = recordings[0]
        files += sorted(path for path in src.rglob("*") if path.is_file())
        files.append(src.parent / "titles.json")
    buildcache.key_of(source, repr(info), files)
    if not piano.parts(score):
        return "no piano part resolved"
    lost = oracle.problems(src, score, info.title)
    if lost:
        return lost[0]
    return ""


def song_problem(src: pathlib.Path) -> str:
    """Why a source cannot be built, or an empty string: decode, song key, tone, piano parts.

    Returns:
        The first problem found, or an empty string.

    """
    try:
        return _checked_problem(src)
    except _PREFLIGHT_ERRORS as error:
        return f"{type(error).__name__}: {str(error)[:200]}"


def code_problems(check: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run) -> list[str]:
    """Run the code checks; the first failing code check stops the rest.

    Returns:
        The failing check's label and output tail, or an empty list.

    """
    for label, command in CODE_CHECKS:
        done = check(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
        if done.returncode:
            return [f"{label}: {(done.stdout + done.stderr)[-600:]}"]
    return []


def main() -> None:
    launch.ignore_terminal_stops()
    launch.require_private()
    launch.require_tools(("python", sys.executable))
    args = launch.arguments(1, "python -m muse.preflight <sources>", 1)
    bad = {src.stem: found for src in sources(pathlib.Path(args[0])) if (found := song_problem(src))}
    for song, reason in bad.items():
        sys.stdout.write(f"blocked {song}: {reason}\n")
    code = code_problems()
    for problem in code:
        sys.stdout.write(f"code: {problem}\n")
    sys.stdout.write(("ok" if not bad and not code else f"code failures {len(code)}, songs blocked {len(bad)}") + "\n")
    raise SystemExit(2 if code else 1 if bad else 0)


if __name__ == "__main__":
    main()
