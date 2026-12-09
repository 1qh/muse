"""A cache must never hide a stale file."""

import json
import pathlib
import shutil
import subprocess
import threading
import time
import types
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from muse import build, buildcache, launch, mode, preflight


def setup(
    tmp_path: pathlib.Path,
) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path, pathlib.Path, str, buildcache.CacheRecord]:
    source, style, code, out = (tmp_path / n for n in ("s.pdf", "s.mss", "c.py", "o.pdf"))
    for path in (source, style, code, out):
        path.write_text("a")
    key = buildcache.key_of(source, "song", [code], style=style)
    return source, style, code, out, key, buildcache.record(key, [out])


def test_an_unchanged_build_is_fresh(tmp_path: pathlib.Path) -> None:
    source, style, code, out, _key, entry = setup(tmp_path)
    assert buildcache.fresh(entry, buildcache.key_of(source, "song", [code], style=style), [out])


def test_changing_source_style_code_or_song_forces_a_rebuild(tmp_path: pathlib.Path) -> None:
    source, style, code, out, _key, entry = setup(tmp_path)
    for path in (source, style, code):
        path.write_text("b")
        assert not buildcache.fresh(entry, buildcache.key_of(source, "song", [code], style=style), [out])
        path.write_text("a")
    assert not buildcache.fresh(entry, buildcache.key_of(source, "other", [code], style=style), [out])


def test_a_changed_or_missing_output_forces_a_rebuild(tmp_path: pathlib.Path) -> None:
    _source, _style, _code, out, key, entry = setup(tmp_path)
    out.write_text("edited")
    assert not buildcache.fresh(entry, key, [out])
    out.unlink()
    assert not buildcache.fresh(entry, key, [out])


def test_a_sheets_key_holds_the_code_that_shapes_it_and_no_check() -> None:
    names = {p.name for p in buildcache.sheet_code()}
    assert {"layout.py", "port.py", "piano.py", "musicxml.py", "main.js", "manifest.json"} <= names
    assert not names & {
        "gate.py",
        "verify.py",
        "inverse.py",
        "publish.py",
        "status.py",
        "report.py",
        "preflight.py",
        "build.py",
    }


def test_workers_follow_the_cores_never_a_load_sample() -> None:
    assert build.free_workers(19, cores=8) == 8
    assert build.free_workers(2, cores=10) == 2
    assert build.free_workers(0, cores=10) == 1


def test_a_module_a_sheet_writer_imports_joins_the_key(tmp_path: pathlib.Path) -> None:
    (tmp_path / "layout.py").write_text("from muse import helper\n")
    (tmp_path / "helper.py").write_text("from muse.deep import x\n")
    (tmp_path / "deep.py").write_text("")
    (tmp_path / "unused.py").write_text("")
    for name in set(buildcache.SHEET_WRITERS) - {"layout"}:
        (tmp_path / f"{name}.py").write_text("")
    names = {p.name for p in buildcache.sheet_code(tmp_path)}
    assert {"layout.py", "helper.py", "deep.py"} <= names
    assert "unused.py" not in names


