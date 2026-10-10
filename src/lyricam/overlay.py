"""The transparent, always-on-top, click-through lyrics window."""

from __future__ import annotations

import bisect

from PySide6.QtCore import QObject, QPoint, QPointF, QRectF, Qt, Signal, Slot
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QGuiApplication, QPainter,
                           QTextCharFormat, QTextLayout)
from PySide6.QtWidgets import QWidget

from .config import Config
from .fonts import font_chains, script_runs
from .players import Snapshot

PAD = 10
OUTLINE = [(dx, dy) for dx in (-2, 0, 2) for dy in (-2, 0, 2) if (dx, dy) != (0, 0)]


class Bridge(QObject):
    snapshot = Signal(object)


def _color(value: str, fallback: str) -> QColor:
    c = QColor(value)
    return c if c.isValid() else QColor(fallback)


class Overlay(QWidget):
    def __init__(self, cfg: Config) -> None:
        super().__init__(
            None,
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self.cfg = cfg
        self.locked = True
        self.rows: tuple[str, str, str, bool] = ("", "", "", False)
        self.main_size = cfg.font_size
        self.ctx_size = round(cfg.font_size * 0.65)
        self.fg = _color(cfg.color, "#ffffff")
        self.outline = _color(cfg.outline_color, "#000000")
        installed = {f.casefold() for f in QFontDatabase.families()}
        self.chains = font_chains(cfg.font_latin, cfg.font_farsi, installed)

        rows_h = [int(self.main_size * 1.6)]
        if cfg.context:
            rows_h = [int(self.ctx_size * 1.6)] + rows_h + [int(self.ctx_size * 1.6)]
        self.resize(cfg.width, sum(rows_h) + 2 * PAD)
        self.move(*self._initial_position())
        self._pos_when_unlocked: QPoint | None = None

    def _initial_position(self) -> tuple[int, int]:
        cfg = self.cfg
        if cfg.x is not None and cfg.y is not None:
            centre = QPoint(cfg.x + self.width() // 2, cfg.y + self.height() // 2)
            if QGuiApplication.screenAt(centre) is not None:  # ignore positions on a vanished monitor
                return cfg.x, cfg.y
        screen = QGuiApplication.primaryScreen().geometry()
        return (screen.x() + (screen.width() - self.width()) // 2,
                screen.y() + screen.height() - self.height() - cfg.bottom)

    def set_locked(self, locked: bool) -> None:
        """Locked = click-through. Unlocked = draggable, with a faint backdrop."""
        if locked and not self.locked and self._pos_when_unlocked is not None \
                and self.pos() != self._pos_when_unlocked:
            self.cfg.save_keys(x=self.x(), y=self.y())  # remember where the user put it
        self._pos_when_unlocked = None if locked else self.pos()
        self.locked = locked
        self.setWindowFlag(Qt.WindowType.WindowTransparentForInput, locked)
        self.show()
        self.update()

    @Slot(object)
    def on_snapshot(self, snap: Snapshot) -> None:
        prev = cur = nxt = ""
        is_status = False
        if snap.track:
            if snap.lines:
                lines = snap.lines
                i = bisect.bisect_right(lines, snap.position + self.cfg.offset, key=lambda l: l[0]) - 1
                prev = lines[i - 1][1] if i >= 1 else ""
                cur = lines[i][1] if 0 <= i < len(lines) else ""
                nxt = lines[i + 1][1] if i + 1 < len(lines) else ""
            elif snap.status:
                cur, is_status = snap.status, True
        rows = (prev, cur, nxt, is_status)
        if rows != self.rows:
            self.rows = rows
            self.update()

    def mousePressEvent(self, event) -> None:
        if not self.locked and event.button() == Qt.MouseButton.LeftButton:
            handle = self.windowHandle()
            if handle:
                handle.startSystemMove()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        if not self.locked:
            p.setBrush(QColor(0, 0, 0, 90))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(self.rect(), 12, 12)

        prev, cur, nxt, is_status = self.rows
        layout = [(cur, self.main_size, 0.6 if is_status else 1.0, self.cfg.bold)]
        if self.cfg.context:
            layout = [(prev, self.ctx_size, 0.5, False)] + layout + [(nxt, self.ctx_size, 0.5, False)]

        y = PAD
        width = self.width() - 2 * PAD
        for text, size, alpha, bold in layout:
            h = int(size * 1.6)
            self._draw_line(p, QRectF(PAD, y, width, h), text, size, alpha, bold)
            y += h

    # -- text ---------------------------------------------------------------------
    def make_layout(self, text: str, px: int, bold: bool):
        """Shape one line, using the Persian font for Arabic-script runs and the Latin font elsewhere."""
        font = QFont()
        font.setFamilies(self.chains["latin"] or [font.family()])
        font.setPixelSize(max(px, 1))
        font.setBold(bold)
        layout = QTextLayout(text, font)
        ranges = []
        for start, length, kind in script_runs(text):
            fmt = QTextCharFormat()
            if self.chains[kind]:
                fmt.setFontFamilies(self.chains[kind])
            r = QTextLayout.FormatRange()
            r.start, r.length, r.format = start, length, fmt
            ranges.append(r)
        layout.setFormats(ranges)
        layout.beginLayout()
        line = layout.createLine()
        line.setLineWidth(100000)
        layout.endLayout()
        return layout, line

    def fit(self, text: str, size: int, bold: bool, avail: float):
        """Shrink long lines (down to 55%), then cut them with an ellipsis."""
        px = size
        while True:
            layout, line = self.make_layout(text, px, bold)
            if line.naturalTextWidth() <= avail or px <= size * 0.55:
                break
            px -= 1
        for _ in range(3):
            width = line.naturalTextWidth()
            if width <= avail or len(text) <= 1:
                break
            text = text[: max(int(len(text) * avail / width) - 1, 1)].rstrip() + "\u2026"
            layout, line = self.make_layout(text, px, bold)
        return layout, line

    def _draw_line(self, p: QPainter, rect: QRectF, text: str, size: int, alpha: float, bold: bool) -> None:
        if not text:
            return
        layout, line = self.fit(text, size, bold, rect.width())
        x = rect.x() + (rect.width() - line.naturalTextWidth()) / 2
        y = rect.y() + (rect.height() - line.height()) / 2
        shadow = QColor(self.outline)
        shadow.setAlpha(int(230 * alpha))
        p.setPen(shadow)
        for dx, dy in OUTLINE:
            layout.draw(p, QPointF(x + dx, y + dy))
        fill = QColor(self.fg)
        fill.setAlpha(int(255 * alpha))
        p.setPen(fill)
        layout.draw(p, QPointF(x, y))
