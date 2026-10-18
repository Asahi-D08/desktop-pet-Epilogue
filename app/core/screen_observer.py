from __future__ import annotations

import base64
import time
from collections.abc import Callable

from PySide6.QtCore import QBuffer, QIODevice, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QScreen
from PySide6.QtWidgets import QWidget

from app.config.settings import ProactiveSettings


MAX_CONSECUTIVE_FAILURES = 3
HIDE_BEFORE_GRAB_MS = 160


def capture_screen_data_url(screen: QScreen | None, *, max_width: int, quality: int) -> str:
    """整屏截图 → 缩放 → JPEG → data URL。截不到（无权限 / 黑屏）返回空字符串。"""
    screen = screen or QGuiApplication.primaryScreen()
    if screen is None:
        return ""
    pixmap = screen.grabWindow(0)
    if pixmap.isNull():
        return ""
    image = pixmap.toImage()
    if image.width() > max_width:
        image = image.scaledToWidth(max_width, Qt.TransformationMode.SmoothTransformation)
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, "JPEG", quality):
        return ""
    encoded = base64.b64encode(bytes(buffer.data())).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


class ScreenObserver(QObject):
    """每隔一段时间截屏一次，交给 ChatWorker 决定要不要主动搭话。

    只负责“什么时候截、截完发出去”；要不要说话由模型判断，要不要跳过由 PetWindow 给的 `should_skip` 决定。
    """

    observation_ready = Signal(str)  # image data URL
    status = Signal(str)
    auto_disabled = Signal(str)

    def __init__(
        self,
        settings: ProactiveSettings,
        *,
        own_windows: Callable[[], list[QWidget]],
        should_skip: Callable[[], str | None],
        screen_provider: Callable[[], QScreen | None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self._own_windows = own_windows
        self._should_skip = should_skip
        self._screen_provider = screen_provider
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)
        self._consecutive_failures = 0
        self._running = False
        self.last_capture_at: float | None = None

    # ---- control ----

    @property
    def is_running(self) -> bool:
        return self._running

    def start(self) -> None:
        self._running = True
        self._consecutive_failures = 0
        self._schedule(self.settings.interval_seconds)

    def stop(self) -> None:
        self._running = False
        self._timer.stop()

    def update_settings(self, settings: ProactiveSettings) -> None:
        self.settings = settings
        if self._running:
            self._schedule(settings.interval_seconds)

    def postpone(self, seconds: int | None = None) -> None:
        """用户刚说过话 / 刚有回复时往后推一轮，避免抢话。"""
        if self._running:
            self._schedule(seconds if seconds is not None else self.settings.interval_seconds)

    def report_result(self, ok: bool, message: str = "") -> None:
        if ok:
            self._consecutive_failures = 0
            return
        self._consecutive_failures += 1
        if self._consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
            self.stop()
            self.auto_disabled.emit(
                f"主动观察连续失败 {MAX_CONSECUTIVE_FAILURES} 次，已自动关闭。最近一次错误：{message}\n"
                "常见原因：当前模型不支持图片输入；可在设置里换成支持视觉的模型后重新开启。"
            )

    # ---- internals ----

    def _schedule(self, seconds: int) -> None:
        self._timer.start(max(15, int(seconds)) * 1000)

    def _tick(self) -> None:
        if not self._running:
            return
        reason = self._should_skip()
        if reason:
            self.status.emit(reason)
            self._schedule(max(20, self.settings.interval_seconds // 3))
            return
        windows = [w for w in self._own_windows() if w.isVisible()] if self.settings.hide_own_windows else []
        if windows:
            for window in windows:
                window.setWindowOpacity(0.0)
            QTimer.singleShot(HIDE_BEFORE_GRAB_MS, lambda: self._grab_and_restore(windows))
        else:
            self._grab_and_restore([])

    def _grab_and_restore(self, hidden: list[QWidget]) -> None:
        try:
            data_url = capture_screen_data_url(
                self._screen_provider(),
                max_width=self.settings.max_image_width,
                quality=self.settings.jpeg_quality,
            )
        finally:
            for window in hidden:
                window.setWindowOpacity(1.0)
        if not self._running:
            return
        self.last_capture_at = time.time()
        if not data_url:
            self.report_result(False, "截屏失败（可能没有屏幕录制权限）")
            self._schedule(self.settings.interval_seconds)
            return
        self.observation_ready.emit(data_url)
        self._schedule(self.settings.interval_seconds)
