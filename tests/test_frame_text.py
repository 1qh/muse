"""Measure text alignment on pages rendered by MuseScore."""

import pathlib
import xml.etree.ElementTree as ET
from decimal import Decimal

import pymupdf
import pytest

from muse import jumps, port
from muse.render import BATCHER

pytestmark = [pytest.mark.musescore]
POINTS_PER_INCH = 72
MM_PER_INCH = 25.4
MPOS_PER_POINT = 200
FRAME_SPACES = 40
SPATIUM = 1.6
ALIGNMENT_STYLE = {"left": "lyricist", "center": "title", "right": "composer"}


def frame_score(folder: pathlib.Path, kind: str, alignment: str) -> pathlib.Path:
    """Write a frame whose text style supplies its intended alignment.

    Returns:
        The native score path.

    """
    root = ET.Element("museScore", version="4.70")
    score = ET.SubElement(root, "Score")
    style = port.styled(folder, "frame.mss", "", port.Sizing(SPATIUM, port.BASE_DISTANCE))
    settings = ET.parse(style).getroot().find("Style")
    assert settings is not None
    score.append(settings)
    part = ET.SubElement(score, "Part")
    ET.SubElement(ET.SubElement(part, "Staff", id="1"), "StaffType", group="pitched")
    staff = ET.SubElement(score, "Staff", id="1")
    frame = ET.SubElement(staff, kind)
    ET.SubElement(frame, "width" if kind == "HBox" else "height").text = str(FRAME_SPACES)
    text = ET.SubElement(frame, "Text")
    ET.SubElement(text, "style").text = ALIGNMENT_STYLE[alignment]
    ET.SubElement(text, "text").text = "Alignment"
    measure = ET.SubElement(staff, "Measure")
    voice = ET.SubElement(measure, "voice")
    signature = ET.SubElement(voice, "TimeSig")
    ET.SubElement(signature, "sigN").text = "4"
    ET.SubElement(signature, "sigD").text = "4"
    rest = ET.SubElement(voice, "Rest")
    ET.SubElement(rest, "durationType").text = "measure"
    ET.SubElement(rest, "duration").text = "4/4"
    path = folder / "frame.mscx"
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def alignment_error(path: pathlib.Path, kind: str, alignment: str) -> float:
    """Compare rendered text with its frame's left, centre and right.

    Returns:
        The intended anchor's error in points.

    """
    pdf, positions = path.with_suffix(".pdf"), path.with_suffix(".mpos")
    BATCHER.render(path, [pdf, positions])
    style = ET.parse(path).getroot().find("Score/Style")
    assert style is not None
    margin, width = style.findtext("pageOddLeftMargin"), style.findtext("pagePrintableWidth")
    assert margin is not None
    assert width is not None
    left = float(margin) * POINTS_PER_INCH
    right = left + float(width) * POINTS_PER_INCH
    if kind == "HBox":
        measure = ET.parse(positions).getroot().find("elements/element")
        assert measure is not None
        right = float(measure.attrib["x"]) / MPOS_PER_POINT
        left = right - FRAME_SPACES * SPATIUM * POINTS_PER_INCH / MM_PER_INCH
    with pymupdf.open(pdf) as doc:
        boxes = doc[0].search_for("Alignment")
    assert len(boxes) == 1
    box = boxes[0]
    errors = {
        "left": float(box.x0) - left,
        "center": (float(box.x0) + float(box.x1) - left - right) / 2,
        "right": float(box.x1) - right,
    }
    return errors[alignment]


def system_text_position(path: pathlib.Path, label: str) -> tuple[float, float]:
    """Measure text relative to its rendered measure.

    Returns:
        The text's left and top coordinates in points.

    """
    pdf, positions = path.with_suffix(".pdf"), path.with_suffix(".mpos")
    BATCHER.render(path, [pdf, positions])
    measure = ET.parse(positions).getroot().find("elements/element")
    assert measure is not None
    with pymupdf.open(pdf) as doc:
        boxes = doc[0].search_for(label)
    assert len(boxes) == 1
    return (
        float(boxes[0].x0) - float(measure.attrib["x"]) / MPOS_PER_POINT,
        float(boxes[0].y0) - float(measure.attrib["y"]) / MPOS_PER_POINT,
    )


@pytest.mark.parametrize("kind", ["VBox", "HBox", "TBox"])
@pytest.mark.parametrize("alignment", ["left", "center", "right"])
def test_frame_text_reaches_its_style_alignment(tmp_path: pathlib.Path, kind: str, alignment: str) -> None:
    path = frame_score(tmp_path, kind, alignment)
    assert abs(alignment_error(path, kind, alignment)) < 1.0


@pytest.mark.parametrize("kind", ["VBox", "HBox", "TBox"])
def test_per_text_alignment_cannot_replace_a_frame_text_style(tmp_path: pathlib.Path, kind: str) -> None:
    path = frame_score(tmp_path, kind, "right")
    saved = path.read_bytes()
    root = ET.parse(path)
    text = root.getroot().find(f"Score/Staff/{kind}/Text")
    assert text is not None
    style = text.find("style")
    assert style is not None
    style.text = "lyricist"
    ET.SubElement(text, "align").text = "right,bottom"
    root.write(path, encoding="utf-8", xml_declaration=True)
    assert abs(alignment_error(path, kind, "right")) > 20.0
    path.write_bytes(saved)
    assert abs(alignment_error(path, kind, "right")) < 1.0


