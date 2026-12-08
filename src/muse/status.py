"""Published state per song, read from the sheets repo's HEAD and the build records, never recalled.

usage: python -m muse.status <sources> <sheets>
"""

from __future__ import annotations

import hashlib
import pathlib
import sys

from muse import build, buildcache, gate, launch, toolpath
from muse.song import song_of, sources

SONG_COLUMN = 22


def favourite_size(name: str) -> tuple[str, float]:
    """Read the favourite sheet's chosen variant and size from its status records.

    Returns:
        The tone variant when recorded, otherwise the original, and its chosen size.

    """
    variant = "tone" if "tone" in buildcache.load(name) else "original"
    return variant, chosen_size(name, variant)


def chosen_size(name: str, variant: str) -> float:
    """Read 1 sheet's chosen size from its song's status records.

    Returns:
        The size its layout decision chose.

    Raises:
        ValueError: the sheet has no recorded layout decision.

    """
    entry = buildcache.load(name).get(variant)
    decision = None if entry is None else entry.get("decision")
    if decision is None:
        message = f"{name}: no chosen size for {variant}"
        raise ValueError(message)
    return decision["spatium"]


def blob(out: pathlib.Path, name: str) -> bytes | None:
    git = toolpath.which("git")
    try:
        return launch.checked([git or "git", "-C", str(out), "show", f"HEAD:{name}"], None).stdout
    except launch.FailedRunError:
        return None


def main() -> None:
    launch.ignore_terminal_stops()
    launch.require_private()
    launch.require_tools(("git", toolpath.which("git")))
    src_dirs, out = map(pathlib.Path, launch.arguments(2, "python -m muse.status <sources> <sheets>", 2))
    current = stale = missing = 0
    for src in sources(src_dirs):
        if src.suffix == ".audio" and gate.audiocheck_command() is None:
            raise SystemExit(gate.AUDIOCHECK_MISSING)
        info = song_of(src)
        state = buildcache.load(info.name)
        verdicts = []
        for variant, entry in sorted(state.items()):
            decision = entry.get("decision")
            recorded = entry["outputs"]
            delivered = {path: digest for path, digest in recorded.items() if pathlib.Path(path).parent.name == info.name}
            pushed = bool(delivered) and all(
                (data := blob(out, "/".join(pathlib.Path(path).parts[-2:]))) is not None
                and hashlib.sha256(data).hexdigest() == digest
                for path, digest in delivered.items()
            )
            wanted = gate.gate_key(src) if variant == "gate" else build.variant_key(src, variant)
            ok = entry.get("key") == wanted and pushed
            size = f":{decision['spatium']}x{decision['pages']}p" if decision is not None and "pages" in decision else ""
            verdicts.append(f"{variant}:{'current' if ok else 'stale'}{size}")
            current += ok
            stale += not ok
        if not state:
            missing += 1
        sys.stdout.write(info.name.ljust(SONG_COLUMN) + " " + (" ".join(verdicts) or "never built") + "\n")
    sys.stdout.write(f"sheets current {current}, stale {stale}, songs never built {missing}\n")


if __name__ == "__main__":
    main()
