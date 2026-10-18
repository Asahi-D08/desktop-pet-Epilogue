from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QLabel, QWidget

from app.config.character import ThemeColors
from app.ui.theme import bubble_style


class SpeechBubble(QLabel):
    """立绘上方的台词气泡，带逐字显示效果。"""

    typing_finished = Signal()

    def __init__(self, theme: ThemeColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.setStyleSheet(bubble_style(theme))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._full_text = ""
        self._shown = 0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self.hide)
        self.typing_interval_ms = 30
        self.hide()

    def say(self, text: str, *, auto_hide_ms: int | None = None) -> None:
        self._hide_timer.stop()
        self._full_text = text
        self._shown = 0
        self.setText("")
        self.show()
        self.raise_()
        if self.typing_interval_ms <= 0 or not text:
            self._finish()
        else:
            self._timer.start(self.typing_interval_ms)
        if auto_hide_ms is not None:
            self._hide_timer.start(auto_hide_ms)

    def hide_later(self, delay_ms: int) -> None:
        self._hide_timer.start(delay_ms)

    def _tick(self) -> None:
        self._shown += 1
        if self._shown >= len(self._full_text):
            self._finish()
            return
        self.setText(self._full_text[: self._shown])

    def _finish(self) -> None:
        self._timer.stop()
        self.setText(self._full_text)
        self.typing_finished.emit()
