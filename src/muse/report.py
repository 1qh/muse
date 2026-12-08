"""Print each bar's reading and flags with its PDF or audio provenance.

usage: python -m muse.report <source>
"""

from __future__ import annotations

import pathlib
import sys
from fractions import Fraction

from muse import launch
from muse.song import decode


def lines(src: pathlib.Path) -> list[str]:
    """Read a PDF or audio source and describe its bars.

    Returns:
        Bar contents, flags and totals with source provenance.

    """
    score = decode(src)
    result = []
    for bar in score.bars:
        rows = []
        for index, voices in enumerate([bar.voices, *(staff.voices for staff in bar.others)]):
            name = chr(ord("A") + index)
            for voice in voices:
                total = sum((e.length for e in voice), Fraction(0))
                ok = "" if total == bar.length else f"!{total}"
                rows.append(
                    name
                    + ok
                    + " "
                    + " ".join(
                        (
                            "+".join(h.step + {-1: "b", 1: "#", 0: ""}[h.alter] + str(h.octave) for h in e.heads)
                            or ("H" if e.hidden else "r")
                        )
                        + ":"
                        + str(e.length)
                        for e in voice
                    ),
                )
        chords = " ".join(
            c.root + {-1: "b", 1: "#", 0: ""}[c.root_alter] + c.kind + ("/" + c.bass if c.bass not in {None, ""} else "")
            for c in bar.chords
        )
        origin = f"audio:{src.name}/grid.txt" if src.suffix == ".audio" else f"p{bar.page}"
        result.append(f"{bar.number} {origin} len={bar.length} [{chords}] " + " || ".join(rows))
    result.extend(f"FLAG {flag.bar} {flag.message}" for flag in score.flags)
    result.append(f"bars {len(score.bars)} flags {len(score.flags)}")
    return result


def main() -> None:
    """Print the reading of the supplied PDF or audio folder."""
    launch.ignore_terminal_stops()
    args = launch.arguments(1, "python -m muse.report <source>", 1)
    sys.stdout.write("\n".join(lines(pathlib.Path(args[0]))) + "\n")


if __name__ == "__main__":
    main()
