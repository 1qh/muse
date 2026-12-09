"""Writer text corrections retain style and reject stale evidence."""

import json
import pathlib
from fractions import Fraction

import pytest

from muse import song
from muse.model import Bar, Score, Text


def test_text_correction_preserves_style_and_other_words(tmp_path: pathlib.Path) -> None:
    text = Text(0.0, 0.0, [("contrabasss", True, True), (" quietly", False, True)], above=True)
    score = Score([Bar(1, 0, 0.0, 100.0, Fraction(4), texts=[text])], [], [])
    entry = {"bar": 1, "kind": "text-run", "before": "contrabasss", "after": "contrabass"}
    (tmp_path / song.CORRECTIONS_FILE).write_text(json.dumps({"Fixture-Am": [entry]}))
    song.apply_corrections(tmp_path / "Fixture-Am.mscz", score)
    assert text.runs == [("contrabass", True, True), (" quietly", False, True)]


@pytest.mark.parametrize(("runs", "after"), [([], "bass"), (["bass", "bass"], "bass"), (["bass"], " ")])
def test_text_correction_refuses_missing_ambiguous_or_empty_replacement(
    tmp_path: pathlib.Path,
    runs: list[str],
    after: str,
) -> None:
    text = Text(0.0, 0.0, [(run, False, False) for run in runs], above=True)
    score = Score([Bar(1, 0, 0.0, 100.0, Fraction(4), texts=[text])], [], [])
    entry = {"bar": 1, "kind": "text-run", "before": "bass", "after": after}
    (tmp_path / song.CORRECTIONS_FILE).write_text(json.dumps({"Fixture-Am": [entry]}))
    with pytest.raises(song.SongRefusedError, match="text-run requires 1 match"):
        song.apply_corrections(tmp_path / "Fixture-Am.mscz", score)
