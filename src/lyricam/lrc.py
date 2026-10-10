"""LRC (synced lyrics) parsing."""

from __future__ import annotations

import re

_LEADING_STAMPS = re.compile(r"^((?:\s*\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\])+)(.*)$")
_STAMP = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_WORD_STAMP = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
_OFFSET = re.compile(r"^\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE | re.MULTILINE)


def parse_lrc(text: str) -> list[tuple[float, str]]:
    """Return [(seconds, line)] sorted by time. Handles multi-stamp lines and [offset:]."""
    offset = 0.0
    m = _OFFSET.search(text)
    if m:
        offset = int(m.group(1)) / 1000.0

    lines: list[tuple[float, str]] = []
    for raw in text.splitlines():
        m = _LEADING_STAMPS.match(raw)
        if not m:
            continue
        body = _WORD_STAMP.sub("", m.group(2)).strip()
        for mm, ss, frac in _STAMP.findall(m.group(1)):
            t = int(mm) * 60 + int(ss) + (int(frac) / 10 ** len(frac) if frac else 0.0)
            lines.append((t - offset, body))
    lines.sort(key=lambda item: item[0])
    return lines

