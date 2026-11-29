"""Audio gates require independent evidence from the delivered score."""

import pathlib

import pytest

from muse import gate
from muse.model import Score
from muse.song import Song


@pytest.mark.parametrize("override", [True, False])
@pytest.mark.parametrize("status", [0, 7])
def test_audio_stub_checks_the_final_render_and_keeps_its_output(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    override: bool,
    status: int,
) -> None:
    src = tmp_path / "Song-C.audio"
    src.mkdir()
    recording = src / "recording.m4a"
    recording.write_bytes(b"recording")
    grid = src / "grid.txt"
    grid.write_text("0\t1\n1\t2\n", encoding="utf-8")
    final = tmp_path / "Song-C.mscz"
    final.write_bytes(b"delivered score")
    arguments = tmp_path / "arguments.txt"
    command = tmp_path / ("own-checker" if override else "audiocheck")
    command.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$@" > "$AUDIOCHECK_TEST_ARGS"\n'
        'printf "median 0.91\\n"\n'
        'printf "bars 2, 5\\n" >&2\n'
        f"exit {status}\n",
        encoding="utf-8",
    )
    command.chmod(0o700)
    monkeypatch.setenv("AUDIOCHECK_TEST_ARGS", str(arguments))
    monkeypatch.setenv("PATH", str(tmp_path))
    if override:
        monkeypatch.setenv("MUSE_AUDIOCHECK", str(command))
    else:
        monkeypatch.delenv("MUSE_AUDIOCHECK", raising=False)
    monkeypatch.setattr(gate.launch, "free_core", lambda: None)
    rendered: list[pathlib.Path] = []

    def render(score: pathlib.Path, outputs: list[pathlib.Path]) -> None:
        rendered.append(score)
        for output in outputs:
            output.write_bytes(score.read_bytes())

    monkeypatch.setattr(gate.render.BATCHER, "render", render)
    work = tmp_path / "work"
    wrong, note = gate.audiocheck_findings(src, final, work)
    wav = work / "Song-C-audiocheck" / "rendered.wav"
    midi = wav.with_suffix(".mid")
    assert rendered == [final]
    assert arguments.read_text(encoding="utf-8").splitlines() == [str(recording), str(grid), str(wav), str(midi)]
    assert wav.read_bytes() == midi.read_bytes() == b"delivered score"
    if status:
        assert wrong == ["median 0.91\nbars 2, 5"]
        assert not note
    else:
        assert wrong == []
        assert note == "audiocheck passed: median 0.91\nbars 2, 5"


@pytest.mark.parametrize("configured", [True, False])
def test_missing_audiocheck_refuses_before_rendering(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    configured: bool,
) -> None:
    looked_up: list[str] = []

    def missing(name: str) -> None:
        looked_up.append(name)

    monkeypatch.setattr(gate.toolpath, "which", missing)
    if configured:
        monkeypatch.setenv("MUSE_AUDIOCHECK", "/absent/checker")
    else:
        monkeypatch.delenv("MUSE_AUDIOCHECK", raising=False)
    wrong, note = gate.audiocheck_findings(tmp_path / "Song-C.audio", tmp_path / "final.mscz", tmp_path)
    assert looked_up == ["/absent/checker" if configured else "audiocheck"]
    assert wrong == ["audiocheck not found: install it or set MUSE_AUDIOCHECK"]
    assert not note


@pytest.mark.parametrize("recordings", [0, 2])
def test_audio_requires_one_unambiguous_recording(tmp_path: pathlib.Path, recordings: int) -> None:
    for index in range(recordings):
        (tmp_path / f"recording.ext{index}").write_bytes(b"recording")
    with pytest.raises(ValueError, match=f"expected exactly one recording.<ext>, found {recordings}"):
        gate.audio_recording(tmp_path)


