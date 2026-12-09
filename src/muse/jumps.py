"""Jump signs and words that a MusicXML import leaves as staff text.

They are rewritten as MuseScore's own playable marker and jump elements.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

if TYPE_CHECKING:
    from collections.abc import Callable

    from muse.model import Bar

SIGN_SIZE = 25
LABELS = {"segno": "segno", "coda": "codab"}
WORD_SIGNS = (("label", "fine"), ("jumpTo", "start"))

WORDS = {
    "To Coda": (
        "<Marker><style>repeat_right</style><text><sym>coda</sym></text><label>coda</label>"
        "<markerType>coda</markerType><markerCenterOnSymbol>0</markerCenterOnSymbol>"
        f"<musicSymbolSize>{SIGN_SIZE}</musicSymbolSize></Marker>"
    ),
    "D.S. al Coda": (
        f"<Jump><musicSymbolSize>{SIGN_SIZE}</musicSymbolSize><text><sym>segno</sym></text>"
        "<jumpTo>segno</jumpTo><playUntil>coda</playUntil><continueAt>codab</continueAt></Jump>"
    ),
}


def sign_marker(sym: str, label: str | None = None) -> str:
    """Build a visible marker: both the printed sign and the jump target; the style sizes it.

    A numbered segno keeps the segno's look under its own label, so each jump names the 1 it returns to.

    Returns:
        The marker element.

    """
    return (
        f"<Marker><style>repeat_left</style><text><sym>{sym}</sym></text><label>{label or LABELS[sym]}</label>"
        f"<markerType>{LABELS[sym]}</markerType><markerCenterOnSymbol>0</markerCenterOnSymbol>"
        f"<musicSymbolSize>{SIGN_SIZE}</musicSymbolSize></Marker>"
    )


JUMP_WORD = re.compile(r"(D\.S\.|D\.C\.)(\d?)(?: al (Coda|Fine))?")
NUMBERED_SEGNO_WORD = re.compile(r"Segno(\d)")
FINE = "<Marker><style>repeat_right</style><text>Fine</text><label>fine</label><markerType>fine</markerType></Marker>"


def jump_word(word: str) -> str | None:
    """Spell 1 jump word the writer emits as MuseScore's own playable element, or none for any other word.

    D.S. and D.C. jump to a segno by its number or to the start, and play until the coda or Fine, else to the end;
    a numbered segno is a marker under its own label; Fine is the fine marker. MuseScore plays each by these labels.

    Returns:
        The element, or none when the word is no jump.

    """
    if word == "Fine":
        return FINE
    if numbered := NUMBERED_SEGNO_WORD.fullmatch(word):
        return sign_marker("segno", f"segno{numbered[1]}")
    found = JUMP_WORD.fullmatch(word)
    if found is None:
        return None
    kind, number, end = found.groups()
    target = "start" if kind == "D.C." else f"segno{number}"
    until = {"Coda": "coda", "Fine": "fine", None: ""}[end]
    shown = "<sym>segno</sym>" if kind == "D.S." else "D.C."
    return (
        f"<Jump><musicSymbolSize>{SIGN_SIZE}</musicSymbolSize><text>{shown}</text><jumpTo>{target}</jumpTo>"
        f"<playUntil>{until}</playUntil><continueAt>{'codab' if until == 'coda' else ''}</continueAt></Jump>"
    )


def staff_text(inner: str) -> re.Pattern[str]:
    """Match a staff text whose whole text is exactly this.

    Returns:
        The compiled pattern.

    """
    return re.compile(r"\s*<StaffText>(?:(?!</StaffText>).)*?<text>" + inner + r"</text>\s*</StaffText>", re.DOTALL)


HIDDEN = "<visible>0</visible>"

INLINE_SIGNS = {"\ue047": "segno", "𝄋": "segno", "\ue048": "coda", "𝄌": "coda"}


def inline_signs(text: str) -> str:
    """Separate cue symbols from words so signs receive native size and placement.

    Returns:
        Score text with each inline sign carried by its own marker.

    """
    count = 0

    def cue(found: re.Match[str]) -> tuple[str, str]:
        nonlocal count
        symbols: list[str] = []

        def symbol(glyph: re.Match[str]) -> str:
            symbols.append(glyph[1] or INLINE_SIGNS[glyph[0]])
            return ""

        body = re.sub(r"<sym>(segno|coda)</sym>|[" + "".join(INLINE_SIGNS) + "]", symbol, found[0])
        if not symbols:
            return "", body
        markers = []
        for name in symbols:
            count += 1
            measure = text[text.rfind("<Measure", 0, found.start()) : text.find("</Measure>", found.end())]
            existing = [
                marker
                for marker in re.findall(r"<Marker>.*?</Marker>", measure, flags=re.DOTALL)
                if f"<sym>{name}</sym>" in marker and f"<markerType>{LABELS[name]}</markerType>" in marker
            ]
            label = re.search(r"<label>(.*?)</label>", existing[0]) if existing else None
            markers.append(sign_marker(name, label[1] if label is not None else f"muse-cue-sign-{count}"))
        if not re.sub(r"<[^>]+>", "", body).strip():
            body = ""
        return "".join(markers), body

    for found in reversed(list(re.finditer(r"<StaffText>.*?</StaffText>", text, flags=re.DOTALL))):
        markers, body = cue(found)
        if markers:
            start = text.rfind("<voice>", 0, found.start())
            if start < 0 or start < text.rfind("</voice>", 0, found.start()):
                start = found.start()
            text = text[:start] + markers + text[start : found.start()] + body + text[found.end() :]
    return text


def kept_hidden(element: str, replaced: str) -> str:
    """Carry an invisible staff text's visibility onto the element that replaces it: a sign added unprinted plays unseen.

    Returns:
        The element, hidden when the text it replaces was.

    """
    if HIDDEN not in replaced:
        return element
    opening = element.index(">") + 1
    return element[:opening] + HIDDEN + element[opening:]


def rewrite(text: str, words: dict[str, str], sign: Callable[[str], str], clearance: float | None = None) -> str:
    """Every jump word and sign as a playable element at the start of its measure.

    With a clearance, a chord beside a sign moves right off it.

    Returns:
        The rewritten text.

    """
    for word, element in words.items():
        pattern = staff_text(re.escape(word))
        while found := pattern.search(text):
            start = text.rfind("<voice>", 0, found.start())
            placed = kept_hidden(element, found[0])
            text = text[:start] + placed + text[start : found.start()] + text[found.end() :]
    spelled = staff_text(r"([^<]*)")
    for found in reversed(list(spelled.finditer(text))):
        element = jump_word(found[1])
        if element is not None:
            start = text.rfind("<voice>", 0, found.start())
            placed = kept_hidden(element, found[0])
            text = text[:start] + placed + text[start : found.start()] + text[found.end() :]
    for sym in LABELS:
        pattern = staff_text(f"<sym>{sym}</sym>")
        for found in reversed(list(pattern.finditer(text))):
            start = text.rfind("<voice>", 0, found.start())
            placed = kept_hidden(sign(sym), found[0])
            text = text[:start] + placed + text[start : found.start()] + text[found.end() :]
            chord = text.find("<Harmony>", start)
            if clearance is not None and chord != -1 and chord < text.find("</Measure>", start):
                at = chord + len("<Harmony>")
                text = text[:at] + f'<offset x="{clearance}" y="0"/>' + text[at:]
    return text


def routes(text: str, bars: list[Bar], implied: str | None) -> str:
    """Carry model labels and playback settings onto the imported lead staff's playable elements.

    Returns:
        The native score text with exact route properties.

    """
    remaining = iter(bars)

    def measure(found: re.Match[str]) -> str:
        bar = next(remaining)
        body = found[0]
        until = bar.jump_until or implied or ""
        continuation = bar.jump_continue
        if continuation is None:
            continuation = "codab" if until == "coda" else ""
        properties = {
            "jumpTo": "start" if bar.da_capo else bar.jump_to,
            "playUntil": until,
            "continueAt": continuation,
            "playRepeats": str(int(bar.jump_play_repeats)),
        }

        def jump(match: re.Match[str]) -> str:
            element = match[0]
            for tag, value in properties.items():
                element = re.sub(rf"<{tag}(?:>.*?</{tag}>|\s*/>)", "", element, flags=re.DOTALL)
                element = element.replace("</Jump>", f"<{tag}>{escape(value)}</{tag}></Jump>")
            return element

        def marker(match: re.Match[str]) -> str:
            element = match[0]
            kind = re.search(r"<markerType>(.*?)</markerType>", element)
            labels = {"segno": bar.segno_label, "codab": bar.coda_label, "coda": bar.to_coda_label, "fine": bar.fine_label}
            if kind is not None and kind[1] in labels:
                element = re.sub(r"<label>.*?</label>", f"<label>{escape(labels[kind[1]])}</label>", element)
            return element

        body = re.sub(r"<Jump>.*?</Jump>", jump, body, flags=re.DOTALL)
        return re.sub(r"<Marker>.*?</Marker>", marker, body, flags=re.DOTALL)

    return re.sub(r"<Measure\b[^>]*>.*?</Measure>", measure, text, count=len(bars), flags=re.DOTALL)