def test_a_failing_code_check_stops_the_rest() -> None:
    calls = []

    def check(command: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        return subprocess.CompletedProcess(command, 1, "boom", "")

    assert preflight.code_problems(check)[0].startswith("tests: boom")
    assert len(calls) == 1


def test_a_song_with_no_piano_part_or_a_refused_source_is_named(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    source = tmp_path / "x.pdf"
    source.write_text("x")
    monkeypatch.setattr(preflight, "decode", lambda _: object())
    monkeypatch.setattr(preflight, "song_of", lambda *_: "song")
    monkeypatch.setattr(preflight.piano, "parts", lambda _: [])
    assert preflight.song_problem(source) == "no piano part resolved"
    monkeypatch.setattr(preflight, "decode", lambda _: (_ for _ in ()).throw(ValueError("bad font")))
    assert "bad font" in preflight.song_problem(source)


def test_build_key_covers_the_extension() -> None:
    names = {p.name for p in buildcache.code_files()}
    assert {"main.js", "manifest.json"} <= names


def test_songs_build_in_the_owners_priority_order_then_by_name(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "PRIORITY.txt").write_text("Zeta Beta\n", encoding="utf-8")
    monkeypatch.setenv("MUSE_PRIVATE", str(tmp_path))
    monkeypatch.setattr(build, "song_of", lambda src: types.SimpleNamespace(name=src.stem.split("-")[0]))
    sources = [pathlib.Path(f"{name}-Em.pdf") for name in ("Alpha", "Beta", "Gamma", "Zeta")]
    assert [src.stem.split("-")[0] for src in build.ordered(sources)] == ["Zeta", "Beta", "Alpha", "Gamma"]


def test_a_build_gives_each_song_worker_its_share_of_launch_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(launch.SLOTS_VARIABLE, "3")
    assert launch.slots() == 3
    monkeypatch.delenv(launch.SLOTS_VARIABLE)
    assert launch.slots() >= 1


def test_a_print_mode_build_is_never_reused_as_strict(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "Song-Em.pdf"
    source.write_bytes(b"pdf")
    monkeypatch.setattr(build, "song_of", lambda _: types.SimpleNamespace(name="Song"))
    monkeypatch.setattr(mode, "PRINT", False)
    strict = build.variant_key(source, "original")
    monkeypatch.setattr(mode, "PRINT", True)
    assert build.variant_key(source, "original") != strict


class FinishedChild:
    """A song worker that has already exited with a given code."""

    def __init__(self, code: int, stderr: bytes = b"") -> None:
        self.code = code
        self.stderr = stderr
        self.pid = 0

    def wait(self) -> int:
        return self.code

    @property
    def returncode(self) -> int:
        """Read the completed child's exit code.

        Returns:
            Its exit code.

        """
        return self.code

    def communicate(self) -> tuple[None, bytes]:
        """Read the completed child's captured diagnostics.

        Returns:
            No captured stdout, and the stderr the child printed.

        """
        return None, self.stderr

    def poll(self) -> int:
        return self.code


def test_a_song_child_hands_back_its_report_or_its_refusal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    monkeypatch.setattr(build, "song_of", lambda _: SimpleNamespace(name="Song"))

    def finished(
        code: int,
        report: dict[str, str] | None,
        reason: str | None,
        stderr: bytes = b"",
    ) -> Callable[..., FinishedChild]:
        def start(argv: list[str], **_: object) -> FinishedChild:
            assert argv[3] == build.CHILD_FLAG
            (tmp_path / "Song-refusal.txt").unlink(missing_ok=True)
            if report is not None:
                (tmp_path / "Song-report.json").write_text(json.dumps(report), encoding="utf-8")
            if reason is not None:
                (tmp_path / "Song-refusal.txt").write_text(reason, encoding="utf-8")
            return FinishedChild(code, stderr)

        return start

    monkeypatch.setattr(build.subprocess, "Popen", finished(0, {"song": "Song"}, None))
    assert build.child(tmp_path / "Song-Em.pdf", tmp_path, tmp_path) == ({"song": "Song"}, "")
    monkeypatch.setattr(build.subprocess, "Popen", finished(2, None, "no size fits"))
    assert build.child(tmp_path / "Song-Em.pdf", tmp_path, tmp_path) == (None, "no size fits")
    monkeypatch.setattr(build.subprocess, "Popen", finished(-9, None, None))
    assert build.child(tmp_path / "Song-Em.pdf", tmp_path, tmp_path) == (None, "child exited -9: it printed nothing")
    traceback = b"Traceback (most recent call last):\n  File x\nxml.etree.ElementTree.ParseError: not well-formed\n"
    monkeypatch.setattr(build.subprocess, "Popen", finished(1, None, None, traceback))
    _, reason = build.child(tmp_path / "Song-Em.pdf", tmp_path, tmp_path)
    assert "ParseError: not well-formed" in reason


def test_a_pass_recorded_under_1_folder_matches_the_same_bytes_under_another(tmp_path: pathlib.Path) -> None:
    """A song gated in its staging folder keeps its pass once the identical files sit in the sheets repo."""
    stage, repo = tmp_path / "stage", tmp_path / "repo"
    for root in (stage, repo):
        (root / "Song").mkdir(parents=True)
        (root / "Song" / "Song.pdf").write_bytes(b"pdf")
    recorded = buildcache.record("k", [stage / "Song" / "Song.pdf"], root=stage)
    assert buildcache.fresh(recorded, "k", [repo / "Song" / "Song.pdf"], root=repo)
    (repo / "Song" / "Song.pdf").write_bytes(b"other")
    assert not buildcache.fresh(recorded, "k", [repo / "Song" / "Song.pdf"], root=repo)
    assert not buildcache.fresh(recorded, "k", [repo / "Song" / "Song.pdf"])


def test_a_publishing_child_gates_its_staged_song_and_a_plain_build_does_not(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    gated: list[tuple[pathlib.Path, tuple[str, ...]]] = []
    monkeypatch.setattr(build, "song", lambda *_: None)
    monkeypatch.setattr(build, "song_of", lambda _src: SimpleNamespace(name="Song"))
    monkeypatch.setattr(build.gate, "verdicts", lambda _src, out, _work, names: gated.append((out, names)) or {"Song": []})
    source = tmp_path / "Song-Am.pdf"
    build.child_main(source, tmp_path / "stage", tmp_path / "work")
    assert gated == []
    build.child_main(source, tmp_path / "stage", tmp_path / "work", tmp_path / "sources")
    assert gated == [(tmp_path / "stage", ("Song",))]


def test_a_publishing_build_purges_once_after_its_last_song(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    purged: list[pathlib.Path] = []
    monkeypatch.setattr(build, "child", lambda *_: ({"song": "Song"}, ""))
    monkeypatch.setattr(build, "_collect", lambda _pool, jobs, *_: [job.result() for job in jobs])
    monkeypatch.setattr(build.publish, "purge", purged.append)
    places = (tmp_path / "src", tmp_path / "out", tmp_path / "work", tmp_path / "stage", True)
    build._run([tmp_path / "a.pdf", tmp_path / "b.pdf"], 2, places, ([], [], []), time.monotonic())
    assert purged == [tmp_path / "out"]
    purged.clear()
    build._run([tmp_path / "a.pdf"], 1, (*places[:4], False), ([], [], []), time.monotonic())
    assert purged == []


def test_a_run_naming_its_own_build_state_never_writes_the_published_records(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    monkeypatch.setenv("MUSE_PRIVATE", str(tmp_path / "private"))
    monkeypatch.delenv("MUSE_BUILD_STATE", raising=False)
    assert buildcache.state_path("Song") == tmp_path / "private" / "build-state" / "Song.json"
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "trial"))
    assert buildcache.state_path("Song") == tmp_path / "trial" / "Song.json"


@pytest.mark.usefixtures("private_env")
def test_a_build_installs_the_extension_before_any_song_starts_a_server(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A served MuseScore reads its extensions at start, so one started first never finds a fresh install."""
    order: list[str] = []
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    monkeypatch.setattr(build.launch, "mscore_command", lambda: "mscore")
    monkeypatch.setattr(build.launch, "tool_answers", lambda _command: True)
    monkeypatch.setattr(build.port, "require_font", lambda: None)
    monkeypatch.setattr(build.launch, "require_serve", lambda: None)
    monkeypatch.setattr(build, "song_sources", lambda _src: [tmp_path / "Song-Am.pdf"])
    monkeypatch.setattr(build, "ordered", lambda sources: sources)
    monkeypatch.setattr(build, "free_workers", lambda _count: 1)
    monkeypatch.setattr(build.layout, "install_extension", lambda: order.append("install") or "extension://x")
    monkeypatch.setattr(build, "_run", lambda *_: order.append("songs"))
    monkeypatch.setattr(build, "_record", lambda *_: None)
    monkeypatch.setattr(build.sys, "argv", ["muse.build", str(tmp_path), str(tmp_path / "out"), str(tmp_path / "work")])
    build.main()
    assert order == ["install", "songs"]


def test_a_server_started_before_an_extension_install_is_replaced_before_running_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A served MuseScore reads its extensions at start, so 1 started before a fresh install cannot run it."""
    made: list[object] = []
    stopped: list[object] = []

    class FakeServer:
        def __init__(self, _command: str) -> None:
            self.started = len(made)
            made.append(self)

        @staticmethod
        def run(*_: object) -> str:
            return ""

        def stop(self) -> None:
            stopped.append(self)

    monkeypatch.setattr(launch, "Server", FakeServer)
    monkeypatch.setattr(launch, "SERVERS", {})
    monkeypatch.setattr(launch, "STARTED", {})
    monkeypatch.setattr(launch, "INSTALLED", {})
    monkeypatch.setattr(launch, "slots", lambda: 1)
    monkeypatch.setattr(launch, "count_launch", lambda: None)
    job = tmp_path / "job.json"
    launch.served(job, 10, command="mscore")
    launch.INSTALLED["extension://x"] = 0.5
    launch.served(job, 10, extension="extension://x", command="mscore")
    assert len(made) == 2
    assert stopped == [made[0]]
    launch.served(job, 10, extension="extension://x", command="mscore")
    assert len(made) == 2


def test_a_waiter_gets_a_fresh_server_when_the_holder_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: pathlib.Path,
) -> None:
    """A failed job frees its slot while another thread waits, and the waiter starts a server rather than starving."""
    made: list[object] = []
    holding = threading.Event()
    release = threading.Event()

    class FakeServer:
        def __init__(self, _command: str) -> None:
            self.started = 0.0
            self.first = not made
            made.append(self)

        def run(self, *_: object) -> str:
            if self.first:
                holding.set()
                release.wait(5)
                msg = "mscore"
                raise subprocess.TimeoutExpired(msg, 1)
            return ""

        def stop(self) -> None:
            pass

    monkeypatch.setattr(launch, "Server", FakeServer)
    monkeypatch.setattr(launch, "SERVERS", {})
    monkeypatch.setattr(launch, "STARTED", {})
    monkeypatch.setattr(launch, "INSTALLED", {})
    monkeypatch.setattr(launch, "slots", lambda: 1)
    monkeypatch.setattr(launch, "count_launch", lambda: None)
    job = tmp_path / "job.json"
    failed: list[BaseException] = []

    def holder() -> None:
        try:
            launch.served(job, 10, command="mscore")
        except subprocess.TimeoutExpired as error:
            failed.append(error)

    first = threading.Thread(target=holder)
    first.start()
    assert holding.wait(5)
    answers: list[str] = []
    waiter = threading.Thread(target=lambda: answers.append(launch.served(job, 10, command="mscore")))
    waiter.start()
    release.set()
    first.join(5)
    waiter.join(10)
    assert not waiter.is_alive()
    assert answers == [""]
    assert len(failed) == 1
    assert len(made) == 2


def test_a_pool_wait_gives_up_naming_the_wait(monkeypatch: pytest.MonkeyPatch, tmp_path: pathlib.Path) -> None:
    """A thread finding every slot held past its wait refuses as a machine fault, naming the seconds it waited."""
    monkeypatch.setattr(launch, "SERVERS", {"mscore": launch.queue.Queue()})
    monkeypatch.setattr(launch, "STARTED", {"mscore": 1})
    monkeypatch.setattr(launch, "slots", lambda: 1)
    monkeypatch.setattr(launch, "POOL_WAIT_JOBS", 0.1)
    with pytest.raises(launch.MachineUnavailableError, match="no served MuseScore came free in 1 seconds"):
        launch.served(tmp_path / "job.json", 10, command="mscore")


def test_a_trial_run_names_its_own_records_folder(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A scratch sheets folder needs MUSE_BUILD_STATE; the sheets repo itself, or a named folder, passes."""
    monkeypatch.delenv("MUSE_BUILD_STATE", raising=False)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    with pytest.raises(SystemExit, match="MUSE_BUILD_STATE"):
        buildcache.require_own_state(scratch)
    sheets = tmp_path / "sheets"
    sheets.mkdir()
    git = shutil.which("git")
    assert git is not None
    subprocess.run([git, "init", "-q", str(sheets)], check=True)
    subprocess.run(
        [git, "-C", str(sheets), "remote", "add", "origin", "https://github.com/owner/muse-sheets.git"],
        check=True,
    )
    buildcache.require_own_state(sheets)
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    buildcache.require_own_state(scratch)
