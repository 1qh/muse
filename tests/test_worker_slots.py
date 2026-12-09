"""Build workers respect explicit limits and their shares of the cores."""

import pytest

from muse import build, launch


@pytest.mark.parametrize(
    ("cores", "workers", "requested", "expected"),
    [(10, 1, "1", 1), (10, 4, "8", 2), (10, 4, None, 2), (1, 1, "8", 1), (None, 1, None, 1)],
)
def test_worker_slots_obey_both_limits(
    monkeypatch: pytest.MonkeyPatch,
    cores: int | None,
    workers: int,
    requested: str | None,
    expected: int,
) -> None:
    monkeypatch.setattr(build.os, "cpu_count", lambda: cores)
    if requested is None:
        monkeypatch.delenv(launch.SLOTS_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(launch.SLOTS_VARIABLE, requested)
    assert build.worker_slots(workers) == expected
