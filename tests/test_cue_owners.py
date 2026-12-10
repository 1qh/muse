"""Repeated facing cues retain their own lines and genuine collisions remain visible."""

import pathlib
import shutil

import pymupdf
import pytest
from test_extension import chord, imported, resting

from muse import chordseat, layout
from muse.model import Text
from muse.render import BATCHER


@pytest.mark.parametrize("top", [148.0, 80.0])
def test_repeated_stop_spans_follow_their_written_counts(top: float) -> None:
    upper = pymupdf.Rect(550.0, 79.5, 564.5, 85.5)
    lower = pymupdf.Rect(550.0, top, 564.5, top + 6.0)
    drum = pymupdf.Rect(523.5, 67.6, 559.8, 74.2)
    spans = [("stop", lower), ("stop", upper), ("drum filling", drum)]
    below, above = chordseat.cue_spans(spans, ["drum filling", "stop"], ["stop"])
    assert below == [upper, drum]
    assert above == [("stop", lower)]


@pytest.mark.musescore
def test_native_facing_stop_cues_do_not_compare_two_cues_from_one_line(tmp_path: pathlib.Path) -> None:
    bars = [resting(number, [chord("C")]) for number in range(1, 9)]
    bars[3].texts = [Text(10.0, 60.0, [(words, True, False)], above=False) for words in ("drum filling", "stop")]
    bars[4].texts = [Text(10.0, -20.0, [("stop", True, False)], above=True)]
    score = imported(tmp_path, bars, {1, 5})
    pdf = score.with_suffix(".pdf")

    def rendered() -> pathlib.Path:
        BATCHER.render(score, [pdf, pdf.with_suffix(".mpos")])
        return pdf

    layout.seat_inked(score, rendered, lambda _probe: True)
    owners = chordseat.line_texts(chordseat.score_text(score)[1])
    assert owners == [([], ["drum filling", "stop"]), (["stop"], [])]
    assert chordseat.crowded_line_texts(score, pdf) == []
    with pymupdf.open(pdf) as document:
        page = document[0]
        stops = sorted(
            (
                pymupdf.Rect(span["bbox"])
                for block in page.get_text("dict", flags=pymupdf.TEXT_ACCURATE_BBOXES)["blocks"]
                for line in block.get("lines", [])
                for span in line["spans"]
                if span["text"].strip() == "stop"
            ),
            key=lambda box: box.y0,
        )
        assert len(stops) == 2
        page.add_redact_annot(stops[1])
        page.apply_redactions()
        page.insert_text((stops[0].x0, stops[0].y1 + 2.0), "stop", fontsize=10)
        broken = tmp_path / "colliding.pdf"
        document.save(broken)
    shutil.copyfile(pdf.with_suffix(".mpos"), broken.with_suffix(".mpos"))
    assert chordseat.crowded_line_texts(score, broken)
