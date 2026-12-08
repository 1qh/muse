"""A writer's instrument change becomes MuseScore's own, in place, with its program."""

from fractions import Fraction

import pytest

from muse import port
from muse.model import InstrumentChange

VIOLIN = InstrumentChange(Fraction(5, 2), "To Violin", "Violin", "Violin", "strings.violin", 40)
PIANO = InstrumentChange(Fraction(0), "To Piano", "Piano", "Piano", "keyboard.piano", 0)


def staff_text(inner: str) -> str:
    return f"<StaffText>\n<eid>x</eid>\n<text>{inner}</text>\n</StaffText>"


def test_each_change_replaces_its_staff_text_in_order_keeping_its_markup() -> None:
    text = (
        "<Measure><voice>" + staff_text("only piano") + staff_text("To Violin") + "<Chord/></voice></Measure>"
        "<Measure><voice>" + staff_text('<font size="1"/>To Piano') + "</voice></Measure>"
    )
    written = port.instrument_changes(text, [VIOLIN, PIANO])
    assert written.count("<InstrumentChange>") == 2
    assert staff_text("only piano") in written
    assert '<Instrument id="violin">' in written
    assert '<Channel><program value="40"/></Channel>' in written
    assert '<text><font size="1"/>To Piano</text></InstrumentChange>' in written
    assert written.index('id="violin"') < written.index('id="piano"')


def test_a_change_takes_the_first_matching_text_after_the_previous_change() -> None:
    text = (
        "<Measure>" + staff_text("To Piano") + "</Measure>"
        "<Measure>" + staff_text("To Violin") + "</Measure>"
        "<Measure>" + staff_text("To Piano") + "</Measure>"
    )
    written = port.instrument_changes(text, [VIOLIN, PIANO])
    assert written.startswith("<Measure>" + staff_text("To Piano") + "</Measure>")
    assert written.index('id="violin"') < written.index('id="piano"')


def test_a_change_with_no_staff_text_is_refused() -> None:
    with pytest.raises(ValueError, match="To Violin"):
        port.instrument_changes("<Measure>" + staff_text("To Viola") + "</Measure>", [VIOLIN])
