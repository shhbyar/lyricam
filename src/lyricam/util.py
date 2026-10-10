"""Paths and logging shared by the whole app."""

from __future__ import annotations

import os
import sys
import threading
import time
import traceback
from pathlib import Path

APP = "lyricam"
DEBUG = False
_LOG_FILE_MAX = 512 * 1024


def config_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / APP


def cache_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / APP / "cache"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP


def log_file() -> Path:
    return config_dir() / "lyricam.log"


def set_debug(on: bool) -> None:
    global DEBUG
    DEBUG = on
    if on and sys.stderr is None:  # windowed build: keep the log on disk instead
        try:
            path = log_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size > _LOG_FILE_MAX:
                path.write_text("")
        except OSError:
            pass


def log(msg: str) -> None:
    if not DEBUG:
        return
    if sys.stderr is not None:
        print(f"[lyricam] {msg}", file=sys.stderr, flush=True)
        return
    try:
        with log_file().open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
    except OSError:
        pass


def write_log_file(text: str) -> None:
    try:
        path = log_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def install_crash_logging() -> None:
    """Unhandled errors vanish in a windowed build; always record them in the log file."""
    def hook(exc_type, exc, tb) -> None:
        write_log_file("CRASH\n" + "".join(traceback.format_exception(exc_type, exc, tb)))
        if sys.stderr is not None:
            sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = hook
    threading.excepthook = lambda args: hook(args.exc_type, args.exc_value, args.exc_traceback)
