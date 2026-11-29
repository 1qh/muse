"""Audio evidence uses a fresh launch and cannot enter the served render pool."""

import json
import pathlib
import subprocess

import pytest

from muse import gate, render


@pytest.mark.parametrize("suffix", [".wav", ".mid"])
@pytest.mark.parametrize("state", ["missing", "empty"])
def test_audio_render_refuses_missing_or_empty_outputs_with_command_output(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    state: str,
) -> None:
    final = tmp_path / "final.mscz"
    wav, midi = tmp_path / "rendered.wav", tmp_path / "rendered.mid"
    for out in (wav, midi):
        out.write_bytes(b"stale evidence")
    monkeypatch.setattr(gate.launch, "mscore_command", lambda: "/tools/mscore")
    monkeypatch.setattr(gate.launch, "mscore_environment", dict)
    calls: list[list[str]] = []

    def launch(
        argv: list[str],
        timeout: float,
        *,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        assert timeout == render.JOB_SECONDS
        assert check
        assert env == {}
        for out in (wav, midi):
            assert not out.exists()
            if out.suffix != suffix:
                out.write_bytes(b"fresh evidence")
            elif state == "empty":
                out.touch()
        return subprocess.CompletedProcess(argv, 0, "export log", "synthesizer error")

    monkeypatch.setattr(gate.launch, "heavy", launch)
    with pytest.raises(render.RenderFailedError) as refused:
        gate.render_audio(final, wav, midi)
    assert len(calls) == 1
    assert str(wav if suffix == ".wav" else midi) in str(refused.value)
    assert "export log\nsynthesizer error" in str(refused.value)


def test_audio_render_checks_the_launch_exit_status(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate.launch, "mscore_command", lambda: "/tools/mscore")
    monkeypatch.setattr(gate.launch, "mscore_environment", dict)

    def launch(
        argv: list[str],
        timeout: float,
        *,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        assert timeout == render.JOB_SECONDS
        assert check
        assert env == {}
        raise gate.launch.FailedRunError(1, argv, "export log", "synthesis failed")

    monkeypatch.setattr(gate.launch, "heavy", launch)
    with pytest.raises(gate.launch.FailedRunError, match="synthesis failed"):
        gate.render_audio(tmp_path / "final.mscz", tmp_path / "rendered.wav", tmp_path / "rendered.mid")


@pytest.mark.parametrize("suffix", [".wav", ".mp3", ".flac", ".ogg", ".WAV", ".MP3", ".FLAC", ".OGG"])
def test_batcher_refuses_audio_before_deleting_or_queueing_outputs(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    batcher = render.Batcher()
    pdf, audio = tmp_path / "score.pdf", tmp_path / f"score{suffix}"
    for out in (pdf, audio):
        out.write_bytes(b"existing output")

    def served(*_args: object, **_kwargs: object) -> str:
        pytest.fail("audio reached a served MuseScore")

    monkeypatch.setattr(render.launch, "served", served)
    with pytest.raises(ValueError, match="never through the served pool") as refused:
        batcher.render(tmp_path / "score.mscz", [pdf, audio])
    assert str(audio) in str(refused.value)
    assert "ADR pipeline.md" in str(refused.value)
    assert "Export audio (WAV, MP3, FLAC, OGG) through a 1-off MuseScore launch" in str(refused.value)
    assert "never through the served pool" in str(refused.value)
    assert pdf.read_bytes() == audio.read_bytes() == b"existing output"
    assert batcher.pending == []
    assert batcher.ticket == batcher.jobs == 0


def test_batcher_still_serves_pdf_midi_and_measure_positions(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    score = tmp_path / "score.mscz"
    outputs = [tmp_path / f"score{suffix}" for suffix in (".pdf", ".mid", ".mpos")]
    calls: list[pathlib.Path] = []
    repaired: list[pathlib.Path] = []

    def served(
        job: pathlib.Path,
        timeout: float,
        *,
        command: str | None = None,
    ) -> str:
        calls.append(job)
        assert timeout == render.JOB_SECONDS
        assert command == "/tools/mscore"
        assert json.loads(job.read_text(encoding="utf-8")) == [
            {"in": str(score), "out": [str(out) for out in outputs]},
        ]
        for out in outputs:
            out.write_bytes(b"rendered")
        return ""

    monkeypatch.setattr(render.launch, "served", served)
    monkeypatch.setattr(render.pdfwrite, "repair_unicode", repaired.append)
    batcher = render.Batcher("/tools/mscore")
    batcher.render(score, outputs)
    assert len(calls) == batcher.jobs == 1
    assert repaired == [outputs[0]]
    assert all(out.read_bytes() == b"rendered" for out in outputs)
