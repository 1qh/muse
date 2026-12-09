"""Read a writer's own MuseScore file from its MusicXML export into the score model."""

import json
import pathlib
import xml.etree.ElementTree as ET
import zipfile
from fractions import Fraction

import pytest

from muse import build, musicxml, song, writerfile
from muse.audio import TimedChord
from muse.model import Bar, Score, StaffName


def measure(notes: str) -> str:
    return (
        "<measure number='1'><attributes><divisions>1</divisions>"
        "<time><beats>4</beats><beat-type>4</beat-type></time></attributes>"
        f"{notes}</measure>"
    )


WHOLE = (
    "<note><pitch><step>{step}</step><octave>4</octave></pitch>"
    "<duration>4</duration><voice>1</voice><type>whole</type></note>"
)


def test_a_second_part_of_1_staff_reads_as_the_second_staff() -> None:
    root = ET.fromstring(
        "<score-partwise>"
        f"<part id='P1'>{measure(WHOLE.format(step='C'))}</part>"
        f"<part id='P2'>{measure(WHOLE.format(step='G'))}</part>"
        "</score-partwise>",
    )
    score = writerfile.read(root, "fixture")
    assert score.others
    bar = score.bars[0]
    assert [head.step for voice in bar.voices for event in voice for head in event.heads] == ["C"]
    assert [head.step for voice in bar.others[0].voices for event in voice for head in event.heads] == ["G"]


def test_an_instrument_change_reads_its_instrument_and_0_based_program() -> None:
    bar = measure("<sound><instrument-change id='P1-I2'/></sound>" + WHOLE.format(step="C"))
    root = ET.fromstring(
        "<score-partwise><part-list><score-part id='P1'><part-name>Piano</part-name>"
        "<score-instrument id='P1-I1'><instrument-name>Piano</instrument-name>"
        "<instrument-sound>keyboard.piano</instrument-sound></score-instrument>"
        "<score-instrument id='P1-I2'><instrument-name>Violin</instrument-name>"
        "<instrument-sound>strings.violin</instrument-sound></score-instrument>"
        "<midi-instrument id='P1-I1'><midi-program>1</midi-program></midi-instrument>"
        "<midi-instrument id='P1-I2'><midi-program>41</midi-program></midi-instrument>"
        "</score-part></part-list>"
        f"<part id='P1'>{bar}</part>"
        "</score-partwise>",
    )
    (change,) = writerfile.read(root, "fixture").bars[0].instrument_changes
    assert (change.name, change.musicxml_id, change.program) == ("Violin", "strings.violin", 40)


def test_a_note_with_no_pitch_and_no_rest_is_refused() -> None:
    with pytest.raises(writerfile.WriterFileError, match="no pitch"):
        writerfile.head_of(ET.fromstring("<note><duration>4</duration></note>"), 0.0)
    assert writerfile.head_of(ET.fromstring("<note><rest/><duration>4</duration></note>"), 0.0) is None


def test_a_volta_with_no_number_is_refused() -> None:
    bar = Bar(1, 0, 0.0, 0.0, Fraction(4))
    with pytest.raises(writerfile.WriterFileError, match="volta"):
        writerfile.barline_into(ET.fromstring("<barline><ending type='start'/></barline>"), bar)


def test_an_instrument_change_to_an_instrument_with_no_program_is_refused() -> None:
    bar = measure("<sound><instrument-change id='P1-I2'/></sound>" + WHOLE.format(step="C"))
    root = ET.fromstring(
        "<score-partwise><part-list><score-part id='P1'><part-name>Piano</part-name>"
        "<score-instrument id='P1-I2'><instrument-name>Violin</instrument-name>"
        "<instrument-sound>strings.violin</instrument-sound></score-instrument>"
        f"</score-part></part-list><part id='P1'>{bar}</part></score-partwise>",
    )
    with pytest.raises(writerfile.WriterFileError, match="no MIDI program"):
        writerfile.read(root, "fixture")


def test_a_named_song_without_a_source_is_refused(tmp_path: pathlib.Path) -> None:
    (tmp_path / "BanLong-Fm.pdf").write_bytes(b"%PDF-1.4")
    with pytest.raises(SystemExit, match="BanLong-Fm"):
        build._named_sources(tmp_path, ["BanLong-Fm"])


def test_a_chord_keeps_its_degrees_as_the_writer_printed_them() -> None:
    def chord(degrees: str) -> str:
        return writerfile.chord_of(
            ET.fromstring(
                "<harmony><root><root-step>A</root-step></root><kind text='m9'>minor-ninth</kind>"
                + degrees
                + "</harmony>",
            ),
            Fraction(0),
        ).kind

    def degree(value: int, alter: int, kind: str) -> str:
        return (
            f"<degree><degree-value>{value}</degree-value><degree-alter>{alter}</degree-alter>"
            f"<degree-type>{kind}</degree-type></degree>"
        )

    assert chord(degree(11, 0, "add")) == "m9add11"
    assert chord(degree(5, -1, "alter")) == "m9b5"
    assert chord(degree(3, 0, "subtract")) == "m9no3"
    assert chord("") == "m9"