def offset_text(kind: str) -> ET.Element:
    """Build the native element whose offset reaches the page.

    Returns:
        The element with its source offset intact.

    """
    if kind == "Target":
        return ET.fromstring(port.boxed_sign(jumps.sign_marker("segno")))
    if kind == "PairedJump":
        paired = port.beside_each_other(f"<Measure>{jumps.WORDS['D.S. al Coda']}{jumps.WORDS['To Coda']}</Measure>")
        jump = ET.fromstring(paired).find("Jump")
        assert jump is not None
        return jump
    if kind == "Clearance":
        source = (
            "<Measure><voice><StaffText><text><sym>segno</sym></text></StaffText>"
            "<Harmony><harmonyInfo><root>14</root></harmonyInfo></Harmony></voice></Measure>"
        )
        rewritten = jumps.rewrite(source, jumps.WORDS, jumps.sign_marker, port.SIGN_CLEARANCE)
        harmony = ET.fromstring(rewritten).find("voice/Harmony")
        assert harmony is not None
        return harmony
    if kind == "Marker":
        return ET.fromstring(jumps.sign_marker("segno"))
    if kind == "Jump":
        return ET.fromstring(jumps.WORDS["D.S. al Coda"])
    text = ET.Element(kind)
    if kind == "Harmony":
        ET.SubElement(ET.SubElement(text, "harmonyInfo"), "root").text = "14"
    else:
        ET.SubElement(text, "text").text = "Alignment"
    return text


@pytest.mark.parametrize(
    ("kind", "dx", "dy"),
    [
        ("StaffText", 2.0, 2.5),
        ("Harmony", 2.0, 2.5),
        ("Marker", 2.0, 2.5),
        ("Jump", 2.0, 2.5),
        ("Target", 1.0, -3.0),
        ("PairedJump", -6.0, -2.5),
        ("Clearance", port.SIGN_CLEARANCE, 0.0),
    ],
)
def test_system_text_offsets_reach_the_page(tmp_path: pathlib.Path, kind: str, dx: float, dy: float) -> None:
    path = frame_score(tmp_path, "VBox", "right")
    tree = ET.parse(path)
    staff = tree.getroot().find("Score/Staff")
    assert staff is not None
    frame, measure = staff.find("VBox"), staff.find("Measure")
    assert frame is not None
    assert measure is not None
    staff.remove(frame)
    voice = measure.find("voice")
    assert voice is not None
    text = offset_text(kind)
    if text.find("autoplace") is None:
        ET.SubElement(text, "autoplace").text = "0"
    offset = text.find("offset")
    if offset is None:
        offset = ET.SubElement(text, "offset", x=str(dx), y=str(dy))
    assert Decimal(offset.attrib["x"]) == Decimal(str(dx))
    assert Decimal(offset.attrib["y"]) == Decimal(str(dy))
    saved_offset = dict(offset.attrib)
    offset.set("x", "0")
    offset.set("y", "0")
    if text.tag in {"Marker", "Jump"}:
        measure.insert(0, text)
    else:
        voice.insert(1, text)
    tree.write(path, encoding="utf-8", xml_declaration=True)
    label = "\ue047" if text.tag in {"Marker", "Jump"} else "C" if text.tag == "Harmony" else "Alignment"
    before = system_text_position(path, label)
    offset.attrib.update(saved_offset)
    tree.write(path, encoding="utf-8", xml_declaration=True)
    after = system_text_position(path, label)
    points = SPATIUM * POINTS_PER_INCH / MM_PER_INCH
    assert after[0] - before[0] == pytest.approx(dx * points, abs=0.1)
    assert after[1] - before[1] == pytest.approx(dy * points, abs=0.1)


def test_page_header_reaches_the_right_margin(tmp_path: pathlib.Path) -> None:
    path = frame_score(tmp_path, "VBox", "right")
    tree = ET.parse(path)
    score, staff = tree.getroot().find("Score"), tree.getroot().find("Score/Staff")
    assert score is not None
    assert staff is not None
    frame, style = staff.find("VBox"), score.find("Style")
    assert frame is not None
    assert style is not None
    staff.remove(frame)
    score.remove(style)
    style_path = port.styled(tmp_path, "header.mss", "Alignment", port.Sizing(SPATIUM, port.BASE_DISTANCE))
    settings = ET.parse(style_path).getroot().find("Style")
    assert settings is not None
    score.insert(0, settings)
    measure = staff.find("Measure")
    assert measure is not None
    staff.append(ET.fromstring(ET.tostring(measure)))
    ET.SubElement(ET.SubElement(measure, "LayoutBreak"), "subtype").text = "page"
    tree.write(path, encoding="utf-8", xml_declaration=True)
    pdf = path.with_suffix(".pdf")
    BATCHER.render(path, [pdf])
    with pymupdf.open(pdf) as doc:
        assert len(doc) == 2
        boxes = [page.search_for("Alignment") for page in doc]
    assert all(len(page) == 1 for page in boxes)
    margin, width = settings.findtext("pageOddLeftMargin"), settings.findtext("pagePrintableWidth")
    assert margin is not None
    assert width is not None
    right = (float(margin) + float(width)) * POINTS_PER_INCH
    assert all(page[0].x1 == pytest.approx(right, abs=1.0) for page in boxes)
