"""Audio sources reach layout and the structural checks without a source PDF."""

import copy
import json
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction

import pytest
from test_audio import folded_readings, readings

from muse import inverse, layout, musicxml, navigate, piano, port, song, verify
from muse.model import Bar, Chord, Event, Head, Score, Staff, StaffName, Text
from muse.scorefile import FileBar


@pytest.fixture
def audio_source(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> pathlib.Path:
    source = readings(
        tmp_path / "Tune-C.audio",
        words=[{"end": 1, "line": 0, "lyric": "Sing", "start": 0}],
    )
    (tmp_path / "titles.json").write_text(json.dumps({"Tune": "Supplied title"}), encoding="utf-8")

    def refuse_pdf(*_args: object, **_kwargs: object) -> None:
        pytest.fail("audio entry point opened a source PDF")

    monkeypatch.setattr(song.pymupdf, "open", refuse_pdf)
    return source


@pytest.mark.parametrize("variant", [port.ORIGINAL, port.TONE, port.PIANO])
def test_audio_sheet_accepts_metadata_and_copies_score(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    variant: str,
) -> None:
    score = song.decode(audio_source)
    source = (score, song.song_of(audio_source, score))
    first = layout.Sheet(audio_source, tmp_path, variant, 1.15, source=source)
    second = layout.Sheet(audio_source, tmp_path, variant, 1.2, source=source)
    assert first.title == "Supplied title"
    assert "Supplied title" in first.style.read_text(encoding="utf-8")
    assert first.score is not score
    assert first.score is not second.score
    assert first.score.bars[0].voices[0][0].lyric == score.bars[0].voices[0][0].lyric
    first.set_lines({1})
    first.score.bars[0].voices[0][0].heads[0].step = "F"
    assert second.score.bars[0].voices[0][0].heads[0].step == "C"
    assert score.bars[0].voices[0][0].heads[0].step == "C"
    assert not any(bar.source_line for bar in second.score.bars)


def test_audio_lay_decodes_once_for_candidates_and_finish(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    decoded = layout.decode
    calls: list[pathlib.Path] = []
    trials: list[tuple[Score, song.Song]] = []

    def decode(path: pathlib.Path) -> Score:
        calls.append(path)
        return decoded(path)

    def candidate(
        src: pathlib.Path,
        work: pathlib.Path,
        variant: str,
        size: float,
        *,
        source: tuple[Score, song.Song] | None = None,
    ) -> layout.Candidate:
        assert source is not None
        trials.append(source)
        sheet = layout.Sheet(src, work, variant, size, source=source)
        sheet.score.bars[0].chords.clear()
        return {"fill": 1.0, "good": True, "held": True, "lines": 1, "lone": False, "share": 0.0, "size": size}

    def finish(
        src: pathlib.Path,
        work: pathlib.Path,
        variant: str,
        size: float,
        _beaten: object,
        *,
        source: tuple[Score, song.Song] | None = None,
    ) -> tuple[Score, pathlib.Path, float, float, int]:
        assert source is not None
        assert source is trials[0]
        sheet = layout.Sheet(src, work, variant, size, source=source)
        assert sheet.score.bars[0].chords
        return sheet.score, work / "final.mscz", size, port.BASE_DISTANCE, 1

    monkeypatch.setattr(layout, "decode", decode)
    monkeypatch.setattr(layout, "candidate", candidate)
    monkeypatch.setattr(layout, "finish", finish)
    monkeypatch.setattr(port, "sizes_between", lambda *_args: [1.15, 1.2])
    result = layout.lay(audio_source, tmp_path, port.ORIGINAL)
    assert calls == [audio_source]
    assert len(trials) == 2
    assert result[0].bars[0].chords


@pytest.mark.parametrize("refused", [False, True])
def test_audio_candidate_and_finish_use_the_supplied_score(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    refused: bool,
) -> None:
    score = song.decode(audio_source)
    source = (score, song.song_of(audio_source, score))
    probe = tmp_path / "generated.pdf"

    def no_decode(_path: pathlib.Path) -> Score:
        pytest.fail("layout trial decoded its source again")

    monkeypatch.setattr(layout, "decode", no_decode)
    monkeypatch.setattr(layout, "measure", lambda _sheet: ([10.0], 100.0))
    monkeypatch.setattr(layout, "render", lambda *_args: (tmp_path / "final.mscz", probe))
    monkeypatch.setattr(port, "system_starts", lambda _path: [1])
    monkeypatch.setattr(port, "page_fill", lambda _path: 1.0)
    monkeypatch.setattr(layout, "_fitted", lambda *_args: (set(), probe))
    monkeypatch.setattr(layout, "current_render", lambda *_args: probe)
    monkeypatch.setattr(layout, "_final_problems", lambda *_args: ["failed output check"] if refused else [])
    monkeypatch.setattr(layout.pdftext, "read", lambda _path: [object()])
    candidate = layout.candidate(audio_source, tmp_path, port.ORIGINAL, 1.15, source=source)
    assert candidate["good"]
    assert candidate["held"]
    assert candidate["lines"] == 1
    if refused:
        with pytest.raises(port.DoesNotFitError, match="failed output check"):
            layout.finish(audio_source, tmp_path, port.ORIGINAL, 1.15, source=source)
    else:
        finished = layout.finish(audio_source, tmp_path, port.ORIGINAL, 1.15, source=source)
        assert finished[0] is not score
        assert finished[0].bars[0].voices[0][0].lyric == score.bars[0].voices[0][0].lyric
        assert finished[-1] == 1


@pytest.mark.parametrize("reduced", [False, True])
def test_port_audio_import_preserves_timed_chords_and_lyrics(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    reduced: bool,
) -> None:
    (audio_source / "chords.lab").write_text("0\t1\tC:maj\n1\t4\tG:7\n", encoding="utf-8")
    (audio_source / "cues.json").write_text(
        json.dumps([{"bar": 1, "beat": 3.5, "kind": "fill", "stem": "piano", "text": "Piano fill"}]),
        encoding="utf-8",
    )
    score = song.decode(audio_source)
    if reduced:
        piano.reduce(score)
    before = copy.deepcopy(score)
    style = tmp_path / "import.mss"
    style.write_text("<Style/>", encoding="utf-8")
    captured: list[str] = []

    def run(*args: str) -> None:
        captured.append(pathlib.Path(args[-1]).read_text(encoding="utf-8"))
        target = pathlib.Path(args[args.index("-o") + 1])
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("score.mscx", "<museScore><Score/></museScore>")

    monkeypatch.setattr(port, "run", run)
    result = port.imported(score, tmp_path, "audio", style, clear=False)
    assert result.is_file()
    xml = ET.fromstring(captured[0])
    harmonies = xml.findall("./part/measure/harmony")
    assert [h.findtext("root/root-step") for h in harmonies] == ["C", "G"]
    assert [int(h.findtext("offset") or 0) for h in harmonies] == [0, musicxml.DIV]
    assert xml.findtext("./part/measure/note/lyric/text") == "Sing"
    cues = [
        direction
        for direction in xml.findall("./part/measure/direction")
        if direction.findtext("direction-type/words") == "Piano fill"
    ]
    assert len(cues) == 1
    assert cues[0].findtext("offset") == "120"
    assert score == before


def test_piano_audio_names_vocals_and_keeps_their_staff(audio_source: pathlib.Path) -> None:
    readings(
        audio_source,
        (4, 4, 4),
        notes=[{"end": start + 2, "pitch": 72, "start": start} for start in (0, 4, 8)],
        words=[{"end": 5, "line": 0, "lyric": "Sing", "start": 4}],
    )
    score = song.decode(audio_source)
    vocal = score.bars[1]
    vocal.texts.append(Text(0.0, 0.0, [("Verse: Sing", False, False)], above=True))
    for bar in score.bars:
        bar.others = [Staff()]
    vocal.others[0].texts.append(Text(0.0, 0.0, [("Keys", False, False)], above=True))
    vocal.others[0].voices = copy.deepcopy(score.bars[0].voices)
    score.others = [StaffName()]
    original = copy.deepcopy(vocal.voices)
    parts = piano.reduce(score)
    assert [(part.name, part.first, part.last) for part in parts] == [
        ("intro", 1, 1),
        ("vocal", 2, 2),
        ("outro", 3, 3),
    ]
    assert vocal.voices == original
    assert not vocal.others
    assert not score.others
    assert vocal.voices[0][0].lyric is not None


def test_piano_audio_without_words_is_instrumental(audio_source: pathlib.Path) -> None:
    (audio_source / "words.json").write_text("[]", encoding="utf-8")
    score = song.decode(audio_source)
    assert [(part.name, part.first, part.last) for part in piano.reduce(score)] == [("instrumental", 1, 1)]


@pytest.mark.parametrize("onset", [Fraction(1), Fraction(3)])
def test_verify_audio_chord_beat_uses_explicit_onset(
    audio_source: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    onset: Fraction,
) -> None:
    (audio_source / "chords.lab").write_text(f"0\t{onset}\tN\n{onset}\t4\tC:maj\n", encoding="utf-8")
    held = FileBar(chords=[(onset, 0, -1, "")])
    monkeypatch.setattr(verify.scorefile, "read", lambda _path: [[held]])
    assert verify.chord_beat_problems(audio_source, pathlib.Path("final.mscz")) == []
    held.chords = [(Fraction(), 0, -1, "")]
    assert verify.chord_beat_problems(audio_source, pathlib.Path("final.mscz"))


def test_pdf_chord_geometry_keeps_the_existing_single_chord_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    bar = Bar(1, 0, 0.0, 400.0, Fraction(4))
    bar.voices = [[Event(100.0, [Head(100.0, 0.0, "C", 5)], Fraction(1), onset=Fraction(1))]]
    bar.chords = [Chord(100.0, "C", 0, "")]
    monkeypatch.setattr(verify, "decode", lambda _path: Score([bar], [], []))
    held = FileBar(chords=[(Fraction(), 0, -1, "")])
    monkeypatch.setattr(verify.scorefile, "read", lambda _path: [[held]])
    assert verify.chord_beat_problems(pathlib.Path("Tune-C.pdf"), pathlib.Path("final.mscz")) == []
    held.chords = [(Fraction(1), 0, -1, "")]
    assert verify.chord_beat_problems(pathlib.Path("Tune-C.pdf"), pathlib.Path("final.mscz"))


def final_archive(path: pathlib.Path, pitch: int = 72) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "score.mscx",
            "<museScore><Score><Tempo><text>quarter = 60</text></Tempo>"
            '<Staff id="1"><Measure><voice><Chord><Note>'
            f"<pitch>{pitch}</pitch></Note></Chord></voice></Measure></Staff></Score></museScore>",
        )


@pytest.mark.parametrize("checker", ["verify", "inverse", "inverse_transposed"])
@pytest.mark.parametrize("corrupt", [False, True])
def test_audio_structural_entrypoints_accept_and_reject_notes(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    checker: str,
    *,
    corrupt: bool,
) -> None:
    transposed = checker == "inverse_transposed"
    if transposed:
        audio_source = audio_source.rename(tmp_path / "Tune-D.audio")
        (audio_source / "chords.lab").write_text("0\t4\tD:maj\n", encoding="utf-8")
        (audio_source / "melody.json").write_text(
            json.dumps([{"end": 4, "pitch": 74, "start": 0}]),
            encoding="utf-8",
        )
    final = tmp_path / "Tune" / ("Tune-D.mscz" if transposed else "Tune-C.mscz")
    final_archive(final, 74 if corrupt or transposed else 72)
    step = "D" if corrupt else "C"
    xml = (
        '<score-partwise><part id="P1"><measure number="1"><attributes>'
        "<divisions>48</divisions><key><fifths>0</fifths></key></attributes>"
        "<harmony><root><root-step>C</root-step></root></harmony>"
        f"<note><pitch><step>{step}</step><octave>5</octave></pitch><duration>192</duration><voice>1</voice></note>"
        "</measure></part></score-partwise>"
    )
    calls: list[list[str]] = []

    def mscore(args: list[str], _seconds: int, *, check: bool) -> None:
        assert check
        calls.append(args)
        target = pathlib.Path(args[args.index("-o") + 1])
        if "--transpose" in args:
            options = json.loads(args[args.index("--transpose") + 1])
            assert options["targetKey"] == 0
            assert options["direction"] == "down"
            final_archive(target, 74 if corrupt else 72)
        else:
            target.write_text(xml, encoding="utf-8")

    monkeypatch.setattr(verify.launch, "mscore", mscore)
    problems = (verify if checker == "verify" else inverse).check(audio_source, tmp_path, tmp_path)
    assert bool(problems) is corrupt
    assert calls
    assert calls[-1][-1].endswith(".mscz")
    if transposed:
        assert len(calls) == 2
        assert "--transpose" in calls[0]
    if corrupt:
        assert any("bar 1" in problem for problem in problems)


@pytest.mark.parametrize("corrupt", [False, True])
def test_audio_navigation_uses_folded_occurrence_order(
    audio_source: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    corrupt: bool,
) -> None:
    folded_readings(audio_source)
    (audio_source / "melody.json").write_text(
        json.dumps([
            {"end": start + 1, "pitch": pitch, "start": start}
            for start, pitch in zip((0, 4, 8, 12), (72, 76, 72, 79), strict=True)
        ]),
        encoding="utf-8",
    )
    played = [72, 76, 72, 81 if corrupt else 79]
    xml = (
        '<museScore><Score><Staff id="1">'
        + "".join(
            f"<Measure><voice><Chord><Note><pitch>{pitch}</pitch></Note></Chord></voice></Measure>" for pitch in played
        )
        + "</Staff></Score></museScore>"
    )

    def mscore(args: list[str], _seconds: int, *, check: bool) -> None:
        assert check
        assert "--unroll-repeats" in args
        target = pathlib.Path(args[args.index("-o") + 1])
        assert target.suffix == ".mscz"
        with zipfile.ZipFile(target, "w") as archive:
            archive.writestr("score.mscx", xml)

    monkeypatch.setattr(navigate.launch, "mscore", mscore)
    implied, rendered, problems = navigate.check(audio_source, tmp_path, tmp_path)
    assert (implied, rendered) == (4, 4)
    assert bool(problems) is corrupt
    if corrupt:
        assert "position 4" in problems[0]
