"""Which scores each song's practice videos are made from."""

import json
import pathlib
import re
import subprocess
from collections.abc import Callable

import pytest

from muse import launch, practice, status, toolpath
from muse.song import Song

TONE_SIZE = 1.25
ORIGINAL_SIZE = 1.15
G_FIFTHS = 1


def song(direction: str) -> Song:
    """Build a song moving from A to G, or staying put.

    Returns:
        The song.

    """
    return Song("Song", "A", 3, "G", G_FIFTHS, direction, -2, "Song")


def sizes(favourite: str) -> tuple[object, object]:
    """Fake the build records' size readers for a song whose favourite sheet is the given variant.

    Returns:
        The favourite reader and the per-variant reader.

    """
    chosen = {"tone": TONE_SIZE, "original": ORIGINAL_SIZE}

    def favourite_size(_name: str) -> tuple[str, float]:
        return favourite, chosen[favourite]

    def chosen_size(_name: str, variant: str) -> float:
        return chosen[variant]

    return favourite_size, chosen_size


def test_a_transposed_song_gets_its_favourite_key_alone(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A tone sheet is moved by the song's own options, and no original-key video is made beside it."""
    favourite_size, chosen_size = sizes("tone")
    monkeypatch.setattr(status, "favourite_size", favourite_size)
    monkeypatch.setattr(status, "chosen_size", chosen_size)
    tone = tmp_path / "Song-tone-1.25-final.mscz"
    original = tmp_path / "Song-original-1.15-final.mscz"
    tone.write_bytes(b"")
    original.write_bytes(b"")
    made = practice.entries(song("down"), tmp_path, tmp_path / "videos")
    assert [entry["in"] for entry in made] == [str(tone)]
    assert [entry["out"] for entry in made] == [str(tmp_path / "videos" / "Song-G.mp4")]
    transpose = made[0]["transpose"]
    assert isinstance(transpose, dict)
    assert transpose["targetKey"] == G_FIFTHS
    assert transpose["direction"] == "down"


def test_a_song_already_in_its_favourite_key_gets_1_video(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """An original sheet that already is the favourite key goes as it is, once."""
    favourite_size, chosen_size = sizes("original")
    monkeypatch.setattr(status, "favourite_size", favourite_size)
    monkeypatch.setattr(status, "chosen_size", chosen_size)
    (tmp_path / "Song-original-1.15-final.mscz").write_bytes(b"")
    made = practice.entries(song("down"), tmp_path, tmp_path)
    assert len(made) == 1
    assert "transpose" not in made[0]


def test_a_missing_final_score_is_refused_by_its_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A video is never made from another score."""
    favourite_size, chosen_size = sizes("tone")
    monkeypatch.setattr(status, "favourite_size", favourite_size)
    monkeypatch.setattr(status, "chosen_size", chosen_size)
    with pytest.raises(FileNotFoundError, match=re.escape("Song-tone-1.25-final.mscz")):
        practice.entries(song("down"), tmp_path, tmp_path)


def audio_runner(stderr: bytes) -> Callable[[list[str], float | None], subprocess.CompletedProcess[bytes]]:
    """Supply a recorded ffmpeg answer while checking the measurement command.

    Returns:
        The injected runner.

    """

    def run(argv: list[str], timeout: float | None) -> subprocess.CompletedProcess[bytes]:
        assert argv == [
            "/tools/ffmpeg",
            "-v",
            "info",
            "-i",
            "Song-G.mp4",
            "-af",
            "volumedetect",
            "-vn",
            "-f",
            "null",
            "-",
        ]
        assert timeout == practice.AUDIO_SECONDS_PER_VIDEO
        return subprocess.CompletedProcess(argv, 0, b"", stderr)

    return run


@pytest.mark.parametrize("stderr", [b"[volumedetect] mean_volume: -91.0 dB", b"no audio stream"])
def test_silent_or_unmeasured_video_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stderr: bytes,
) -> None:
    """A successful exporter cannot pass a silent video or an absent measurement."""
    monkeypatch.setattr(toolpath, "which", lambda _name: "/tools/ffmpeg")
    with pytest.raises(SystemExit) as refused:
        practice.verify_audio([pathlib.Path("Song-G.mp4")], "/Apps/MuseScoreLite", audio_runner(stderr))
    message = str(refused.value)
    assert "Song-G.mp4" in message
    assert "MUSE_MSCORE=/Apps/MuseScoreLite" in message
    assert ("-91.0 dB" if b"mean_volume" in stderr else "mean_volume missing") in message
    assert not capsys.readouterr().out
    assert refused.value.code != 0


@pytest.mark.parametrize("level", ["-20.7", "-60.0"])
def test_audible_video_keeps_its_stdout_line(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    level: str,
) -> None:
    """An audible export passes, including the exact silence boundary."""
    monkeypatch.setattr(toolpath, "which", lambda _name: "/tools/ffmpeg")
    practice.verify_audio(
        [pathlib.Path("Song-G.mp4")],
        "/Apps/MuseScoreLite",
        audio_runner(f"[volumedetect] mean_volume: {level} dB".encode()),
    )
    assert capsys.readouterr().out == "Song-G.mp4\n"


def test_missing_ffmpeg_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    """An unavailable measurement tool refuses with an install action."""
    monkeypatch.setattr(toolpath, "which", lambda _name: None)
    with pytest.raises(SystemExit, match="ffmpeg is missing: install ffmpeg"):
        practice.mean_audio(pathlib.Path("Song-G.mp4"), audio_runner(b""))


@pytest.mark.usefixtures("private_env")
def test_main_checks_every_export_after_the_job(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command checks every written video and names all silent ones with their exporting app."""
    events: list[str] = []

    def heavy(argv: list[str], *_args: object, **_kwargs: object) -> None:
        events.append("export")
        for entry in json.loads(pathlib.Path(argv[-1]).read_text(encoding="utf-8")):
            pathlib.Path(entry["out"]).write_bytes(b"video")

    def mean_audio(video: pathlib.Path, _runner: object) -> float:
        events.append(video.name)
        return -20.7 if video.name == "good.mp4" else -91.0

    monkeypatch.setattr(practice.sys, "argv", ["practice", str(tmp_path), str(tmp_path), str(tmp_path), "Song"])
    monkeypatch.setattr(launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(launch, "require_mscore", lambda: None)
    monkeypatch.setattr(launch, "mscore_command", lambda: "/Apps/ConfiguredMuseScore")
    monkeypatch.setattr(launch, "mscore_environment", dict)
    monkeypatch.setattr(launch, "heavy", heavy)
    monkeypatch.setattr(practice, "find_source", lambda *_args: tmp_path / "Song.pdf")
    monkeypatch.setattr(practice, "song_of", lambda _path: song("down"))
    score = tmp_path / "Song.mscz"
    score.write_bytes(b"score")
    monkeypatch.setattr(
        practice,
        "entries",
        lambda *_args: [
            {"in": str(score), "out": str(tmp_path / "silent-one.mp4")},
            {"in": str(score), "out": str(tmp_path / "good.mp4")},
            {"in": str(score), "out": str(tmp_path / "silent-two.mp4")},
        ],
    )
    monkeypatch.setattr(practice, "mean_audio", mean_audio)
    with pytest.raises(SystemExit) as refused:
        practice.main()
    assert events == ["export", "silent-one.mp4", "good.mp4", "silent-two.mp4"]
    message = str(refused.value)
    assert "silent-one.mp4: -91.0 dB" in message
    assert "silent-two.mp4: -91.0 dB" in message
    assert "MUSE_MSCORE=/Apps/ConfiguredMuseScore" in message
    assert capsys.readouterr().out == f"{tmp_path / 'good.mp4'}\n"
