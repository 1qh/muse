"""Practice workers overlap and own every native export path."""

import json
import pathlib
import subprocess
import threading
from typing import TYPE_CHECKING

import pytest

from muse import launch, practice

if TYPE_CHECKING:
    from collections.abc import Callable

SONGS = ("First", "Second", "Third")
WORKERS = len(SONGS)
WAIT_SECONDS = 5


@pytest.fixture
def practice_cli(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    private_env: pathlib.Path,
) -> pathlib.Path:
    """Supply three songs sharing a source score and isolated final outputs.

    Returns:
        The directory containing final videos.

    """
    assert private_env.is_dir()
    score = tmp_path / "shared.mscz"
    score.write_bytes(b"score")
    videos = tmp_path / "videos"
    shared_temp = tmp_path / "shared-temp"
    shared_temp.mkdir()
    monkeypatch.setenv(launch.SLOTS_VARIABLE, str(WORKERS))
    monkeypatch.setattr(practice.sys, "argv", ["practice", str(tmp_path), str(tmp_path), str(videos), *SONGS])
    monkeypatch.setattr(launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(launch, "require_mscore", lambda: None)
    monkeypatch.setattr(launch, "mscore_command", lambda: "/Apps/MuseScoreLite")
    monkeypatch.setattr(launch, "mscore_environment", lambda: {"TMPDIR": str(shared_temp), "KEEP": "value"})
    monkeypatch.setattr(practice, "find_source", lambda _folders, name: pathlib.Path(name))
    monkeypatch.setattr(practice, "song_of", lambda path: path)
    monkeypatch.setattr(
        practice,
        "entries",
        lambda name, _work, output: [{"in": str(score), "out": str(output / f"{name}.mp4")}],
    )
    monkeypatch.setattr(practice, "mean_audio", lambda *_args: -20.0)
    return videos


def test_all_song_exports_start_before_any_finishes(
    monkeypatch: pytest.MonkeyPatch,
    practice_cli: pathlib.Path,
) -> None:
    """Three native exports must enter together; a serial loop breaks the barrier."""
    started = threading.Barrier(WORKERS, timeout=WAIT_SECONDS)

    def heavy(argv: list[str], _timeout: launch.Stall, **_kwargs: object) -> None:
        entries = json.loads(pathlib.Path(argv[-1]).read_text(encoding="utf-8"))
        assert len(entries) == 1
        started.wait()
        pathlib.Path(entries[0]["out"]).write_bytes(b"video")

    monkeypatch.setattr(launch, "heavy", heavy)
    practice.main()
    assert sorted(path.name for path in practice_cli.iterdir()) == [f"{name}.mp4" for name in SONGS]


def test_song_workers_isolate_score_output_temp_and_progress(
    monkeypatch: pytest.MonkeyPatch,
    practice_cli: pathlib.Path,
) -> None:
    """Concurrent native saves and progress checks cannot share another worker's paths."""
    ready = threading.Barrier(WORKERS, timeout=WAIT_SECONDS)
    saved = threading.Barrier(WORKERS, timeout=WAIT_SECONDS)
    paths: list[tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path]] = []
    readings: list[Callable[[], int]] = []
    lock = threading.Lock()

    def heavy(argv: list[str], timeout: launch.Stall, *, cwd: pathlib.Path, env: dict[str, str], check: bool) -> None:
        job = pathlib.Path(argv[-1])
        entry = json.loads(job.read_text(encoding="utf-8"))[0]
        score, output = pathlib.Path(entry["in"]), pathlib.Path(entry["out"])
        temporary = pathlib.Path(env["TMPDIR"])
        assert score.read_bytes() == b"score"
        assert check
        assert env["KEEP"] == "value"
        assert temporary.is_dir()
        assert output.parent != practice_cli
        assert cwd == job.parent
        staging = score.parent / "_saving"
        staging.mkdir()
        native = staging / "score.mscx"
        native.write_bytes(output.name.encode())
        with lock:
            paths.append((score.parent, output.parent, temporary, job))
            readings.append(timeout.reading)
        ready.wait()
        assert native.read_bytes() == output.name.encode()
        if output.name == "First.mp4":
            output.write_bytes(b"video")
        saved.wait()
        assert timeout.reading() == (len(b"scorevideo") if output.name == "First.mp4" else len(b"score"))
        output.write_bytes(b"video")

    monkeypatch.setattr(launch, "heavy", heavy)
    practice.main()
    assert len(paths) == WORKERS
    assert len(readings) == WORKERS
    for index in range(len(paths[0])):
        assert len({group[index] for group in paths}) == WORKERS
    assert all(not path.exists() for group in paths for path in group)
    assert all((practice_cli / f"{name}.mp4").read_bytes() == b"video" for name in SONGS)


def test_failed_export_preserves_existing_video(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """An interrupted staged export leaves the delivered file intact and removes temporary files."""
    score, video = tmp_path / "score.mscz", tmp_path / "song.mp4"
    score.write_bytes(b"score")
    video.write_bytes(b"previous")

    def heavy(argv: list[str], _timeout: launch.Stall, **_kwargs: object) -> None:
        entry = json.loads(pathlib.Path(argv[-1]).read_text(encoding="utf-8"))[0]
        pathlib.Path(entry["out"]).write_bytes(b"partial")
        raise subprocess.CalledProcessError(1, argv)

    monkeypatch.setattr(launch, "heavy", heavy)
    with pytest.raises(subprocess.CalledProcessError):
        practice.export([{"in": str(score), "out": str(video)}], "/Apps/MuseScoreLite", tmp_path)
    assert video.read_bytes() == b"previous"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["score.mscz", "song.mp4"]
