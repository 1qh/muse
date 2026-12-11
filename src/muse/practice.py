"""Export each song's practice video through MuseScoreLite's own practice view mode, from its favourite-key final score.

usage: python -m muse.practice <sources joined with :> <work> <videos> <song>...
"""

from __future__ import annotations

import json
import math
import os
import pathlib
import re
import shutil
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from muse import launch, port, status, toolpath
from muse.song import song_of, sources

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from muse.song import Song

PRACTICE_STALL_SECONDS = 300
PRACTICE_WORKERS = 4
SILENT_DB = -60.0
AUDIO_SECONDS_PER_VIDEO = 600
MEAN_VOLUME = re.compile(rb"mean_volume:\s*(-?\d+(?:\.\d+)?|-inf)\s+dB")


def mean_audio(
    video: pathlib.Path,
    runner: Callable[[list[str], float | None], subprocess.CompletedProcess[bytes]] = launch.checked,
) -> float | None:
    """Measure a video's mean audio level, or return none when ffmpeg reports no level.

    Returns:
        The mean level in dB, when reported.

    Raises:
        SystemExit: ffmpeg is absent.

    """
    command = toolpath.which("ffmpeg")
    if command is None:
        msg = "ffmpeg is missing: install ffmpeg to check practice video audio"
        raise SystemExit(msg)
    done = runner(
        [command, "-v", "info", "-i", str(video), "-af", "volumedetect", "-vn", "-f", "null", "-"],
        AUDIO_SECONDS_PER_VIDEO,
    )
    found = MEAN_VOLUME.search(done.stderr)
    return float(found[1]) if found else None


def verify_audio(
    videos: list[pathlib.Path],
    app: str,
    runner: Callable[[list[str], float | None], subprocess.CompletedProcess[bytes]] = launch.checked,
) -> None:
    """Print passing video paths and refuse every silent or unmeasurable export together.

    Raises:
        SystemExit: an export is silent or has no measured level.

    """
    refused: list[str] = []
    for video in videos:
        level = mean_audio(video, runner)
        if level is None or level < SILENT_DB:
            shown = "mean_volume missing" if level is None else f"{level:.1f} dB"
            refused.append(f"{video}: {shown}")
        else:
            sys.stdout.write(f"{video}\n")
    if refused:
        msg = f"practice audio refused (MUSE_MSCORE={app}): " + "; ".join(refused)
        raise SystemExit(msg)


def written(folder: pathlib.Path) -> int:
    """Count the bytes every file in the videos folder holds: an export writes its video and audio there as it goes.

    Returns:
        The folder's total file size in bytes.

    """
    return sum(path.stat().st_size for path in folder.iterdir() if path.is_file())


def find_source(folders: list[pathlib.Path], name: str) -> pathlib.Path:
    """Find a song's PDF or audio readings folder through common source discovery.

    Returns:
        The source named for the song.

    Raises:
        FileNotFoundError: no folder holds a source for the song.

    """
    for source in sources(pathlib.Path(os.pathsep.join(str(folder) for folder in folders))):
        if source.stem.rsplit("-", 1)[0] == name:
            return source
    msg = f"{name}: no source in {[str(f) for f in folders]}"
    raise FileNotFoundError(msg)


def final_score(work: pathlib.Path, name: str, variant: str, size: float) -> pathlib.Path:
    """Name 1 sheet's final score and refuse it when absent.

    Returns:
        The final score's path.

    Raises:
        FileNotFoundError: the final score is absent.

    """
    final = work / f"{name}-{variant}-{size:g}-final.mscz"
    if not final.exists():
        msg = f"{name}: no final score {final}"
        raise FileNotFoundError(msg)
    return final


def entries(song: Song, work: pathlib.Path, videos: pathlib.Path) -> list[dict[str, object]]:
    """Build 1 song's job entry: its favourite key alone.

    Returns:
        The job entries, each naming its score, its video and any transpose options.

    """
    variant, size = status.favourite_size(song.name)
    built: dict[str, object] = {
        "in": str(final_score(work, song.name, variant, size)),
        "out": str(videos / f"{song.name}-{song.tone}.mp4"),
    }
    options = port.transpose_options(song) if variant == "tone" else None
    if options:
        built["transpose"] = options
    return [built]


def vocal_entries(name: str, work: pathlib.Path, videos: pathlib.Path) -> list[dict[str, object]]:
    """Build one manifest-backed vocal job from the favourite final score.

    Returns:
        The vocal job, including its requested transpose.

    Raises:
        SystemExit: the manifest lacks one matching favourite score.

    """
    manifest = json.loads(pathlib.Path(os.environ["MUSE_VOCAL_MANIFEST"]).read_text(encoding="utf-8"))
    if not isinstance(manifest, list):
        msg = "vocal manifest must contain a list"
        raise SystemExit(msg)
    matches = [row for row in manifest if isinstance(row, dict) and row.get("name") == name]
    if len(matches) != 1:
        msg = f"{name}: expected one manifest row"
        raise SystemExit(msg)
    row = matches[0]
    variant, size = status.favourite_size(name)
    score = final_score(work, name, variant, size)
    if str(score) != row["score"]:
        msg = f"{name}: manifest differs from favourite final score"
        raise SystemExit(msg)
    built: dict[str, object] = {"in": str(score), "out": str(videos / f"{name}-{row['target_key']}-vocal.mp4")}
    if row["transpose"] is not None:
        built["transpose"] = row["transpose"]
    return [built]


