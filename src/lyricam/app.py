"""Command line, tray icon and start-up."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QTimer, QUrl, Qt
from PySide6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

from . import __version__, lyrics, net
from .config import SCHEMA, Config
from .fonts import assets_dir, load_fonts, user_fonts_dir
from .overlay import Bridge, Overlay
from .players import MprisPoller, SmtcPoller, list_smtc_players
from .util import install_crash_logging, log, log_file, set_debug


def app_icon() -> QIcon:
    png = assets_dir() / "icon.png"
    if png.is_file():
        return QIcon(str(png))
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#6c5ce7"))
    p.drawEllipse(2, 2, 60, 60)
    font = QFont()
    font.setPixelSize(40)
    font.setBold(True)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, "\u266a")
    p.end()
    return QIcon(pm)


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        prog="lyricam",
        description="Synced lyrics overlay. Settings live in a config file; flags override it.")
    ap.add_argument("--config", type=Path, help="use this config file instead of the default one")
    ap.add_argument("--print-config", action="store_true", help="show the config file path and the effective settings")
    ap.add_argument("--list-players", action="store_true",
                    help="Windows: list the apps Windows sees as media sessions, then exit")
    ap.add_argument("--check-network", action="store_true",
                    help="test the connection to LRCLIB (through the configured proxy) and exit")
    ap.add_argument("--version", action="store_true")
    for key, (_default, types, help_text) in SCHEMA.items():
        flag = "--" + key.replace("_", "-")
        if types is bool:
            ap.add_argument(flag, dest=key, action=argparse.BooleanOptionalAction, default=None, help=help_text)
        else:
            kind = str if types is str or (isinstance(types, tuple) and str in types) else \
                   float if isinstance(types, tuple) and float in types else int
            ap.add_argument(flag, dest=key, type=kind, default=None, help=help_text)
    return ap.parse_args(argv)


def check_network(proxy_problem: str | None) -> int:
    import time

    print(f"server: {lyrics.LRCLIB_URL}")
    print(f"proxy:  {net.describe()}")
    if proxy_problem:
        print(f"warning: {proxy_problem}")
    started = time.monotonic()
    try:
        results = lyrics._http_json("/api/search", {"q": "hello"}, timeout=15, retries=1)
    except Exception as exc:  # report, don't crash: this is a diagnostic
        print(f"FAILED after {time.monotonic() - started:.1f}s: {exc!r}")
        return 1
    print(f"OK in {time.monotonic() - started:.1f}s ({len(results or [])} results)")
    return 0


def main(argv=None) -> int:
    install_crash_logging()
    args = parse_args(argv)
    if args.version:
        print(f"lyricam {__version__}")
        return 0

    cfg = Config.load(args.config)
    cfg.apply_overrides({k: getattr(args, k) for k in SCHEMA})
    set_debug(cfg.debug)
    if args.print_config:
        print(f"# {cfg.path}")
        print(cfg.describe())
        return 0

    proxy_problem = net.configure(cfg.proxy)
    if proxy_problem:
        cfg.problems.append(proxy_problem)
    lyrics.LRCLIB_URL = (os.environ.get("LRCLIB_URL") or cfg.lrclib_url).rstrip("/")

    if args.check_network:
        return check_network(proxy_problem)

    if args.list_players:
        if sys.platform != "win32":
            sys.exit("--list-players is for Windows. On Linux try: busctl --user list | grep mpris")
        asyncio.run(list_smtc_players())
        return 0

    if cfg.embed and sys.platform == "win32":
        print("embed is not available on Windows (no file path from the media session); ignoring.",
              file=sys.stderr)
        cfg.values["embed"] = False
    if cfg.embed:
        try:
            import mutagen  # noqa: F401
        except ImportError:
            sys.exit("embed needs mutagen: pip install mutagen")

    # Wayland clients can't pick their position or force "always on top",
    # so run through XWayland, where both work.
    if (sys.platform.startswith("linux") and os.environ.get("XDG_SESSION_TYPE") == "wayland"
            and not cfg.native_wayland):
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("lyricam")
    app.setWindowIcon(app_icon())
    load_fonts()

    overlay = Overlay(cfg)
    overlay.show()

    bridge = Bridge()
    bridge.snapshot.connect(overlay.on_snapshot)  # queued: emitted from the poller thread
    poller_cls = SmtcPoller if sys.platform == "win32" else MprisPoller
    poller = poller_cls(bridge.snapshot.emit, cfg.player, embed=cfg.embed,
                        embed_overwrite=cfg.embed_overwrite, aimp=cfg.aimp)
    threading.Thread(target=lambda: asyncio.run(poller.run()), daemon=True).start()

    tray = QSystemTrayIcon(app_icon(), app)
    menu = QMenu()
    lock = QAction("Click-through (lock position)", menu, checkable=True, checked=True)
    lock.toggled.connect(overlay.set_locked)
    open_cfg = QAction("Open config file", menu)
    open_cfg.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(cfg.path))))
    open_log = QAction("Open log file", menu)

    def show_log() -> None:
        path = log_file()
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("(empty: start lyricam with --debug, or set \"debug\": true in config.json)\n")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    open_log.triggered.connect(show_log)
    open_fonts = QAction("Open fonts folder", menu)

    def show_fonts_folder() -> None:
        user_fonts_dir().mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(user_fonts_dir())))

    open_fonts.triggered.connect(show_fonts_folder)
    quit_action = QAction("Quit", menu)
    quit_action.triggered.connect(app.quit)
    for action in (lock, open_cfg, open_log, open_fonts, quit_action):
        menu.addAction(action)
    tray.setContextMenu(menu)
    tray.setToolTip(f"lyricam {__version__}")
    tray.show()
    if cfg.problems:
        tray.showMessage("lyricam: config problems", "\n".join(cfg.problems[:4]))
        log("; ".join(cfg.problems))

    signal.signal(signal.SIGINT, lambda *_: app.quit())
    ticker = QTimer()  # lets Python handle Ctrl-C while Qt's loop runs
    ticker.timeout.connect(lambda: None)
    ticker.start(300)

    return app.exec()
