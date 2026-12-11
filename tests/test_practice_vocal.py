"""Vocal jobs keep strict native inputs and isolated export paths."""

import json
import pathlib

import pytest

from muse import launch, practice, status


@pytest.fixture
def vocal_job(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> dict[str, object]:
    """Supply one favourite score and one vocal mix.

    Returns:
        The expected vocal job.

    """
    score = tmp_path / "Song-tone-1.25-final.mscz"
    score.write_bytes(b"score")
    stem = tmp_path / "vocal.wav"
    stem.write_bytes(b"vocal")
    target = str(tmp_path / "Song-Am-vocal.mp4")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps([
            {"name": "Song", "score": str(score), "target_key": "Am", "transpose": {"targetKey": 0}},
        ]),
        encoding="utf-8",
    )
    mixes = tmp_path / "mixes.json"
    mixes.write_text(json.dumps({target: {"file": str(stem), "gain_db": -6}}), encoding="utf-8")
    monkeypatch.setenv("MUSE_VOCAL_MANIFEST", str(manifest))
    monkeypatch.setenv("MUSE_VOCAL_MIXES", str(mixes))
    monkeypatch.setattr(status, "favourite_size", lambda _name: ("tone", 1.25))
    return {"in": str(score), "out": target, "transpose": {"targetKey": 0}}


def test_vocal_entry_preserves_manifest_transpose(vocal_job: dict[str, object], tmp_path: pathlib.Path) -> None:
    """Favourite score and vocal suffix retain manifest transpose options."""
    assert practice.vocal_entries("Song", tmp_path, tmp_path) == [vocal_job]


@pytest.mark.parametrize("manifest", [[], [{"name": "Other"}], [{"name": "Song"}, {"name": "Song"}], {}])
def test_vocal_manifest_refuses_missing_duplicate_or_invalid_root(
    vocal_job: dict[str, object],
    tmp_path: pathlib.Path,
    manifest: object,
) -> None:
    """A vocal job requires one manifest row."""
    assert vocal_job
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(SystemExit):
        practice.vocal_entries("Song", tmp_path, tmp_path)


@pytest.mark.parametrize(("field", "value"), [("score", "wrong.mscz"), ("transpose", None)])
def test_vocal_manifest_checks_score_and_optional_transpose(
    vocal_job: dict[str, object],
    tmp_path: pathlib.Path,
    field: str,
    value: object,
) -> None:
    """A mismatched score fails; absent transpose preserves the favourite score."""
    manifest = tmp_path / "manifest.json"
    rows = json.loads(manifest.read_text(encoding="utf-8"))
    rows[0][field] = value
    manifest.write_text(json.dumps(rows), encoding="utf-8")
    if field == "score":
        with pytest.raises(SystemExit, match="manifest differs"):
            practice.vocal_entries("Song", tmp_path, tmp_path)
    else:
        expected = {key: item for key, item in vocal_job.items() if key != "transpose"}
        assert practice.vocal_entries("Song", tmp_path, tmp_path) == [expected]


@pytest.mark.parametrize(
    "defect",
    [
        "missing-stem",
        "missing-gain",
        "invalid-gain",
        "invalid-root",
        "missing-entry",
        "boolean-gain",
        "infinite-gain",
        "nan-gain",
    ],
)
def test_vocal_mix_refusals(vocal_job: dict[str, object], tmp_path: pathlib.Path, defect: str) -> None:
    """Every native refusal also fails before app launch."""
    target = str(vocal_job["out"])
    mix = {"file": str(tmp_path / "vocal.wav"), "gain_db": -6}
    configured: object = {target: mix}
    if defect == "missing-stem":
        mix["file"] = str(tmp_path / "absent.wav")
    elif defect == "missing-gain":
        del mix["gain_db"]
    elif defect == "invalid-gain":
        mix["gain_db"] = "NaN"
    elif defect == "invalid-root":
        configured = []
    elif defect == "missing-entry":
        configured = {}
    elif defect == "boolean-gain":
        mix["gain_db"] = True
    elif defect == "infinite-gain":
        mix["gain_db"] = float("inf")
    else:
        mix["gain_db"] = float("nan")
    (tmp_path / "mixes.json").write_text(json.dumps(configured), encoding="utf-8")
    with pytest.raises(SystemExit):
        practice.vocal_mixes([vocal_job])


def test_vocal_export_remaps_native_output_without_changing_inputs(
    vocal_job: dict[str, object],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The native loader sees staged outputs and the original stem and gain."""
    original = practice.vocal_mixes([vocal_job])[str(vocal_job["out"])]
    observed: list[dict[str, object]] = []

    def heavy(argv: list[str], _timeout: launch.Stall, *, env: dict[str, str], **_kwargs: object) -> None:
        entries = json.loads(pathlib.Path(argv[-1]).read_text(encoding="utf-8"))
        config = pathlib.Path(env["MUSE_VOCAL_MIXES"])
        actual = json.loads(config.read_text(encoding="utf-8"))
        assert actual == {entries[0]["out"]: original}
        assert entries[0]["out"] != vocal_job["out"]
        assert entries[0]["transpose"] == vocal_job["transpose"]
        pathlib.Path(entries[0]["out"]).write_bytes(b"video")
        observed.append(actual)

    monkeypatch.setattr(launch, "heavy", heavy)
    monkeypatch.setattr(launch, "mscore_environment", dict)
    practice.export([vocal_job], "/Apps/MuseScoreLite", tmp_path)
    assert len(observed) == 1
    assert pathlib.Path(str(vocal_job["out"])).read_bytes() == b"video"
    assert practice.vocal_mixes([vocal_job])[str(vocal_job["out"])] == original


@pytest.mark.usefixtures("private_env")
def test_main_exports_manifest_vocal(
    vocal_job: dict[str, object],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The public practice command selects vocal entries through explicit configuration."""
    launched: list[dict[str, object]] = []

    def export(made: list[dict[str, object]], _app: str, _videos: pathlib.Path) -> None:
        launched.extend(made)

    monkeypatch.setattr(practice.sys, "argv", ["practice", str(tmp_path), str(tmp_path), str(tmp_path), "Song"])
    monkeypatch.setattr(launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(launch, "require_mscore", lambda: None)
    monkeypatch.setattr(launch, "mscore_command", lambda: "/Apps/MuseScoreLite")
    monkeypatch.setattr(practice, "export", export)
    monkeypatch.setattr(practice, "mean_audio", lambda *_args: -20.0)
    practice.main()
    assert launched == [vocal_job]


@pytest.mark.parametrize("missing", ["MUSE_VOCAL_MANIFEST", "MUSE_VOCAL_MIXES"])
@pytest.mark.usefixtures("private_env")
def test_main_refuses_half_configured_vocal(
    vocal_job: dict[str, object],
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    missing: str,
) -> None:
    """Half a vocal configuration cannot silently produce an instrumental video."""
    assert vocal_job
    monkeypatch.delenv(missing)
    monkeypatch.setattr(practice.sys, "argv", ["practice", str(tmp_path), str(tmp_path), str(tmp_path), "Song"])
    monkeypatch.setattr(launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(launch, "require_mscore", lambda: None)
    with pytest.raises(SystemExit, match="requires both"):
        practice.main()
