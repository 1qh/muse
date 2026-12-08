"""Argument refusals across every source-derived command entry point."""

import ast
import os
import pathlib
import subprocess
import sys

import pytest

from muse import launch

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def command_env(tmp_path: pathlib.Path) -> dict[str, str]:
    """Supply private configuration and tools that accept help only.

    Returns:
        Environment for argument refusals after dependency checks.

    """
    for name in ("mscore", "git", "git-filter-repo", "homr", "pdftotext", "audiocheck"):
        tool = tmp_path / name
        tool.write_text('#!/bin/sh\n[ "$#" -eq 1 ] && [ "$1" = "--help" ] || exit 99\n', encoding="utf-8")
        tool.chmod(0o755)
    return os.environ | {
        "MUSE_AUDIOCHECK": str(tmp_path / "audiocheck"),
        "MUSE_HOMR": str(tmp_path / "homr"),
        "MUSE_MSCORE": str(tmp_path / "mscore"),
        "MUSE_PRIVATE": str(tmp_path),
        "PATH": os.pathsep.join((str(tmp_path), os.environ.get("PATH", ""))),
        "PYTHONPATH": str(ROOT / "src"),
    }


def entry_points() -> list[str]:
    """Find executable modules that parse command arguments.

    Returns:
        Module names derived from argument calls and raw argv reads.

    """
    modules = []
    for path in sorted((ROOT / "src" / "muse").glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if "__main__" not in source:
            continue
        nodes = ast.walk(ast.parse(source))
        if any(
            (isinstance(node, ast.Call) and ast.unparse(node.func).rsplit(".", 1)[-1] == "arguments")
            or (isinstance(node, ast.Attribute) and ast.unparse(node) == "sys.argv")
            for node in nodes
        ):
            modules.append(f"muse.{path.stem}")
    return modules


def test_entry_point_discovery_finds_known_command() -> None:
    assert "muse.report" in entry_points()


@pytest.mark.parametrize("module", entry_points())
def test_entry_point_refuses_missing_arguments(module: str, command_env: dict[str, str]) -> None:
    done = subprocess.run(
        [sys.executable, "-m", module],
        capture_output=True,
        check=False,
        cwd=ROOT,
        env=command_env,
        timeout=30,
    )
    assert done.returncode == 2, done.stderr.decode()
    assert done.stderr.startswith(b"usage:"), done.stderr.decode()
    assert b"Traceback" not in done.stderr


@pytest.mark.parametrize(
    ("given", "least", "most"),
    [([], 1, None), (["one"], 2, 3), (["one", "two"], 0, 1)],
)
def test_arguments_refuses_bad_counts(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    given: list[str],
    least: int,
    most: int | None,
) -> None:
    monkeypatch.setattr(sys, "argv", ["command", *given])
    with pytest.raises(SystemExit) as error:
        launch.arguments(least, "command <source>", most)
    assert error.value.code == 2
    assert capsys.readouterr().err == "usage: command <source>\n"


@pytest.mark.parametrize(
    ("given", "least", "most"),
    [([], 0, 0), (["one"], 1, 2), (["one", "two"], 1, 2), (["one", "two", "three"], 1, None)],
)
def test_arguments_preserves_valid_arguments(
    monkeypatch: pytest.MonkeyPatch,
    given: list[str],
    least: int,
    most: int | None,
) -> None:
    monkeypatch.setattr(sys, "argv", ["command", *given])
    assert launch.arguments(least, "command <source>", most) == given


@pytest.mark.parametrize(
    "args",
    [
        ["--song"],
        ["--song", "source"],
        ["--song", "source", "stage"],
        ["--song", "source", "stage", "work", "gated-from", "extra"],
        ["--publish"],
        ["source", "--publish"],
        ["source", "sheets", "--publish"],
    ],
)
def test_build_refuses_incomplete_or_excess_child_arguments(args: list[str], command_env: dict[str, str]) -> None:
    done = subprocess.run(
        [sys.executable, "-m", "muse.build", *args],
        capture_output=True,
        check=False,
        cwd=ROOT,
        env=command_env,
        timeout=30,
    )
    assert done.returncode == 2, done.stderr.decode()
    assert done.stderr.startswith(b"usage:"), done.stderr.decode()
    assert b"Traceback" not in done.stderr
