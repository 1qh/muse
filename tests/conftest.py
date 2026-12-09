"""Shared isolated inputs for entry point tests."""

import os
import pathlib
import tempfile

import pytest


def pytest_configure(config: pytest.Config) -> None:
    """Give the whole test run its own build records folder: a test run is a trial, never the published records."""
    del config
    os.environ["MUSE_BUILD_STATE"] = tempfile.mkdtemp(prefix="muse-test-build-state-")


@pytest.fixture
def private_env(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    """Provide the private lists and build records without relying on the shell.

    Returns:
        The isolated private directory.

    """
    folder = tmp_path / "private"
    folder.mkdir()
    for name in ("banned.txt", "PRIORITY.txt"):
        (folder / name).write_text("", encoding="utf-8")
    (folder / "build-state").mkdir()
    monkeypatch.setenv("MUSE_PRIVATE", str(folder))
    return folder
