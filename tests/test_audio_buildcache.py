import hashlib
import json
from pathlib import Path

import pytest
from test_audio import readings

from muse import build, buildcache, gate, song, status


@pytest.fixture
def audio_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> Path:
    request.getfixturevalue("private_env")
    source = readings(tmp_path / "Tune-C.audio")
    (source / "recording.mp3").write_bytes(b"recording")
    (source / "description.txt").write_text("A recording", encoding="utf-8")
    (source / "stems").mkdir()
    (source / "stems" / "voice.mp3").write_bytes(b"voice")
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "Supplied title"}), encoding="utf-8")
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(buildcache, "tool_identity", lambda: "fixed-tool")
    return source


@pytest.mark.parametrize(
    "name",
    ["grid.txt", "chords.lab", "melody.json", "words.json", "recording.mp3", "description.txt", "stems/voice.mp3"],
)
def test_every_audio_file_change_invalidates_a_build(audio_source: Path, name: str) -> None:
    key = build.variant_key(audio_source, "original")
    output = audio_source.parent / "sheet.pdf"
    output.write_bytes(b"sheet")
    entry = buildcache.record(key, [output])
    path = audio_source / name
    path.write_bytes(b" " + path.read_bytes())
    assert not buildcache.fresh(entry, build.variant_key(audio_source, "original"), [output])


@pytest.mark.parametrize("change", ["add", "remove", "rename"])
def test_audio_file_membership_invalidates_a_build(audio_source: Path, change: str) -> None:
    key = build.variant_key(audio_source, "original")
    path = audio_source / "description.txt"
    if change == "add":
        (audio_source / "cues.json").write_text("[]", encoding="utf-8")
    elif change == "remove":
        path.unlink()
    else:
        path.rename(audio_source / "renamed.txt")
    assert build.variant_key(audio_source, "original") != key


def test_unchanged_audio_bytes_stay_current(audio_source: Path) -> None:
    key = build.variant_key(audio_source, "original")
    output = audio_source.parent / "sheet.pdf"
    output.write_bytes(b"sheet")
    entry = buildcache.record(key, [output])
    for path in sorted(audio_source.rglob("*"), reverse=True):
        if path.is_file():
            data = path.read_bytes()
            path.unlink()
            path.write_bytes(data)
    assert buildcache.fresh(entry, build.variant_key(audio_source, "original"), [output])


def test_pdf_keys_keep_their_existing_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source, style, code = (tmp_path / name for name in ("source.pdf", "style.mss", "code.py"))
    for path in (source, style, code):
        path.write_bytes(b"unchanged")
    monkeypatch.setattr(buildcache, "tool_identity", lambda: "fixed-tool")
    parts = (
        buildcache.file_digest(source),
        "song",
        buildcache.file_digest(style),
        "fixed-tool",
        "extra",
        f"{code.name}={buildcache.file_digest(code)}",
    )
    expected = hashlib.sha256(b"".join(part.encode("utf-8") + b"\0" for part in parts)).hexdigest()
    assert buildcache.key_of(source, "song", [code], "extra", style) == expected


@pytest.fixture
def published_audio(audio_source: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, bytes]]:
    def refuse_pdf(*_args: object, **_kwargs: object) -> None:
        message = "Audio status must not open a PDF"
        raise AssertionError(message)

    monkeypatch.setattr(song.pymupdf, "open", refuse_pdf)
    command = audio_source.parent / "audiocheck"
    command.write_text(f"#!/bin/sh\nprintf '%s\\n' '{'a' * 64}'\n", encoding="utf-8")
    command.chmod(0o700)
    monkeypatch.setenv("MUSE_AUDIOCHECK", str(command))
    info = song.song_of(audio_source)
    assert info.title == "Supplied title"
    out = audio_source.parent / "sheets"
    output = out / info.original_pdf
    output.parent.mkdir(parents=True)
    output.write_bytes(b"published sheet")
    buildcache.save(
        info.name,
        {
            "gate": buildcache.record(gate.gate_key(audio_source), [output], root=out),
            "original": buildcache.record(build.variant_key(audio_source, "original"), [output]),
        },
    )
    blobs = {info.original_pdf: output.read_bytes()}
    monkeypatch.setattr(status, "blob", lambda _out, name: blobs.get(name))
    monkeypatch.setattr(status.launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(status.launch, "require_tools", lambda *_: None)
    monkeypatch.setattr(status.sys, "argv", ["muse.status", str(audio_source.parent), str(out)])
    return audio_source, blobs


def test_status_discovers_current_audio_without_a_pdf(
    published_audio: tuple[Path, dict[str, bytes]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, _ = published_audio
    assert not list(source.parent.glob("*.pdf"))
    status.main()
    assert capsys.readouterr().out == (
        "Tune                   gate:current original:current\nsheets current 2, stale 0, songs never built 0\n"
    )


@pytest.mark.parametrize("recorded", [True, False])
def test_status_refuses_audio_without_a_checker(
    published_audio: tuple[Path, dict[str, bytes]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *,
    recorded: bool,
) -> None:
    source, _ = published_audio
    if not recorded:
        buildcache.save(song.song_of(source).name, {})
    monkeypatch.setattr(gate, "audiocheck_command", lambda: None)
    with pytest.raises(SystemExit, match="MUSE_AUDIOCHECK"):
        status.main()
    assert not capsys.readouterr().out


@pytest.mark.parametrize("name", ["words.json", "recording.mp3", "description.txt", "stems/voice.mp3"])
def test_status_marks_changed_audio_evidence_stale(
    published_audio: tuple[Path, dict[str, bytes]],
    name: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, _ = published_audio
    path = source / name
    path.write_bytes(path.read_bytes() + b" ")
    status.main()
    assert capsys.readouterr().out == (
        "Tune                   gate:stale original:stale\nsheets current 0, stale 2, songs never built 0\n"
    )


def test_status_marks_changed_audio_title_stale(
    published_audio: tuple[Path, dict[str, bytes]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    source, _ = published_audio
    (source.parent / "titles.json").write_text(json.dumps({"Tune": "Changed title"}), encoding="utf-8")
    status.main()
    assert "gate:stale original:stale" in capsys.readouterr().out


@pytest.mark.parametrize("data", [None, b"changed published sheet"])
def test_audio_status_still_checks_published_output_bytes(
    published_audio: tuple[Path, dict[str, bytes]],
    data: bytes | None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, blobs = published_audio
    if data is None:
        blobs.clear()
    else:
        blobs["Tune/Tune-C.pdf"] = data
    status.main()
    assert "gate:stale original:stale" in capsys.readouterr().out
