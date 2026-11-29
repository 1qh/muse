"""Missing private inputs stop entry points before any work or tool launches."""

import pathlib
import sys
from collections.abc import Callable

import pytest

from muse import build, buildcache, gate, launch, practice, preflight, publish, status, verify


@pytest.mark.parametrize(
    "entry",
    [build.main, gate.main, practice.main, preflight.main, publish.main, status.main, verify.main],
)
@pytest.mark.parametrize("value", [None, ""])
def test_missing_private_refuses_before_work(
    entry: Callable[[], None],
    value: str | None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every affected CLI names the missing directory before it touches tools or outputs."""
    if value is None:
        monkeypatch.delenv("MUSE_PRIVATE", raising=False)
    else:
        monkeypatch.setenv("MUSE_PRIVATE", value)
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(
        sys,
        "argv",
        ["muse", str(tmp_path / "sources"), str(tmp_path / "work"), str(tmp_path / "videos"), "Song"],
    )
    monkeypatch.setattr(launch, "ignore_terminal_stops", lambda: None)

    def unexpected(*_args: object, **_kwargs: object) -> None:
        pytest.fail("work started before refusing MUSE_PRIVATE")

    monkeypatch.setattr(launch, "require_mscore", unexpected)
    monkeypatch.setattr(launch, "require_tools", unexpected)
    monkeypatch.setattr(launch, "heavy", unexpected)
    monkeypatch.setattr(practice, "find_source", unexpected)
    with pytest.raises(SystemExit) as refused:
        entry()
    assert str(refused.value) == (
        "MUSE_PRIVATE must point at the private directory containing banned.txt, PRIORITY.txt and build-state"
    )
    assert refused.value.code != 0
    assert len(str(refused.value).splitlines()) == 1
    assert not list(tmp_path.iterdir())
    assert capsys.readouterr() == ("", "")


def test_private_path_is_shared_and_build_state_override_survives(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """The shared check returns the configured path; an explicit record directory stays independent."""
    monkeypatch.setenv("MUSE_PRIVATE", str(tmp_path / "private"))
    assert launch.require_private() == tmp_path / "private"
    monkeypatch.delenv("MUSE_BUILD_STATE", raising=False)
    assert buildcache.state_path("Song") == tmp_path / "private" / "build-state" / "Song.json"
    monkeypatch.delenv("MUSE_PRIVATE")
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    assert buildcache.state_path("Song") == tmp_path / "state" / "Song.json"
