"""User configuration: a JSON file, with command-line flags layered on top.

Precedence: built-in defaults < config file < command-line flags.
Location: ~/.config/lyricam/config.json (Linux), %APPDATA%\\lyricam\\config.json (Windows).
JSON is used because the app also writes to it (the window position) and the standard
library can both read and write it; TOML can only be read without extra dependencies.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .util import config_dir, log

NUM = (int, float)
STR_OR_NONE = (str, type(None))
INT_OR_NONE = (int, type(None))

# key: (default, accepted types, description)
SCHEMA: dict[str, tuple] = {
    "player": (None, STR_OR_NONE, "only follow players whose name / app id contains this text"),
    "offset": (0.0, NUM, "seconds; positive shows lyrics earlier, negative later"),
    "width": (1100, int, "overlay width in pixels"),
    "x": (None, INT_OR_NONE, "window x position (saved automatically when you lock after dragging)"),
    "y": (None, INT_OR_NONE, "window y position"),
    "bottom": (90, int, "gap above the bottom of the screen when x/y are not set"),
    "font_size": (36, int, "pixel size of the current line"),
    "context": (True, bool, "also show the previous and next line"),
    "font_latin": ("Times New Roman", str, "font for Latin text (falls back to the bundled Tinos)"),
    "font_farsi": ("Sahel", str, "font for Persian / Arabic-script text (bundled)"),
    "bold": (True, bool, "bold current line"),
    "color": ("#ffffff", str, "text colour"),
    "outline_color": ("#000000", str, "outline colour"),
    "proxy": (None, STR_OR_NONE, "proxy for LRCLIB requests: socks5h://host:port, socks5://user:pass@host:port, "
                                 "http://host:port; 'none' forces a direct connection; unset follows the "
                                 "system/ALL_PROXY settings"),
    "lrclib_url": ("https://lrclib.net", str, "LRCLIB server (use a mirror if lrclib.net is blocked)"),
    "embed": (False, bool, "write found lyrics into the audio file's tags (Linux only)"),
    "embed_overwrite": (False, bool, "with embed: replace existing, different synced lyrics"),
    "aimp": (False, bool, "Windows: always read the position from AIMP's Remote API"),
    "native_wayland": (False, bool, "Linux: don't force XWayland (window can't position itself)"),
    "debug": (False, bool, "verbose logging"),
}


def _accepts(value, types) -> bool:
    if isinstance(value, bool) and bool not in (types if isinstance(types, tuple) else (types,)):
        return False  # bool is an int subclass; don't let True pass as a number
    return isinstance(value, types)


class Config:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else config_dir() / "config.json"
        self.problems: list[str] = []
        self.values: dict = {k: spec[0] for k, spec in SCHEMA.items()}

    def __getattr__(self, name: str):
        try:
            return self.__dict__["values"][name]
        except KeyError:
            raise AttributeError(name) from None

    # -- loading -----------------------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> Config:
        cfg = cls(path)
        if not cfg.path.exists():
            cfg._write_defaults()
            return cfg
        try:
            data = json.loads(cfg.path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict):
                raise ValueError("top level must be an object")
        except (OSError, ValueError) as exc:
            log(f"config {cfg.path} unreadable ({exc}); using defaults")
            cfg.problems = [f"{cfg.path}: {exc}"]
            return cfg
        cfg.problems = []
        for key, value in data.items():
            if key.startswith("_"):
                continue  # comments / notes
            if key not in SCHEMA:
                cfg.problems.append(f"unknown key {key!r} ignored")
            elif not _accepts(value, SCHEMA[key][1]):
                cfg.problems.append(f"{key}: expected {SCHEMA[key][1]}, got {value!r}; using default")
            else:
                cfg.values[key] = value
        for p in cfg.problems:
            log(f"config: {p}")
        return cfg

    def apply_overrides(self, overrides: dict) -> None:
        """Command-line flags: anything that isn't None wins over the file."""
        for key, value in overrides.items():
            if key in SCHEMA and value is not None:
                self.values[key] = value

    # -- saving --------------------------------------------------------------------
    def _write_defaults(self) -> None:
        doc = {"_comment": "lyricam settings. Delete a key to get its default. "
                           "Command-line flags override this file."}
        doc.update({k: spec[0] for k, spec in SCHEMA.items()})
        self._write(doc)

    def save_keys(self, **changes) -> None:
        """Update only the given keys, keeping everything else in the file as the user left it."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8-sig")) if self.path.exists() else {}
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data.update(changes)
        self.values.update(changes)
        self._write(data)

    def _write(self, data: dict) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(tmp, self.path)
        except OSError as exc:
            log(f"couldn't write {self.path}: {exc}")

    def describe(self) -> str:
        return json.dumps(self.values, indent=2, ensure_ascii=False)
