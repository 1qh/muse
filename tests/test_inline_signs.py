"""Inline cue symbols retain navigation labels only for matching targets."""

import xml.etree.ElementTree as ET

from muse import jumps


def test_inline_coda_cannot_reuse_a_to_coda_label() -> None:
    source = (
        "<Measure><Marker><text><sym>coda</sym></text><label>coda</label>"
        "<markerType>coda</markerType></Marker><voice><StaffText>"
        "<text><sym>coda</sym> reprise</text></StaffText></voice></Measure>"
    )
    result = ET.fromstring(jumps.inline_signs(source))
    assert [marker.findtext("label") for marker in result.findall("Marker")] == ["coda", "muse-cue-sign-1"]
    assert result.findtext("voice/StaffText/text") == " reprise"
