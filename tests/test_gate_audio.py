"""Audio gates require independent evidence from the delivered score."""

import json
import pathlib
import subprocess

import pytest

from muse import gate
from muse.model import Score
from muse.song import Song


def _audio_stub_setup(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    override: bool,
    status: int,
) -> list[pathlib.Path]:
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
    heavy = gate.launch.heavy
    environment = {"AUDIO_RENDER_TEST": "dedicated launch"}
    monkeypatch.setattr(gate.launch, "mscore_command", lambda: "/tools/mscore")
    monkeypatch.setattr(gate.launch, "mscore_environment", lambda: environment)

    def launch(
        argv: list[str],
        timeout: float,
        *,
        check: bool = False,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] != "/tools/mscore":
            return heavy(argv, timeout, check=check, env=env)
        assert argv[:2] == ["/tools/mscore", "-j"]
        assert len(argv) == 3
        assert timeout == gate.render.JOB_SECONDS
        assert check
        assert env == environment
        entries = json.loads(pathlib.Path(argv[2]).read_text(encoding="utf-8"))
        folder = tmp_path / "work" / "Song-C-audiocheck"
        outputs = [folder / "rendered.wav", folder / "rendered.mid"]
        assert entries == [{"in": str(final), "out": [str(output) for output in outputs]}]
        rendered.append(pathlib.Path(entries[0]["in"]))
        for output in outputs:
            output.write_bytes(final.read_bytes())
        return subprocess.CompletedProcess(argv, 0, "", "")

    def pooled(_score: pathlib.Path, _outputs: list[pathlib.Path]) -> None:
        pytest.fail("audio evidence reached the served batcher")

    monkeypatch.setattr(gate.launch, "heavy", launch)
    monkeypatch.setattr(gate.render.BATCHER, "render", pooled)
    return rendered


@pytest.mark.parametrize("override", [True, False])
@pytest.mark.parametrize("status", [0, 7])
def test_audio_stub_checks_the_final_render_and_keeps_its_output(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    override: bool,
    status: int,
) -> None:
    rendered = _audio_stub_setup(tmp_path, monkeypatch, override=override, status=status)
    src = tmp_path / "Song-C.audio"
    recording = src / "recording.m4a"
    grid = src / "grid.txt"
    final = tmp_path / "Song-C.mscz"
    arguments = tmp_path / "arguments.txt"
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


@pytest.fixture
def keyed_audio(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[pathlib.Path, pathlib.Path]:
    src = tmp_path / "Song-C.audio"
    src.mkdir()
    for name in ("recording.m4a", "grid.txt", "melody.json", "fold.json"):
        (src / name).write_text(name, encoding="utf-8")
    command = tmp_path / "audiocheck"
    command.write_text(
        '#!/bin/sh\n[ "$1" = "--identity" ] || exit 9\n'
        'IFS= read -r identity < "$0.identity"\nprintf "%s\\n" "$identity"\n',
        encoding="utf-8",
    )
    command.chmod(0o700)
    command.with_suffix(".identity").write_text("a" * 64 + "\n", encoding="utf-8")
    monkeypatch.setenv("MUSE_PRIVATE", str(tmp_path))
    monkeypatch.setenv("MUSE_AUDIOCHECK", str(command))
    monkeypatch.setattr(gate, "song_of", lambda _: Song("Song", "C", 0, "C", 0, "", 0, "Song"))
    monkeypatch.setattr(gate.buildcache, "code_files", list)
    monkeypatch.setattr(gate.buildcache, "tool_identity", lambda: "mscore")
    return src, command


@pytest.mark.parametrize("changed", ["recording.m4a", "grid.txt", "melody.json", "fold.json", "checker"])
def test_audio_gate_key_changes_with_evidence_and_checker(
    keyed_audio: tuple[pathlib.Path, pathlib.Path],
    changed: str,
) -> None:
    src, command = keyed_audio
    before = gate.gate_key(src)
    path = command.with_suffix(".identity") if changed == "checker" else src / changed
    path.write_text("b" * 64 + "\n" if changed == "checker" else "changed evidence", encoding="utf-8")
    assert gate.gate_key(src) != before


def test_audio_gate_key_ignores_command_route_and_wrapper_bytes(
    keyed_audio: tuple[pathlib.Path, pathlib.Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src, command = keyed_audio
    before = gate.gate_key(src)
    monkeypatch.setenv("PATH", str(command.parent))
    monkeypatch.delenv("MUSE_AUDIOCHECK")
    assert gate.gate_key(src) == before
    command.write_text(command.read_text(encoding="utf-8") + "exit 0\n", encoding="utf-8")
    assert gate.gate_key(src) == before
    renamed = command.with_name("other-checker")
    command.rename(renamed)
    command.with_suffix(".identity").rename(renamed.with_suffix(".identity"))
    monkeypatch.setenv("MUSE_AUDIOCHECK", str(renamed))
    assert gate.gate_key(src) == before


@pytest.mark.parametrize(
    ("output", "returncode"),
    [
        ("", 0),
        ("a" * 63, 0),
        ("a" * 65, 0),
        ("g" * 64, 0),
        ("a" * 64 + "\nextra", 0),
        (" " + "a" * 64, 0),
        ("a" * 64, 7),
    ],
)
def test_audio_gate_key_refuses_bad_identity(
    keyed_audio: tuple[pathlib.Path, pathlib.Path],
    output: str,
    returncode: int,
) -> None:
    src, command = keyed_audio
    command.write_text(f"#!/bin/sh\nprintf '%s' '{output}'\nexit {returncode}\n", encoding="utf-8")
    with pytest.raises(RuntimeError) as refused:
        gate.gate_key(src)
    assert str(command) in str(refused.value)
    assert "--identity" in str(refused.value)


def test_audio_gate_key_bounds_identity_wait(
    keyed_audio: tuple[pathlib.Path, pathlib.Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src, command = keyed_audio

    def timeout(argv: list[str], seconds: float) -> subprocess.CompletedProcess[bytes]:
        assert argv == [str(command), "--identity"]
        assert seconds == gate.AUDIOCHECK_IDENTITY_SECONDS
        assert 0 < seconds <= 5
        raise subprocess.TimeoutExpired(argv, seconds)

    monkeypatch.setattr(gate.launch, "checked", timeout)
    with pytest.raises(RuntimeError) as refused:
        gate.gate_key(src)
    assert str(command) in str(refused.value)


def test_audio_gate_key_refuses_missing_checker(
    keyed_audio: tuple[pathlib.Path, pathlib.Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src, _ = keyed_audio
    monkeypatch.setattr(gate, "audiocheck_command", lambda: None)
    with pytest.raises(RuntimeError, match="MUSE_AUDIOCHECK"):
        gate.gate_key(src)


@pytest.mark.usefixtures("private_env")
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