@pytest.mark.parametrize("suffix", [".audio", ".pdf"])
def test_gate_dispatches_independent_evidence_and_retains_structural_checks(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
) -> None:
    src = tmp_path / f"Song-C{suffix}"
    info = Song("Song", "C", 0, "C", 0, "", 0, "Song")
    score = Score([], [], [])
    steps: list[str] = []
    evidence: list[tuple[str, pathlib.Path]] = []
    monkeypatch.setattr(gate, "song_of", lambda *_: info)
    monkeypatch.setattr(gate, "decode", lambda _: score)
    monkeypatch.setattr(gate, "_score_file_checks", lambda *_: steps.append("structural"))
    monkeypatch.setattr(gate, "_judge_pdf", lambda *_: steps.append("pdf"))
    monkeypatch.setattr(gate.pdfcheck, "bass_problems", lambda _: steps.append("bass") or [])
    monkeypatch.setattr(gate, "_ties", lambda *_: steps.append("ties") or [])
    monkeypatch.setattr(gate, "_even_bar_checks", lambda *_: steps.append("piano and even bars"))
    monkeypatch.setattr(gate, "_line_checks", lambda *_: steps.append("lines"))
    monkeypatch.setattr(gate.port, "transpose_options", lambda _: None)

    def audio(source: pathlib.Path, final: pathlib.Path, _work: pathlib.Path) -> tuple[list[str], str]:
        assert source == src
        evidence.append(("audio", final))
        return ["bar 2 disagrees"], ""

    def homr(source: pathlib.Path, decoded: Score, _work: pathlib.Path) -> tuple[list[str], str]:
        assert decoded is score
        evidence.append(("homr", source))
        return [], "homr evidence"

    monkeypatch.setattr(gate, "audiocheck_findings", audio)
    monkeypatch.setattr(gate, "homr_findings", homr)
    out = tmp_path / "out"
    wrong, notes = gate.check_song(src, out, tmp_path / "work")
    assert steps == ["structural", "bass", "pdf", "bass", "pdf", "ties", "piano and even bars", "lines"]
    if suffix == ".audio":
        assert evidence == [("audio", out / info.score_file)]
        assert wrong == ["audiocheck: bar 2 disagrees"]
        assert notes == []
    else:
        assert evidence == [("homr", src)]
        assert wrong == []
        assert notes == ["homr evidence"]


@pytest.mark.parametrize("changed", ["recording.m4a", "grid.txt", "melody.json", "fold.json", "checker"])
def test_audio_gate_key_changes_with_evidence_and_checker(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    changed: str,
) -> None:
    src = tmp_path / "Song-C.audio"
    src.mkdir()
    for name in ("recording.m4a", "grid.txt", "melody.json", "fold.json"):
        (src / name).write_text(name, encoding="utf-8")
    command = tmp_path / "checker"
    command.write_text("first checker", encoding="utf-8")
    monkeypatch.setenv("MUSE_PRIVATE", str(tmp_path))
    monkeypatch.setattr(gate, "audiocheck_command", lambda: str(command))
    monkeypatch.setattr(gate, "song_of", lambda _: Song("Song", "C", 0, "C", 0, "", 0, "Song"))
    monkeypatch.setattr(gate.buildcache, "code_files", list)
    monkeypatch.setattr(gate.buildcache, "tool_identity", lambda: "mscore")
    before = gate.gate_key(src)
    path = command if changed == "checker" else src / changed
    path.write_text("changed evidence", encoding="utf-8")
    assert gate.gate_key(src) != before


@pytest.mark.parametrize(
    ("suffixes", "wanted"),
    [((".audio",), ""), ((".pdf",), ""), ((".audio", ".pdf"), ""), ((".audio", ".pdf"), "Song0")],
)
def test_cli_requires_each_selected_kinds_independent_check(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    suffixes: tuple[str, ...],
    wanted: str,
) -> None:
    selected = [tmp_path / f"Song{index}-C{suffix}" for index, suffix in enumerate(suffixes)]
    requirements: list[tuple[str, str | None]] = []
    argv = ["gate", str(tmp_path), str(tmp_path), str(tmp_path)]
    if wanted:
        argv.append(wanted)
    monkeypatch.setattr(gate.sys, "argv", argv)
    monkeypatch.setattr(gate.launch, "ignore_terminal_stops", lambda: None)
    monkeypatch.setattr(gate.launch, "require_mscore", lambda: None)
    monkeypatch.setattr(gate.launch, "require_tools", lambda *tools: requirements.extend(tools))
    monkeypatch.setattr(gate, "homr_command", lambda: "/tools/homr")
    monkeypatch.setattr(gate.toolpath, "which", lambda name: f"/tools/{name}")
    monkeypatch.delenv("MUSE_AUDIOCHECK", raising=False)
    monkeypatch.setattr(gate, "sources", lambda _: selected)
    monkeypatch.setattr(gate, "song_of", lambda _: Song("Song", "C", 0, "C", 0, "", 0, "Song"))
    monkeypatch.setattr(gate, "folder_problems", lambda *_: [])
    monkeypatch.setattr(gate, "cached_check", lambda *_: ([], [], False))
    with pytest.raises(SystemExit) as stopped:
        gate.main()
    assert stopped.value.code == 0
    chosen = [suffix for index, suffix in enumerate(suffixes) if not wanted or f"Song{index}" == wanted]
    expected = [("homr", "/tools/homr")] if ".pdf" in chosen else []
    expected.append(("pdftotext", "/tools/pdftotext"))
    if ".audio" in chosen:
        expected.append(("audiocheck", "/tools/audiocheck"))
    assert requirements == expected
