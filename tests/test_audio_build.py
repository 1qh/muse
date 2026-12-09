"""Audio sources keep their identity through builds, practice and reporting."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
from typing import TYPE_CHECKING

import pytest
from test_audio import readings

from muse import build, buildcache, chordnames, fullcheck, gate, launch, layout, port, practice, publish, report, song

if TYPE_CHECKING:
    from muse.model import Score


@pytest.fixture
def source(tmp_path: pathlib.Path) -> pathlib.Path:
    folder = readings(
        tmp_path / "Night-Song-D.audio",
        chords="0\t4\tD:maj\n",
        notes=[{"end": 4, "pitch": 74, "start": 0}],
    )
    (tmp_path / "titles.json").write_text(json.dumps({"Night-Song": "A night song"}), encoding="utf-8")
    (folder / "recording.mp3").write_bytes(b"private recording")
    return folder


def test_practice_finds_and_names_audio(source: pathlib.Path) -> None:
    found = practice.find_source([source.parent], "Night-Song")
    assert found == source
    info = song.song_of(found)
    assert (info.name, info.title, info.source_key) == ("Night-Song", "A night song", "D")
    assert not info.orchestral


def test_practice_matches_the_complete_name(source: pathlib.Path) -> None:
    with pytest.raises(FileNotFoundError, match="Night: no source"):
        practice.find_source([source.parent], "Night")


def test_ordering_does_not_decode_invalid_audio(source: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MUSE_PRIVATE", str(source.parent))
    (source.parent / build.PRIORITY).write_text("Night-Song", encoding="utf-8")
    missing = source.parent / "Absent-C.audio"
    (source.parent / "titles.json").unlink()
    assert build.ordered([missing, source]) == [source, missing]


def test_audio_builds_all_variants_and_keeps_generated_pairs(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    work, stage = tmp_path / "work", tmp_path / "stage"
    monkeypatch.setenv("MUSE_BUILD_STATE", str(tmp_path / "state"))
    seen: list[tuple[pathlib.Path, str]] = []

    def lay(src: pathlib.Path, folder: pathlib.Path, variant: str) -> tuple[Score, pathlib.Path, float, float, int]:
        seen.append((src, variant))
        final = folder / f"Night-Song-{variant}-1.15-final.mscz"
        final.write_bytes(variant.encode())
        final.with_name(final.stem + "-layout.pdf").write_bytes(f"pdf:{variant}".encode())
        final.with_name(final.stem + "-layout.mpos").write_text(variant, encoding="utf-8")
        return song.decode(src), final, 1.15, 10.0, 1

    def current(
        src: pathlib.Path,
        state: dict[str, buildcache.CacheRecord],
        variant: str,
        outputs: list[pathlib.Path],
    ) -> tuple[str, bool]:
        del state, outputs
        assert src == source
        return variant, False

    def drop(path: pathlib.Path) -> None:
        assert path == stage / "Night-Song/Night-Song-D.mscz"

    monkeypatch.setattr(layout, "lay", lay)
    monkeypatch.setattr(build, "_current", current)
    monkeypatch.setattr(chordnames, "drop_chord_path", drop)
    result = build.song(source, stage, work)
    assert sorted(seen) == sorted((source, variant) for variant in (port.ORIGINAL, port.TONE, port.PIANO))
    built = result["built"]
    assert isinstance(built, list)
    assert set(built) == {port.ORIGINAL, port.TONE, port.PIANO}
    assert result["song"] == "Night-Song"
    assert result["parts"]
    info = song.song_of(source)
    assert {str(path.relative_to(stage)) for path in stage.rglob("*") if path.is_file()} == info.files()
    for name in (info.original_pdf, info.tone_pdf, info.piano_pdf):
        assert port.pairs(port.paired(work, name), stage / name)
    assert (work / "Night-Song-tone.mscz").read_bytes() == b"tone"
    assert (work / "Night-Song-piano-final.mscz").read_bytes() == b"piano"
    saved = json.loads((work / "Night-Song-report.json").read_text(encoding="utf-8"))
    assert saved["song"] == "Night-Song"
    assert set(saved["built"]) == {"original", "tone", "piano"}


@pytest.mark.parametrize("suffixes", [(".audio",), (".pdf",), (".audio", ".pdf")])
def test_tools_follow_selected_source_kinds(suffixes: tuple[str, ...], monkeypatch: pytest.MonkeyPatch) -> None:
    needed: list[tuple[str, str | None]] = []

    def require(*tools: tuple[str, str | None]) -> None:
        needed.extend(tools)

    def which(name: str) -> str:
        return name if "/" in name else f"/tools/{name}"

    monkeypatch.setattr(launch, "require_tools", require)
    monkeypatch.setattr(build.toolpath, "which", which)
    monkeypatch.setenv("MUSE_HOMR", "/tools/homr")
    monkeypatch.setenv("MUSE_AUDIOCHECK", "/custom/check")
    gate.require_gate_tools([pathlib.Path(f"Tune-C{suffix}") for suffix in suffixes])
    assert ("pdftotext", "/tools/pdftotext") in needed
    assert ("homr" in dict(needed)) == (".pdf" in suffixes)
    assert ("audiocheck" in dict(needed)) == (".audio" in suffixes)
    if ".audio" in suffixes:
        assert dict(needed)["audiocheck"] == "/custom/check"


@pytest.mark.usefixtures("private_env")
def test_gated_child_main_checks_audio_tools_without_homr(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    needed: list[str] = []
    calls: list[tuple[pathlib.Path, ...]] = []
    stage, work = tmp_path / "stage", tmp_path / "work"

    def require(*tools: tuple[str, str | None]) -> None:
        needed.extend(name for name, _ in tools)

    def nothing(*args: object, **kwargs: object) -> None:
        del args, kwargs

    def child(*paths: pathlib.Path) -> None:
        calls.append(paths)

    monkeypatch.setattr(launch, "ignore_terminal_stops", nothing)
    monkeypatch.setattr(launch, "require_mscore", nothing)
    monkeypatch.setattr(launch, "require_tools", require)
    monkeypatch.setattr(build.faulthandler, "register", nothing)
    monkeypatch.setattr(build, "child_main", child)
    monkeypatch.setattr(sys, "argv", ["muse.build", "--song", str(source), str(stage), str(work), str(source.parent)])
    build.main()
    assert set(needed) == {"audiocheck", "pdftotext"}
    assert calls == [(source, stage, work, source.parent)]


def test_child_records_audio_metadata_refusal_without_decoding_again(source: pathlib.Path, tmp_path: pathlib.Path) -> None:
    (source.parent / "titles.json").unlink()
    work = tmp_path / "new-work"
    with pytest.raises(SystemExit) as refused:
        build.child_main(source, tmp_path / "stage", work)
    assert refused.value.code == build.CHILD_REFUSED_EXIT
    reason = (work / "Night-Song-refusal.txt").read_text(encoding="utf-8")
    assert "titles.json" in reason


@pytest.mark.parametrize("verdict", [{}, {"Night-Song": ["audio comparison failed"]}, {"Night-Song": []}])
def test_child_gates_the_audio_song_and_refuses_missing_or_failed_evidence(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict: dict[str, list[str]],
) -> None:
    stage, work = tmp_path / "stage", tmp_path / "work"

    def built(src: pathlib.Path, out: pathlib.Path, folder: pathlib.Path) -> dict[str, object]:
        assert (src, out, folder) == (source, stage, work)
        return {}

    def judge(
        src_dir: pathlib.Path,
        out: pathlib.Path,
        folder: pathlib.Path,
        names: tuple[str, ...],
    ) -> dict[str, list[str]]:
        assert (src_dir, out, folder, names) == (source.parent, stage, work, ("Night-Song",))
        return verdict

    monkeypatch.setattr(build, "song", built)
    monkeypatch.setattr(gate, "verdicts", judge)
    if verdict == {"Night-Song": []}:
        build.child_main(source, stage, work, source.parent)
        assert not (work / "Night-Song-refusal.txt").exists()
    else:
        with pytest.raises(SystemExit) as refused:
            build.child_main(source, stage, work, source.parent)
        assert refused.value.code == build.CHILD_REFUSED_EXIT
        assert (work / "Night-Song-refusal.txt").read_text(encoding="utf-8") == (
            "Night-Song: child gate failed: audio comparison failed"
            if verdict
            else "Night-Song: child gate failed: no verdict recorded"
        )


def test_child_passes_the_audio_folder_and_source_roots_unchanged(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage, work = tmp_path / "stage", tmp_path / "work"
    work.mkdir()
    payload = {"song": "Night-Song"}
    (work / "Night-Song-report.json").write_text(json.dumps(payload), encoding="utf-8")

    class Child:
        returncode = 0

        @staticmethod
        def communicate() -> tuple[bytes, bytes]:
            return b"", b""

    def spawn(argv: list[str], **kwargs: object) -> Child:
        assert argv == [
            sys.executable,
            "-m",
            "muse.build",
            "--song",
            str(source),
            str(stage),
            str(work),
            str(source.parent),
        ]
        assert kwargs["start_new_session"] is True
        assert kwargs["stdin"] == subprocess.DEVNULL
        return Child()

    monkeypatch.setattr(subprocess, "Popen", spawn)
    assert build.child(source, stage, work, source.parent) == (payload, "")


def test_publish_stages_only_built_sheets_and_keeps_audio_source_roots(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage, out, work = tmp_path / "stage", tmp_path / "out", tmp_path / "work"
    info = song.song_of(source)
    (stage / info.name).mkdir(parents=True)
    for name in info.files():
        (stage / name).write_bytes(name.encode())

    def resync(where: pathlib.Path) -> None:
        assert where == out

    def publish_one(places: publish.Places, names: tuple[str, ...], *, purging: bool) -> dict[str, list[str]]:
        assert places == publish.Places(source.parent, out, work)
        assert names == (info.name,)
        assert purging is False
        assert {str(path.relative_to(out)) for path in out.rglob("*") if path.is_file()} == info.files()
        return {info.name: ["audio comparison failed"]}

    monkeypatch.setattr(publish, "resync", resync)
    monkeypatch.setattr(publish, "publish", publish_one)
    assert build.publish_song(source.parent, out, work, stage, info.name) == "audio comparison failed"
    assert (source / "recording.mp3").read_bytes() == b"private recording"


def test_fullcheck_routes_audio_back_to_the_song_gate(
    source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    info = song.song_of(source)

    def check(src: pathlib.Path, out: pathlib.Path, work: pathlib.Path) -> tuple[list[str], list[str]]:
        assert (src, out, work) == (source, tmp_path / "out", tmp_path / "work")
        return ["audio comparison failed"], ["recording checked"]

    monkeypatch.setattr(gate, "check_song", check)
    assert fullcheck.problems(source, tmp_path / "out", tmp_path / "work", info) == (
        ["audio comparison failed"],
        ["recording checked"],
    )


def test_report_labels_audio_without_fabricating_pdf_pages(source: pathlib.Path) -> None:
    rows = report.lines(source)
    assert rows[0] == "1 audio:Night-Song-D.audio/grid.txt len=4 [D] A D5:4"
    assert rows[-1] == "bars 1 flags 0"


def test_report_preserves_pdf_page_labels(monkeypatch: pytest.MonkeyPatch, source: pathlib.Path) -> None:
    score = song.decode(source)
    score.bars[0].page = 2

    def decode(src: pathlib.Path) -> Score:
        assert src == pathlib.Path("Tune-D.pdf")
        return score

    monkeypatch.setattr(report, "decode", decode)
    assert report.lines(pathlib.Path("Tune-D.pdf"))[0] == "1 p2 len=4 [D] A D5:4"