def test_an_instrument_change_to_an_unlisted_instrument_is_refused() -> None:
    bar = measure("<sound><instrument-change id='P1-I9'/></sound>" + WHOLE.format(step="C"))
    root = ET.fromstring(f"<score-partwise><part id='P1'>{bar}</part></score-partwise>")
    with pytest.raises(writerfile.WriterFileError, match="P1-I9"):
        writerfile.read(root, "fixture")


def test_change_words_reads_each_measure_s_instrument_change_text_without_markup(tmp_path: pathlib.Path) -> None:
    mscz = tmp_path / "song.mscz"
    with zipfile.ZipFile(mscz, "w") as archive:
        archive.writestr(
            "song.mscx",
            "<museScore><Score><Staff id='1'><Measure><voice/></Measure><Measure><voice>"
            "<InstrumentChange><text>To Violin</text></InstrumentChange>"
            "<InstrumentChange><text><font size='1'/>To Piano</text></InstrumentChange>"
            "</voice></Measure></Staff></Score></museScore>",
        )
    assert writerfile.change_words(mscz) == {2: ["To Violin", "To Piano"]}


SEXTUPLET_NOTE = (
    "<note><pitch><step>C</step><octave>5</octave></pitch><duration>1</duration><voice>1</voice>"
    "<type>16th</type><time-modification><actual-notes>6</actual-notes><normal-notes>4</normal-notes>"
    "</time-modification>{notations}</note>"
)


def test_a_tuplet_keeps_the_writer_s_grouping() -> None:
    first = SEXTUPLET_NOTE.format(notations="<notations><tuplet type='start'/></notations>")
    middle = SEXTUPLET_NOTE.format(notations="")
    last = SEXTUPLET_NOTE.format(notations="<notations><tuplet type='stop'/></notations>")
    rest = "<note><rest/><duration>{d}</duration><voice>1</voice><type>{t}</type></note>"
    notes = first + middle * 4 + last + rest.format(d=2, t="eighth") + rest.format(d=8, t="half")
    divided = measure(notes).replace("<divisions>1</divisions>", "<divisions>4</divisions>")
    score = writerfile.read(ET.fromstring(f"<score-partwise><part id='P1'>{divided}</part></score-partwise>"), "fixture")
    score.minor = False
    written = ET.fromstring(musicxml.write(score).encode())
    kinds = [tuplet.get("type") for tuplet in written.iter("tuplet")]
    assert kinds == ["start", "stop"]


def test_three_parts_keep_their_names_and_write_as_three_parts() -> None:
    names = (
        "<part-list><score-part id='P1'><part-name>Lead</part-name></score-part>"
        "<score-part id='P2'><part-name>Piano &amp; keys</part-name>"
        "<part-abbreviation>Pno.</part-abbreviation></score-part>"
        "<score-part id='P3'><part-name>Bass</part-name><part-abbreviation>B.</part-abbreviation></score-part></part-list>"
    )
    parts = "".join(
        f"<part id='P{number}'>{measure(WHOLE.format(step=step))}</part>" for number, step in enumerate(("C", "E", "G"), 1)
    )
    score = writerfile.read(ET.fromstring(f"<score-partwise>{names}{parts}</score-partwise>"), "fixture")
    assert score.others == [StaffName("Piano & keys", "Pno."), StaffName("Bass", "B.")]
    assert [
        head.step for staff in score.bars[0].others for voice in staff.voices for event in voice for head in event.heads
    ] == ["E", "G"]
    written = ET.fromstring(musicxml.write(score))
    assert [part.get("id") for part in written.findall("part")] == ["P1", "P2", "P3"]
    assert [part.findtext("part-name") for part in written.findall("part-list/score-part")] == [
        "",
        "Piano & keys",
        "Bass",
    ]
    assert [part.findtext("part-abbreviation") for part in written.findall("part-list/score-part")[1:]] == ["Pno.", "B."]
    assert [note.findtext("pitch/step") for note in written.findall("part/measure/note")] == ["C", "E", "G"]
    assert writerfile.read(written, "round trip") == score


HIDDEN_WHEN_EMPTY = "<staff-details print-object='no'><staff-lines>5</staff-lines></staff-details>"
WHOLE_REST = "<note><rest measure='yes'/><duration>4</duration><voice>1</voice></note>"


def hidden_when_empty(notes: str) -> str:
    return measure(notes).replace("</attributes>", f"{HIDDEN_WHEN_EMPTY}</attributes>")


def test_a_part_of_rests_only_is_skipped() -> None:
    root = ET.fromstring(
        "<score-partwise>"
        f"<part id='P1'>{measure(WHOLE.format(step='C'))}</part>"
        f"<part id='P2'>{hidden_when_empty(WHOLE_REST)}</part>"
        f"<part id='P3'>{hidden_when_empty(WHOLE_REST)}</part>"
        "</score-partwise>",
    )
    score = writerfile.read(root, "fixture")
    assert score.others == []
    assert score.bars[0].others == []
    assert score.bars[0].voices[0][0].heads[0].step == "C"


