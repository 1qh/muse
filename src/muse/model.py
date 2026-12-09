"""Score model shared by every source decoder and the MusicXML writer."""

from __future__ import annotations

import dataclasses
from fractions import Fraction

LETTERS = "CDEFGAB"


class UnknownEncodingError(ValueError):
    """A PDF no decoder can read."""


class UnknownGlyphError(ValueError):
    """A music symbol nobody has decoded; reading past it would silently lose music."""


@dataclasses.dataclass
class Head:
    x: float
    y: float
    step: str
    octave: int
    accidental: str | None = None
    shape: str = "normal"
    tie_start: bool = False
    tie_stop: bool = False
    slur_start: bool = False
    slur_stop: bool = False
    alter: int = 0
    parentheses: bool = False


@dataclasses.dataclass(frozen=True)
class Lyric:
    text: str
    syllabic: str = "single"

    def __post_init__(self) -> None:
        if self.syllabic not in {"single", "begin", "middle", "end"}:
            msg = f"unknown syllabic role: {self.syllabic!r}"
            raise ValueError(msg)


@dataclasses.dataclass
class Event:
    x: float
    heads: list[Head]
    nominal: Fraction
    dots: int = 0
    stem: str | None = None
    tuplet: bool = False
    beam: int | None = None
    hidden: bool = False
    bar_rest: bool = False
    trill: bool = False
    accent: bool = False
    fermata: bool = False
    marks: list[str] = dataclasses.field(default_factory=list)
    grace: bool = False
    beam_state: str | None = None
    tuplet_state: str | None = None
    onset: Fraction = Fraction(0)
    ratio: Fraction = Fraction(2, 3)
    staff: int | None = None
    lyric: Lyric | None = None

    @property
    def length(self) -> Fraction:
        if self.grace:
            return Fraction(0)
        return self.nominal * self.ratio if self.tuplet else self.nominal


@dataclasses.dataclass
class Chord:
    x: float
    root: str
    root_alter: int
    kind: str
    bass: str | None = None
    bass_alter: int = 0


@dataclasses.dataclass
class Text:
    x: float
    y: float
    runs: list[tuple[str, bool, bool]]
    above: bool
    kind: str = "cue"
    size: float = 10.0


Clef = tuple[str, int, int]


@dataclasses.dataclass
class Staff:
    """1 staff below the lead staff in 1 bar: its voices and the texts printed with it."""

    voices: list[list[Event]] = dataclasses.field(default_factory=list)
    texts: list[Text] = dataclasses.field(default_factory=list)


@dataclasses.dataclass(frozen=True)
class InstrumentChange:
    """A switch of the lead staff's instrument at an onset, with the words printed there and the MIDI program it plays."""

    onset: Fraction
    words: str
    name: str
    short: str
    musicxml_id: str
    program: int


@dataclasses.dataclass(frozen=True)
class StaffName:
    """A staff's printed name on the first line and its short name on every later line; empty when it prints none."""

    name: str = ""
    short: str = ""


@dataclasses.dataclass
class Bar:
    number: int
    page: int
    left: float
    right: float
    length: Fraction
    time: tuple[int, int] | None = None
    time_symbol: str | None = None
    key: int | None = None
    new_system: bool = False
    source_line: bool = False
    new_page: bool = False
    voices: list[list[Event]] = dataclasses.field(default_factory=list)
    others: list[Staff] = dataclasses.field(default_factory=list)
    instrument_changes: list[InstrumentChange] = dataclasses.field(default_factory=list)
    chords: list[Chord] = dataclasses.field(default_factory=list)
    texts: list[Text] = dataclasses.field(default_factory=list)
    repeat_start: bool = False
    repeat_end: bool = False
    final: bool = False
    double: bool = False
    volta: str | None = None
    volta_stop: str | bool = False
    segno: bool = False
    segno_label: str = "segno"
    coda: bool = False
    coda_label: str = "codab"
    to_coda: bool = False
    to_coda_label: str = "coda"
    dal_segno: bool = False
    da_capo: bool = False
    jump_to: str = "segno"
    jump_until: str | None = None
    jump_continue: str | None = None
    jump_play_repeats: bool = False
    fine: bool = False
    fine_label: str = "fine"
    unprinted: set[str] = dataclasses.field(default_factory=set)
    rehearsal: list[str] = dataclasses.field(default_factory=list)
    tempo: tuple[str, float] | None = None
    wedges: list[tuple[float, float, str]] = dataclasses.field(default_factory=list)
    clef_octave: int = 0
    base: float = 0.0
    clefs: list[tuple[int, Fraction, Clef]] = dataclasses.field(default_factory=list)


def all_voices(bar: Bar) -> list[list[Event]]:
    """Give every voice of a bar, the lead staff's first, then each other staff's in staff order.

    Returns:
        Every voice of the bar.

    """
    return [*bar.voices, *(voice for staff in bar.others for voice in staff.voices)]


def is_jump(bar: Bar) -> bool:
    """Tell a bar ending in a jump back: D.S. to a segno by its label, or D.C. to the start.

    Returns:
        Whether the bar jumps back.

    """
    return bar.dal_segno or bar.da_capo


@dataclasses.dataclass
class Issue:
    bar: int
    message: str


def bar_at(bars: list[Bar], x: float, lead: float) -> Bar:
    """Find the bar a mark printed at x belongs to: the last bar whose lead-in has begun.

    A mark starting just before a barline goes to the bar it runs into; the first bar for a mark left of every lead-in.

    Returns:
        The bar the mark belongs to.

    """
    begun = [bar for bar in bars if bar.left - lead <= x]
    return begun[-1] if begun else bars[0]


MARK_REACH = 6.0


def mark_bar(bars: list[Bar], left: float, right: float) -> Bar:
    """Find the bar a section label marks.

    Of the barlines under the label or within a few points of it, the one nearest its middle,
    since an engraver sets a section box on, just before or just after the barline it opens; else the bar it sits in.

    Returns:
        The bar the label marks.

    """
    middle = (left + right) / 2
    near = [bar for bar in bars[1:] if left - MARK_REACH <= bar.left <= right + MARK_REACH]
    if near:
        return min(near, key=lambda bar: abs(bar.left - middle))
    return bar_at(bars, middle, 0.0)


@dataclasses.dataclass
class Score:
    bars: list[Bar]
    corrections: list[Issue]
    flags: list[Issue]
    others: list[StaffName] = dataclasses.field(default_factory=list)
    clef_octave: int = 0
    minor: bool | None = None
    wide_bars: set[int] = dataclasses.field(default_factory=set)


def settle_staves(score: Score) -> None:
    """Give the score a name for every other staff any bar holds, and every bar as many other staves as it names."""
    count = max([len(score.others), *(len(bar.others) for bar in score.bars)])
    score.others.extend(StaffName() for _ in range(count - len(score.others)))
    for bar in score.bars:
        bar.others.extend(Staff() for _ in range(count - len(bar.others)))


@dataclasses.dataclass(frozen=True)
class Transposition:
    """How a part's written pitch moves to sound: MusicXML's diatonic steps, chromatic semitones and octaves."""

    diatonic: int
    chromatic: int
    octave: int = 0


@dataclasses.dataclass
class Part:
    """1 instrument of a full score across every bar, printed on 1 staff or 2."""

    name: str
    abbreviation: str
    staves: int
    transposition: Transposition | None
    key: int
    bars: list[Bar]


@dataclasses.dataclass
class Orchestra:
    """A full score: every part in the source's staff order, all holding every bar."""

    parts: list[Part]
    minor: bool | None = None
