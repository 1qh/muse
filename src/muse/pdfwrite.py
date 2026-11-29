"""Repair Unicode mappings in PDFs written by MuseScore."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pymupdf

if TYPE_CHECKING:
    import pathlib

MAPPINGS = re.compile(rb"\d+\s+beginbf(char|range)\b(.*?)endbf\1", re.DOTALL)
HEX = rb"<[0-9a-fA-F\s]+>"
CHAR = re.compile(rb"(" + HEX + rb")\s*(" + HEX + rb")")
RANGE = re.compile(rb"(" + HEX + rb")\s*(" + HEX + rb")\s*(" + HEX + rb"|\[[^\]]*\])")
DESTINATION = re.compile(rb"<\s*0\s*0\s*[dD]\s*0\s*>")
ETH = 0x00D0
UTF16_HEX_DIGITS = 4


def _range(match: re.Match[bytes]) -> tuple[bytes, int]:
    first, last, destination = match.groups()
    if not isinstance(first, bytes) or not isinstance(last, bytes) or not isinstance(destination, bytes):
        msg = "Range mappings must contain bytes"
        raise TypeError(msg)
    if destination.startswith(b"["):
        fixed, count = DESTINATION.subn(b"<0110>", destination)
        return first + b" " + last + b" " + fixed, count
    digits = re.sub(rb"\s", b"", destination[1:-1])
    if len(digits) != UTF16_HEX_DIGITS:
        return match[0], 0
    start = int(re.sub(rb"\s", b"", first[1:-1]), 16)
    end = int(re.sub(rb"\s", b"", last[1:-1]), 16)
    base = int(digits, 16)
    offset = ETH - base
    if not 0 <= offset <= end - start:
        return match[0], 0
    width = len(re.sub(rb"\s", b"", first[1:-1]))

    def entry(low: int, high: int, value: int) -> bytes:
        return f"<{low:0{width}X}> <{high:0{width}X}> <{value:04X}>".encode("ascii")

    code = start + offset
    entries = []
    if code > start:
        entries.append(entry(start, code - 1, base))
    entries.append(entry(code, code, 0x0110))
    if code < end:
        entries.append(entry(code + 1, end, ETH + 1))
    return b"\n".join(entries), 1


def _cmap(stream: bytes) -> tuple[bytes, int]:
    changed = 0

    def block(match: re.Match[bytes]) -> bytes:
        nonlocal changed
        kind, body = match.groups()
        if not isinstance(kind, bytes) or not isinstance(body, bytes):
            msg = "Mapping blocks must contain bytes"
            raise TypeError(msg)

        def mapping(entry: re.Match[bytes]) -> bytes:
            nonlocal changed
            if kind == b"range":
                fixed, count = _range(entry)
            else:
                source, destination = entry.groups()
                if not isinstance(source, bytes) or not isinstance(destination, bytes):
                    msg = "Character mappings must contain bytes"
                    raise TypeError(msg)
                fixed_destination, count = DESTINATION.subn(b"<0110>", destination)
                fixed = source + b" " + fixed_destination
            changed += count
            return fixed if count else entry[0]

        pattern = RANGE if kind == b"range" else CHAR
        fixed = pattern.sub(mapping, body)
        count = len(pattern.findall(fixed))
        return str(count).encode("ascii") + b" beginbf" + kind + fixed + b"endbf" + kind

    fixed = MAPPINGS.sub(block, stream)
    return fixed, changed


def repair_unicode(path: pathlib.Path) -> int:
    """Save every U+00D0 ToUnicode destination as U+0110.

    Returns:
        The number of repaired mappings.

    Raises:
        TypeError: a ToUnicode stream PyMuPDF returns is not bytes.

    """
    changed = 0
    rewritten: bytes | None = None
    with pymupdf.open(path) as document:
        streams = set()
        for xref in range(1, document.xref_length()):
            if document.xref_get_key(xref, "Type") != ("name", "/Font"):
                continue
            kind, value = document.xref_get_key(xref, "ToUnicode")
            if kind == "xref":
                streams.add(int(value.split()[0]))
        for xref in sorted(streams):
            fixed, count = _cmap(document.xref_stream(xref))
            if count:
                document.update_stream(xref, fixed)
                changed += count
        if changed:
            if document.can_save_incrementally():
                document.saveIncr()
            else:
                serialized = document.tobytes()
                if not isinstance(serialized, bytes):
                    msg = "Serialized PDF must contain bytes"
                    raise TypeError(msg)
                rewritten = serialized
    if rewritten is not None:
        path.write_bytes(rewritten)
    return changed