def test_a_part_hidden_where_empty_with_a_note_is_kept() -> None:
    root = ET.fromstring(
        "<score-partwise>"
        f"<part id='P1'>{measure(WHOLE.format(step='C'))}</part>"
        f"<part id='P2'>{hidden_when_empty(WHOLE.format(step='E'))}</part>"
        "</score-partwise>",
    )
    score = writerfile.read(root, "fixture")
    assert score.others == [StaffName()]
    assert score.bars[0].others[0].voices[0][0].heads[0].step == "E"


def test_an_added_part_with_two_staves_is_refused_by_name() -> None:
    lower = measure(WHOLE.format(step="G")).replace("</attributes>", "<staves>2</staves></attributes>")
    root = ET.fromstring(
        "<score-partwise><part-list><score-part id='P2'><part-name>Grand piano</part-name>"
        "</score-part></part-list>"
        f"<part id='P1'>{measure(WHOLE.format(step='C'))}</part><part id='P2'>{lower}</part></score-partwise>",
    )
    with pytest.raises(writerfile.WriterFileError, match=r"Grand piano.*2 staves"):
        writerfile.read(root, "fixture")


def test_staves_declared_later_exist_in_every_bar() -> None:
    opening = measure(WHOLE.format(step="C"))
    notes = WHOLE.format(step="C") + "<backup><duration>4</duration></backup>"
    notes += WHOLE.format(step="E").replace("</note>", "<staff>2</staff></note>")
    notes += "<backup><duration>4</duration></backup>"
    notes += WHOLE.format(step="G").replace("</note>", "<staff>3</staff></note>")
    later = measure(notes).replace("number='1'", "number='2'")
    root = ET.fromstring(f"<score-partwise><part id='P1'>{opening}{later}</part></score-partwise>")
    score = writerfile.read(root, "fixture")
    assert score.others == [StaffName(), StaffName()]
    assert [len(bar.others) for bar in score.bars] == [2, 2]
    assert [staff.voices for staff in score.bars[0].others] == [[], []]
    assert [staff.voices[0][0].heads[0].step for staff in score.bars[1].others] == ["E", "G"]
    written = ET.fromstring(musicxml.write(score))
    assert [len(part.findall("measure")) for part in written.findall("part")] == [2, 2, 2]
    assert [part.get("print-object") for part in written.findall("part-list/score-part/part-name")] == [
        "no",
        "no",
        "no",
    ]


def test_corrections_move_a_mistyped_chord_and_add_an_unprinted_fine(tmp_path: pathlib.Path) -> None:
    source = tmp_path / "Song-Am.mscz"
    entries = [
        {"bar": 1, "kind": "chord-onset", "index": 1, "onset": "1", "evidence": "a missed Space"},
        {"bar": 1, "kind": "sign", "sign": "fine", "evidence": "the recording ends here"},
    ]
    (tmp_path / song.CORRECTIONS_FILE).write_text(json.dumps({"Song-Am": entries}), encoding="utf-8")
    chords = [TimedChord(0.0, "D", 1, "m", None, 0, Fraction(0)), TimedChord(0.0, "D", 1, "sus", None, 0, Fraction(0))]
    bar = Bar(1, 0, 0.0, 400.0, Fraction(4), chords=list(chords))
    song.apply_corrections(source, Score([bar], [], []))
    assert [chord.onset for chord in chords] == [Fraction(0), Fraction(1)]
    assert bar.fine
    assert bar.unprinted == {"fine"}


def test_a_bare_ampersand_is_escaped_and_every_entity_kept() -> None:
    text = 'font-family="UTM A&S Graceland" a &amp; b &#38; c &#x26; d &lt;'
    assert writerfile.escaped_ampersands(text) == 'font-family="UTM A&amp;S Graceland" a &amp; b &#38; c &#x26; d &lt;'


@pytest.mark.parametrize("repeats", ["", "<playRepeats>0</playRepeats>", "<playRepeats>1</playRepeats>"])
def test_decode_takes_routes_from_native_elements_instead_of_exported_words(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    repeats: str,
) -> None:
    path = tmp_path / "song.mscz"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "song.mscx",
            "<museScore><Score><Staff id='1'><Measure><Marker><text>Segno9</text><label>verse</label>"
            "</Marker></Measure><Measure><Jump><text>D.S.9 al Coda</text><jumpTo>verse</jumpTo>"
            f"<playUntil>fine</playUntil><continueAt/>{repeats}</Jump></Measure></Staff></Score></museScore>",
        )
    exported = ET.fromstring(
        "<score-partwise><part id='P1'>"
        + measure(WHOLE.format(step="C"))
        + measure(WHOLE.format(step="D"))
        + "</part></score-partwise>",
    )

    def export(_path: pathlib.Path, _folder: pathlib.Path) -> ET.Element:
        return exported

    monkeypatch.setattr(writerfile, "export", export)
    first, second = writerfile.decode(path).bars
    assert first.segno
    assert first.segno_label == "verse"
    assert second.dal_segno
    assert not second.da_capo
    assert (second.jump_to, second.jump_until, second.jump_continue) == ("verse", "fine", "")
    assert second.jump_play_repeats == ("1" in repeats)
