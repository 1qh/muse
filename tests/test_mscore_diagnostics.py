"""MuseScore refusals preserve exit codes, stderr and silent conversion errors."""

import ast
import json
import pathlib
import subprocess
import time

import pytest

from muse import launch, port


@pytest.mark.musescore
def test_served_failure_keeps_native_reason_and_stderr(tmp_path: pathlib.Path) -> None:
    job = tmp_path / "job.json"
    job.write_text(
        json.dumps([{"in": str(tmp_path / "missing.musicxml"), "out": str(tmp_path / "out.mscz")}]),
        encoding="utf-8",
    )
    server = launch.Server(launch.mscore_command())
    try:
        reason = server.run(job, None, 30)
    finally:
        server.stop()
    assert "missing.musicxml" in reason
    assert "stderr:" in reason


@pytest.mark.parametrize("entry", ["port", "serve", "require"])
def test_mscore_failure_names_stderr_and_status(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
) -> None:
    tool = tmp_path / "mscore"
    tool.write_text("#!/bin/sh\nprintf 'native import refusal' >&2\nexit 7\n", encoding="utf-8")
    tool.chmod(0o755)
    monkeypatch.setenv("MUSE_MSCORE", str(tool))
    monkeypatch.setattr(launch, "free_core", lambda: None)

    def invoke() -> None:
        if entry == "port":
            port.run("-o", str(tmp_path / "out.mscz"), str(tmp_path / "in.musicxml"))
        elif entry == "serve":
            launch.require_serve(str(tool))
        else:
            launch.require_mscore()

    with pytest.raises((launch.FailedRunError, RuntimeError, SystemExit)) as caught:
        invoke()
    assert "native import refusal" in str(caught.value)
    assert "exit status 7" in str(caught.value)


def test_silent_conversion_preserves_own_native_log(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    src = tmp_path / "in.musicxml"
    src.touch()
    log = tmp_path / time.strftime("MuseScore_%y%m%d_%H%M%S.log")
    log.write_text(
        f"ConverterController::convertFile | in: {src}, out: {tmp_path / 'out.mscz'}\n"
        "| ERROR | Element outside measure: measure 48, found 5/4\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(launch, "LOGS", tmp_path)
    monkeypatch.setattr(
        launch,
        "heavy",
        lambda argv, *_args, **_kwargs: subprocess.CompletedProcess(argv, 40, "", ""),
    )
    with pytest.raises(launch.FailedRunError) as caught:
        launch.mscore(["-o", str(tmp_path / "out.mscz"), str(src)], 30, command="mscore", check=True)
    assert caught.value.returncode == 40
    assert "Element outside measure" in str(caught.value)


def test_every_mscore_call_checks_its_exit_status() -> None:
    root = pathlib.Path(launch.__file__).parent
    calls = [
        (path.name, node)
        for path in root.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "launch.mscore"
    ]
    assert any(name == "port.py" for name, _ in calls)
    assert all(
        any(
            keyword.arg == "check" and isinstance(keyword.value, ast.Constant) and keyword.value.value is True
            for keyword in call.keywords
        )
        for _, call in calls
    )
