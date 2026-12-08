"""Every word a source prints must reach the decoded score: a check independent of the decoder's reading."""

from __future__ import annotations

import collections
import re
import unicodedata
from typing import TYPE_CHECKING

import pymupdf

from muse import audio, launch
from muse.model import all_voices
from muse.song import printed

if TYPE_CHECKING:
    import pathlib

    from muse.model import Score

TOKEN = re.compile(r"[^\W\d_]+")
MUSIC_FONTS = ("Anastasia", "Bravura", "Leland")
CHORD_PIECES = {"maj", "add", "m", "dim", "sus", "aug", "a", "b", "c", "d", "e", "f", "g"}
CREDIT_LABELS = {"sheet", "by", "copyright", "contact", "sáng", "tác", "trình", "bày", "singer", "lời", "việt"}
CHORD = re.compile(r"[a-g](m|maj|min|sus|dim|add|aug)*")
JUMP_WORDS = {"to", "coda", "fine"}
NOTE_GLYPH = {"q"}
PRIVATE_NAMES = "banned.txt"


def tokens(text: str) -> list[str]:
    return [str(token) for token in TOKEN.findall(unicodedata.normalize("NFC", text).lower())]


def source_words(path: pathlib.Path) -> collections.Counter[str]:
    words: collections.Counter[str] = collections.Counter()
    for page in pymupdf.open(printed(path)):
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    if not span["font"].startswith(MUSIC_FONTS):
                        words.update(tokens(span["text"]))
    return words


def decoded_words(score: Score) -> collections.Counter[str]:
    words: collections.Counter[str] = collections.Counter()
    for bar in score.bars:
        for text in [*bar.texts, *(text for staff in bar.others for text in staff.texts)]:
            words.update(tokens("".join(run[0] for run in text.runs)))
        for mark in bar.rehearsal:
            words.update(tokens(mark))
        if bar.tempo:
            words.update(tokens(bar.tempo[0]))
    return words


def lost_words(printed: collections.Counter[str], decoded: collections.Counter[str], excluded: set[str]) -> dict[str, int]:
    """Words printed more often than decoded; a joined word counts by its letters, so it is not lost.

    Returns:
        Each lost word and how many more times it was printed than decoded.

    """
    joined = "".join(decoded)
    return {
        word: count - decoded[word]
        for word, count in printed.items()
        if count > decoded[word] and word not in excluded and word not in joined and not CHORD.fullmatch(word)
    }


def problems(path: pathlib.Path, score: Score, title: str) -> list[str]:
    if path.suffix == ".audio":
        return _audio_problems(path, score)
    names = launch.require_private() / PRIVATE_NAMES
    private = {word for line in names.read_text(encoding="utf-8").splitlines() for word in tokens(line)}
    lost = lost_words(
        source_words(path),
        decoded_words(score),
        private | set(tokens(title)) | CHORD_PIECES | CREDIT_LABELS | JUMP_WORDS | NOTE_GLYPH,
    )
    return [f"words printed in the source and not decoded: {sorted(lost)}"] if lost else []


def _audio_problems(path: pathlib.Path, score: Score) -> list[str]:
    words = audio.read_words(path / "words.json")
    if (path / "fold.json").is_file():
        rows = audio.read_chords(path / "chords.lab")
        beats = audio.read_grid(path / "grid.txt", rows[-1][1])
        plan = audio.read_fold(path / "fold.json", beats)
        sources = audio.fold_sources(plan, beats, path / "fold.json")
        words = [word for word in words if any(beats[index][0] <= word["start"] < beats[index][-1] for index in sources)]
    expected = collections.Counter((word["lyric"], word.get("syllabic", "single")) for word in words)
    decoded = collections.Counter(
        (event.lyric.text, event.lyric.syllabic)
        for bar in score.bars
        for voice in all_voices(bar)
        for event in voice
        if event.lyric is not None
    )
    missing = expected - decoded
    extra = decoded - expected
    if missing or extra:
        return [f"lyrics differ from words.json: missing {dict(missing)}, extra {dict(extra)}"]
    return []
