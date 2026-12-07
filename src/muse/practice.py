"""Export each song's practice video through MuseScoreLite's own practice view mode, from its favourite-key final score.

usage: python -m muse.practice <sources joined with :> <work> <videos> <song>...
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import sys
import tempfile
from typing import TYPE_CHECKING

from muse import launch, port, status, toolpath
from muse.song import song_of, sources

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from muse.song import Song

PRACTICE_STALL_SECONDS = 300
ARGC = 5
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
    """Build 1 song's job entries: its favourite key, and its original key too when the favourite is transposed.

    Returns:
        The job entries, each naming its score, its video and any transpose options.

    """
    variant, size = status.favourite_size(song.name)
    built: list[dict[str, object]] = [
        {"in": str(final_score(work, song.name, variant, size)), "out": str(videos / f"{song.name}-{song.tone}.mp4")},
    ]
    options = port.transpose_options(song) if variant == "tone" else None
    if options:
        built[0]["transpose"] = options
        original = status.chosen_size(song.name, "original")
        built.append({
            "in": str(final_score(work, song.name, "original", original)),
            "out": str(videos / f"{song.name}-{song.source_key}.mp4"),
        })
    return built


def main() -> None:
    """Write 1 job for every named song and run it once through the app's practice view mode."""
    launch.ignore_terminal_stops()
    launch.require_private()
    launch.require_mscore()
    if len(sys.argv) < ARGC:
        sys.stderr.write("usage: python -m muse.practice <sources joined with :> <work> <videos> <song>...\n")
        sys.exit(2)
    folders = [pathlib.Path(f) for f in sys.argv[1].split(":")]
    work, videos = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
    names = sys.argv[4:]
    videos.mkdir(parents=True, exist_ok=True)
    made = [one for name in names for one in entries(song_of(find_source(folders, name)), work, videos)]
    app = launch.mscore_command()
    with tempfile.TemporaryDirectory(prefix="practice-") as folder:
        job = pathlib.Path(folder) / "practice.json"
        job.write_text(json.dumps(made), encoding="utf-8")
        launch.heavy(
            [app, "--view-mode", "practice", "-j", str(job)],
            PRACTICE_STALL_SECONDS,
            check=True,
            env=launch.mscore_environment(),
            progress=lambda: written(videos),
        )
    verify_audio([pathlib.Path(str(one["out"])) for one in made], app)


if __name__ == "__main__":
    main()
