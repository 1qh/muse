"""Shared isolated inputs for entry point tests."""

import pathlib

import pytest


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