def vocal_mixes(made: list[dict[str, object]]) -> dict[str, dict[str, object]]:
    """Read strict native mix entries before launching the app.

    Returns:
        Validated mixes keyed by output path.

    Raises:
        SystemExit: a stem, numeric gain or output entry is missing or invalid.

    """
    configured = json.loads(pathlib.Path(os.environ["MUSE_VOCAL_MIXES"]).read_text(encoding="utf-8"))
    if not isinstance(configured, dict):
        msg = "vocal mixes must contain an object"
        raise SystemExit(msg)
    mixes: dict[str, dict[str, object]] = {}
    for one in made:
        target = str(one["out"])
        mix = configured.get(target)
        if not isinstance(mix, dict):
            msg = f"vocal mix entry missing or invalid: {target}"
            raise SystemExit(msg)
        stem, gain = mix.get("file"), mix.get("gain_db")
        if (
            not isinstance(stem, str)
            or not pathlib.Path(stem).is_file()
            or isinstance(gain, bool)
            or not isinstance(gain, (int, float))
            or not math.isfinite(gain)
        ):
            msg = f"vocal file and finite gain are required: {target}"
            raise SystemExit(msg)
        mixes[target] = mix
    return mixes


def export(made: list[dict[str, object]], app: str, videos: pathlib.Path) -> None:
    """Export one song with private score, video and temporary paths through shared launch admission."""
    mixes = vocal_mixes(made) if "MUSE_VOCAL_MIXES" in os.environ else None
    with tempfile.TemporaryDirectory(prefix="practice-", dir=videos.resolve()) as folder:
        stage = pathlib.Path(folder)
        temporary = stage / "tmp"
        temporary.mkdir()
        staged = []
        for index, one in enumerate(made):
            source = pathlib.Path(str(one["in"]))
            target = stage / str(index)
            target.mkdir()
            score = target / source.name
            shutil.copyfile(source, score)
            staged.append({**one, "in": str(score), "out": str(target / pathlib.Path(str(one["out"])).name)})
        job = stage / "practice.json"
        job.write_text(json.dumps(staged), encoding="utf-8")
        environment = {**launch.mscore_environment(), "TMPDIR": str(temporary)}
        if mixes is not None:
            config = stage / "vocal-mixes.json"
            config.write_text(
                json.dumps({str(ready["out"]): mixes[str(one["out"])] for one, ready in zip(made, staged, strict=True)}),
                encoding="utf-8",
            )
            environment["MUSE_VOCAL_MIXES"] = str(config)
        destinations = [pathlib.Path(str(one["out"])).parent for one in staged]
        launch.heavy(
            [app, "--view-mode", "practice", "-j", str(job)],
            launch.Stall(PRACTICE_STALL_SECONDS, lambda: sum(written(destination) for destination in destinations)),
            check=True,
            cwd=stage,
            env=environment,
        )
        for one, ready in zip(made, staged, strict=True):
            pathlib.Path(str(ready["out"])).replace(pathlib.Path(str(one["out"])))


def worker_count(total: int) -> int:
    """Choose practice workers within the build's launch budget.

    Returns:
        The explicit launch share, or the measured default, bounded by song count.

    """
    budget = launch.slots()
    if bool(os.environ.get(launch.SLOTS_VARIABLE)):
        return min(total, budget)
    return min(total, budget, PRACTICE_WORKERS)


def main() -> None:
    """Export songs concurrently through the app's practice view mode and shared launch admission.

    Raises:
        SystemExit: vocal manifest and mix configuration are not both supplied.

    """
    launch.ignore_terminal_stops()
    launch.require_private()
    launch.require_mscore()
    args = launch.arguments(4, "python -m muse.practice <sources joined with :> <work> <videos> <song>...")
    folders = [pathlib.Path(f) for f in args[0].split(":")]
    work, videos = pathlib.Path(args[1]), pathlib.Path(args[2])
    names = list(dict.fromkeys(args[3:]))
    vocal = "MUSE_VOCAL_MANIFEST" in os.environ
    if vocal != ("MUSE_VOCAL_MIXES" in os.environ):
        msg = "vocal practice requires both MUSE_VOCAL_MANIFEST and MUSE_VOCAL_MIXES"
        raise SystemExit(msg)
    videos.mkdir(parents=True, exist_ok=True)
    made = (
        [vocal_entries(name, work, videos) for name in names]
        if vocal
        else [entries(song_of(find_source(folders, name)), work, videos) for name in names]
    )
    app = launch.mscore_command()
    with ThreadPoolExecutor(max_workers=worker_count(len(made))) as workers:
        futures = [workers.submit(export, group, app, videos) for group in made]
        for future in futures:
            future.result()
    verify_audio([pathlib.Path(str(one["out"])) for group in made for one in group], app)


if __name__ == "__main__":
    main()
