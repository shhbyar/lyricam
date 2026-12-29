"""Bundled fonts and per-script font selection.

Persian/Arabic-script text and Latin text are drawn with different fonts. Qt can't pick a
font per script by itself (a font that happens to contain both scripts wins everywhere), so
the overlay splits each line into runs with script_runs() and gives each run its own list.
"""

from __future__ import annotations

from pathlib import Path

from .util import config_dir, log


def assets_dir() -> Path:
    return Path(__file__).resolve().parent / "assets"


def user_fonts_dir() -> Path:
    return config_dir() / "fonts"


def load_fonts() -> list[str]:
    """Register the bundled fonts and any .ttf/.otf the user drops into the config folder."""
    from PySide6.QtGui import QFontDatabase

    families: list[str] = []
    for folder in (assets_dir() / "fonts", user_fonts_dir()):
        if not folder.is_dir():
            continue
        for path in sorted(folder.iterdir()):
            if path.suffix.lower() not in (".ttf", ".otf"):
                continue
            font_id = QFontDatabase.addApplicationFont(str(path))
            if font_id < 0:
                log(f"couldn't load font {path}")
                continue
            families += QFontDatabase.applicationFontFamilies(font_id)
    log(f"loaded font families: {sorted(set(families))}")
    return families


def is_arabic_script(ch: str) -> bool:
    cp = ord(ch)
    return (0x0600 <= cp <= 0x06FF or 0x0750 <= cp <= 0x077F or 0x08A0 <= cp <= 0x08FF
            or 0xFB50 <= cp <= 0xFDFF or 0xFE70 <= cp <= 0xFEFF)


def script_runs(text: str) -> list[tuple[int, int, str]]:
    """Split text into (start, length, kind) runs; kind is 'fa' (Arabic script) or 'latin'.

    Spaces and punctuation take the kind of the text before them, so a space inside a Persian
    phrase stays Persian; leading neutrals take the kind of the first letter.
    """
    kinds: list[str | None] = []
    for ch in text:
        if is_arabic_script(ch):
            kinds.append("fa")
        elif ch.isalnum():
            kinds.append("latin")
        else:
            kinds.append(None)
    last = next((k for k in kinds if k), "latin")
    for i, k in enumerate(kinds):
        if k:
            last = k
        else:
            kinds[i] = last
    runs: list[tuple[int, int, str]] = []
    for i, k in enumerate(kinds):
        if runs and runs[-1][2] == k:
            runs[-1] = (runs[-1][0], runs[-1][1] + 1, k)
        else:
            runs.append((i, 1, k))
    return runs


def font_chains(font_latin: str, font_farsi: str, installed: set[str]) -> dict[str, list[str]]:
    """Ordered family lists per script, keeping only fonts that are actually installed."""
    def pick(*names: str) -> list[str]:
        seen: list[str] = []
        for n in names:
            if n and n.casefold() in installed and n not in seen:
                seen.append(n)
        return seen

    latin = pick(font_latin, "Tinos", "Liberation Serif", "DejaVu Serif", "Times New Roman", font_farsi)
    farsi = pick(font_farsi, "Sahel", "Vazirmatn", "Tahoma", font_latin, "Tinos")
    return {"latin": latin, "fa": farsi}
