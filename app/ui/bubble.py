from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from app.config.character import ThemeColors


TAIL_HEIGHT = 10
TAIL_HALF_WIDTH = 8
CORNER_RADIUS = 14
PAD_X = 14
PAD_Y = 10


class SpeechBubble(QWidget):
    """立绘上方的对话气泡，带小尾巴和逐字显示效果。"""

    typing_started = Signal()
    typing_finished = Signal()

    def __init__(self, theme: ThemeColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(PAD_X, PAD_Y, PAD_X, PAD_Y + TAIL_HEIGHT)
        layout.setSpacing(0)

        self._label = QLabel("", self)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._label.setStyleSheet(
            f"background: transparent; color: {theme.text_color}; font-size: 14px;"
        )
        layout.addWidget(self._label)

        self._max_bubble_width = 340
        self._full_text = ""
        self._shown = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)
        self.typing_interval_ms = 30
        self.hide()

    def set_max_bubble_width(self, width: int) -> None:
        self._max_bubble_width = max(200, width)
        if self.isVisible():
            self._resize_for_text(self._label.text())

    def text(self) -> str:
        return self._label.text()

    @property
    def is_typing(self) -> bool:
        return self._timer.isActive()

    def say(self, text: str, *, auto_hide_ms: int | None = None) -> None:
        self._hide_timer.stop()
        self._full_text = text
        self._shown = 0
        self._set_displayed_text("")
        self.show()
        self.raise_()
        if self.typing_interval_ms <= 0 or not text:
            self._finish()
        else:
            self._timer.start(self.typing_interval_ms)
            self.typing_started.emit()
        if auto_hide_ms is not None:
            self._hide_timer.start(auto_hide_ms)

    def hide_later(self, delay_ms: int) -> None:
        self._hide_timer.start(delay_ms)

    def _resize_for_text(self, text: str) -> None:
        max_text_w = max(140, self._max_bubble_width - PAD_X * 2)
        fm = QFontMetrics(self._label.font())
        bounds = fm.boundingRect(
            QRect(0, 0, max_text_w, 10_000),
            Qt.AlignmentFlag.AlignLeft | Qt.TextFlag.TextWordWrap,
            text or "…",
        )
        label_w = max(24, min(max_text_w, bounds.width() + 6))
        label_h = max(fm.height(), bounds.height() + 4)
        self._label.setFixedSize(label_w, label_h)
        self.setFixedSize(label_w + PAD_X * 2, label_h + PAD_Y * 2 + TAIL_HEIGHT)

    def _set_displayed_text(self, text: str) -> None:
        self._label.setText(text)
        self._resize_for_text(text)
        self.update()

    def _tick(self) -> None:
        self._shown += 1
        if self._shown >= len(self._full_text):
            self._finish()
            return
        self._set_displayed_text(self._full_text[: self._shown])

    def _finish(self) -> None:
        self._timer.stop()
        self._set_displayed_text(self._full_text)
        self.typing_finished.emit()

    def paintEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        w = float(self.width())
        h = float(self.height())
        if w < 10 or h <= TAIL_HEIGHT + 6:
            return

        pad = 1.5
        x1, y1 = pad, pad
        x2, y2 = w - pad, h - TAIL_HEIGHT - pad
        r = min(float(CORNER_RADIUS), (x2 - x1) / 2.0, (y2 - y1) / 2.0)
        cx = (x1 + x2) / 2.0
        tx1 = max(x1 + r, cx - TAIL_HALF_WIDTH)
        tx2 = min(x2 - r, cx + TAIL_HALF_WIDTH)

        path = QPainterPath()
        path.moveTo(x1 + r, y1)
        path.lineTo(x2 - r, y1)
        path.arcTo(QRectF(x2 - 2 * r, y1, 2 * r, 2 * r), 90, -90)
        path.lineTo(x2, y2 - r)
        path.arcTo(QRectF(x2 - 2 * r, y2 - 2 * r, 2 * r, 2 * r), 0, -90)
        path.lineTo(tx2, y2)
        path.lineTo(cx, h - pad)
        path.lineTo(tx1, y2)
        path.lineTo(x1 + r, y2)
        path.arcTo(QRectF(x1, y2 - 2 * r, 2 * r, 2 * r), -90, -90)
        path.lineTo(x1, y1 + r)
        path.arcTo(QRectF(x1, y1, 2 * r, 2 * r), 180, -90)
        path.closeSubpath()

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        fill = QColor(self.theme.bubble_background_color)
        fill.setAlpha(245)
        painter.setBrush(fill)
        painter.setPen(QPen(QColor(self.theme.border_color), 1.4))
        painter.drawPath(path)
