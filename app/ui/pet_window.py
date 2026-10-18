from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QThread, QTimer, Signal, Slot
from PySide6.QtGui import QAction, QGuiApplication, QIcon, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QMessageBox,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.config.character import CharacterProfile
from app.config.settings import AppSettings, SettingsService
from app.core.chat_worker import ChatWorker
from app.core.conversation import ConversationStore
from app.core.presenter import ReplyPresenter
from app.core.screen_observer import ScreenObserver
from app.llm.client import OpenAICompatibleClient
from app.llm.reply import ChatReply, ReplySegment
from app.ui.bubble import SpeechBubble
from app.ui.chat_panel import ChatPanel, QuickInputBar
from app.ui.settings_dialog import SettingsDialog
from app.ui.theme import build_stylesheet
from app.voice.gpt_sovits import GPTSoVITSEngine, cleanup_temp_audio
from app.voice.playback import AudioPlayer


BUBBLE_AREA_HEIGHT = 150
QUICK_INPUT_HEIGHT = 56
IDLE_RESET_MS = 25_000
BUBBLE_LINGER_MS = 6_000
PANEL_GAP = 10
HISTORY_PRELOAD = 40


class PetWindow(QWidget):
    """桌宠主窗口：立绘 + 台词气泡 + 常驻输入条；聊天记录面板和托盘菜单都挂在这里。"""

    message_requested = Signal(str)
    observation_requested = Signal(str)
    client_changed = Signal(object)

    def __init__(
        self,
        base_dir: Path,
        settings_service: SettingsService,
        settings: AppSettings,
        profile: CharacterProfile,
    ) -> None:
        super().__init__(None)
        self.base_dir = base_dir
        self.settings_service = settings_service
        self.settings = settings
        self.profile = profile
        self._drag_offset: QPoint | None = None
        self._current_portrait: Path | None = None
        self._quitting = False

        self.setWindowTitle(profile.display_name)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        QApplication.instance().setStyleSheet(build_stylesheet(profile.theme))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addStretch(1)
        self.bubble = SpeechBubble(profile.theme, self)
        self.bubble.typing_interval_ms = settings.ui.typing_interval_ms
        layout.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)
        self.portrait = QLabel(self)
        self.portrait.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        self.portrait.setStyleSheet("background: transparent;")
        layout.addWidget(self.portrait, 0, Qt.AlignmentFlag.AlignHCenter)

        self.quick_input = QuickInputBar(profile.theme, self)
        self.quick_input.send_requested.connect(self._on_send)
        layout.addWidget(self.quick_input)

        self._apply_portrait_size(settings.ui.portrait_size)

        # 对话存储 + 后台模型线程
        self.store = ConversationStore(
            base_dir / "data" / "chat_history" / f"{profile.id}.jsonl",
            context_turns=settings.ui.history_context_turns,
        )
        self.worker = ChatWorker(OpenAICompatibleClient(settings.llm), profile, self.store)
        self.worker_thread = QThread(self)
        self.worker.moveToThread(self.worker_thread)
        self.message_requested.connect(self.worker.handle_user_message)
        self.observation_requested.connect(self.worker.handle_screen_observation)
        self.client_changed.connect(self.worker.set_client)
        self.worker.reply_ready.connect(self._on_reply)
        self.worker.failed.connect(self._on_chat_failed)
        self.worker.proactive_reply_ready.connect(self._on_proactive_reply)
        self.worker.proactive_failed.connect(self._on_proactive_failed)
        self.worker.busy_changed.connect(self._on_busy_changed)
        self.worker_thread.start()
        self._worker_busy = False

        # 语音
        self.player = AudioPlayer(settings.tts.volume, self)
        self.presenter = ReplyPresenter(self.player, self)
        self.presenter.segment_started.connect(self._on_segment_started)
        self.presenter.finished.connect(self._on_presentation_finished)
        self.presenter.voice_status.connect(self._on_voice_status)
        self.presenter.voice_error.connect(self._on_voice_error)
        self.engine: GPTSoVITSEngine | None = None
        if profile.voice is not None:
            self.engine = GPTSoVITSEngine(settings.tts, profile.voice, base_dir)
            self.presenter.attach_engine(self.engine)
        self.presenter.set_voice_enabled(settings.tts.enabled)

        # 聊天面板
        self.chat_panel = ChatPanel(profile.display_name, profile.theme)
        self.chat_panel.send_requested.connect(self._on_send)
        self.chat_panel.voice_toggled.connect(self._on_voice_toggled)
        self.chat_panel.settings_requested.connect(self.open_settings)
        self.chat_panel.clear_requested.connect(self._clear_history)
        self.chat_panel.hide_requested.connect(self.toggle_chat_panel)
        self.chat_panel.set_voice_enabled(settings.tts.enabled, available=self.engine is not None)
        self._preload_history()

        self.idle_timer = QTimer(self)
        self.idle_timer.setSingleShot(True)
        self.idle_timer.timeout.connect(self._reset_idle_portrait)

        # 定时截屏 → 主动搭话
        self.observer = ScreenObserver(
            settings.proactive,
            own_windows=lambda: [self, self.chat_panel],
            should_skip=self._proactive_skip_reason,
            screen_provider=lambda: self.screen(),
            parent=self,
        )
        self.observer.observation_ready.connect(self._on_observation_ready)
        self.observer.auto_disabled.connect(self._on_proactive_auto_disabled)
        self._last_user_activity = time.time()
        if settings.proactive.enabled:
            self.observer.start()

        self._build_tray()
        self._restore_position()
        self.set_portrait(profile.default_emotion)

    # ---- window / layout ----

    def _apply_portrait_size(self, size: int) -> None:
        self.portrait.setFixedSize(size, size)
        self.bubble.setFixedWidth(max(220, size))
        self.quick_input.setFixedWidth(max(240, size))
        self.setFixedSize(max(240, size), size + BUBBLE_AREA_HEIGHT + QUICK_INPUT_HEIGHT)
        if self._current_portrait is not None:
            self._render_portrait(self._current_portrait)

    def set_portrait(self, emotion: str | None) -> None:
        path = self.profile.pick_portrait(emotion, exclude=self._current_portrait)
        self._render_portrait(path)

    def _render_portrait(self, path: Path) -> None:
        self._current_portrait = path
        pixmap = QPixmap(str(path))
        if pixmap.isNull():
            return
        ratio = self.devicePixelRatioF()
        size = self.portrait.size()
        scaled = pixmap.scaled(
            int(size.width() * ratio),
            int(size.height() * ratio),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(ratio)
        self.portrait.setPixmap(scaled)

    def _restore_position(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        ui = self.settings.ui
        if ui.window_x is not None and ui.window_y is not None:
            x, y = ui.window_x, ui.window_y
        else:
            x = screen.right() - self.width() - 24
            y = screen.bottom() - self.height() - 8
        x = max(screen.left(), min(x, screen.right() - self.width()))
        y = max(screen.top(), min(y, screen.bottom() - self.height()))
        self.move(x, y)

    def _place_chat_panel(self) -> None:
        screen = QGuiApplication.primaryScreen().availableGeometry()
        panel = self.chat_panel
        panel_height = max(panel.minimumHeight(), self.height())
        panel.resize(panel.width(), panel_height)
        x = self.x() - panel.width() - PANEL_GAP
        if x < screen.left():
            x = self.x() + self.width() + PANEL_GAP
        y = self.y() + self.height() - panel_height
        y = max(screen.top(), min(y, screen.bottom() - panel_height))
        panel.move(x, y)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().showEvent(event)
        if self.settings.ui.chat_panel_open:
            self._place_chat_panel()
            self.chat_panel.show()
        else:
            self.quick_input.focus_input()

    def moveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().moveEvent(event)
        if self.chat_panel.isVisible():
            self._place_chat_panel()

    # ---- mouse ----

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            # 点在常驻输入条上时不要开始拖窗口，否则没法点选文字。
            if self.quick_input.geometry().contains(event.position().toPoint()):
                self._drag_offset = None
            else:
                self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            self._save_position()
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if not self.quick_input.geometry().contains(event.position().toPoint()):
                self.toggle_chat_panel()
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._build_menu().exec(event.globalPos())

    def _save_position(self) -> None:
        self.settings = replace(self.settings, ui=replace(self.settings.ui, window_x=self.x(), window_y=self.y()))
        self.settings_service.save_ui(self.settings.ui)

    # ---- tray / menu ----

    def _build_tray(self) -> None:
        icon_pixmap = QPixmap(str(self.profile.pick_portrait(self.profile.default_emotion))).scaled(
            64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        icon = QIcon(icon_pixmap)
        self.setWindowIcon(icon)
        QApplication.instance().setWindowIcon(icon)
        self.tray = QSystemTrayIcon(icon, self)
        self.tray.setToolTip(self.profile.display_name)
        self.tray.setContextMenu(self._build_menu())
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _build_menu(self) -> QMenu:
        menu = QMenu(self)
        toggle_chat = QAction("显示 / 收起聊天框", menu)
        toggle_chat.triggered.connect(self.toggle_chat_panel)
        menu.addAction(toggle_chat)

        voice_action = QAction("语音朗读", menu)
        voice_action.setCheckable(True)
        voice_action.setChecked(self.presenter.voice_enabled)
        voice_action.setEnabled(self.engine is not None)
        voice_action.toggled.connect(self._on_voice_toggled)
        menu.addAction(voice_action)

        proactive_action = QAction("看屏幕主动搭话", menu)
        proactive_action.setCheckable(True)
        proactive_action.setChecked(self.observer.is_running)
        proactive_action.toggled.connect(self._set_proactive_enabled)
        menu.addAction(proactive_action)

        toggle_pet = QAction("隐藏桌宠" if self.isVisible() else "显示桌宠", menu)
        toggle_pet.triggered.connect(self._toggle_visible)
        menu.addAction(toggle_pet)
        menu.addSeparator()

        settings_action = QAction("设置…", menu)
        settings_action.triggered.connect(self.open_settings)
        menu.addAction(settings_action)
        menu.addSeparator()

        quit_action = QAction("退出", menu)
        quit_action.triggered.connect(self.quit_app)
        menu.addAction(quit_action)
        return menu

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self._toggle_visible()

    def _toggle_visible(self) -> None:
        if self.isVisible():
            self.hide()
            self.chat_panel.hide()
        else:
            self.show()
        self.tray.setContextMenu(self._build_menu())

    def toggle_chat_panel(self) -> None:
        if self.chat_panel.isVisible():
            self.chat_panel.hide()
            open_state = False
        else:
            self._place_chat_panel()
            self.chat_panel.show()
            self.chat_panel.raise_()
            self.chat_panel.focus_input()
            open_state = True
        self.settings = replace(self.settings, ui=replace(self.settings.ui, chat_panel_open=open_state))
        self.settings_service.save_ui(self.settings.ui)

    # ---- chat flow ----

    def greet(self) -> None:
        segment = ReplySegment(zh=self.profile.initial_message, emotion=self.profile.default_emotion)
        self.chat_panel.add_assistant_message(segment.zh)
        self.set_portrait(segment.emotion)
        self.bubble.say(segment.zh, auto_hide_ms=BUBBLE_LINGER_MS + 80 * len(segment.zh))

    def _preload_history(self) -> None:
        entries = self.store.entries[-HISTORY_PRELOAD:]
        if not entries:
            return
        for entry in entries:
            if entry.role == "user":
                self.chat_panel.add_user_message(entry.text)
            elif entry.text.strip():
                self.chat_panel.add_assistant_message(entry.text)
        self.chat_panel.add_system_message("—— 以上是之前的对话 ——")

    @Slot(str)
    def _on_send(self, text: str) -> None:
        self.presenter.stop()
        self.idle_timer.stop()
        self._last_user_activity = time.time()
        if self.settings.proactive.reset_on_message:
            self.observer.postpone()
        self.chat_panel.add_user_message(text)
        self.chat_panel.set_status("")
        self.bubble.say("……", auto_hide_ms=None)
        self.message_requested.emit(text)

    @Slot(bool)
    def _on_busy_changed(self, busy: bool) -> None:
        self._worker_busy = busy
        self.chat_panel.set_busy(busy)
        self.quick_input.set_busy(busy)

    @Slot(object)
    def _on_reply(self, reply: ChatReply) -> None:
        self.presenter.present(reply)

    @Slot(str)
    def _on_chat_failed(self, message: str) -> None:
        self.bubble.hide()
        self.chat_panel.add_system_message(f"出错了：{message}")
        self.chat_panel.set_status("发送失败，可在「设置」里检查 API 配置。")
        self.quick_input.focus_input()

    # ---- proactive（定时截屏主动搭话） ----

    def _proactive_skip_reason(self) -> str | None:
        if not self.isVisible():
            return "桌宠已隐藏，跳过本次观察"
        if self._worker_busy:
            return "模型正忙，稍后再看屏幕"
        if self.presenter.is_presenting:
            return "正在说话，稍后再看屏幕"
        if self.quick_input.has_draft() or (
            self.chat_panel.isVisible() and self.chat_panel.input_box.toPlainText().strip()
        ):
            return "用户正在输入，稍后再看屏幕"
        idle = time.time() - self._last_user_activity
        if idle < self.settings.proactive.cooldown_seconds:
            return "刚聊过，先安静一会儿"
        return None

    @Slot(str)
    def _on_observation_ready(self, image_data_url: str) -> None:
        self.observation_requested.emit(image_data_url)

    @Slot(object)
    def _on_proactive_reply(self, reply: ChatReply) -> None:
        self.observer.report_result(True)
        if reply.is_silent:
            return
        self.chat_panel.add_system_message("她看了一眼屏幕……")
        self.presenter.present(reply)

    @Slot(str)
    def _on_proactive_failed(self, message: str) -> None:
        self.observer.report_result(False, message)
        self.chat_panel.set_status(f"主动观察失败：{message}")

    @Slot(str)
    def _on_proactive_auto_disabled(self, message: str) -> None:
        self.settings = replace(self.settings, proactive=replace(self.settings.proactive, enabled=False))
        self.settings_service.save_proactive(self.settings.proactive)
        self.chat_panel.add_system_message(message)
        self.chat_panel.set_status("")
        self.tray.setContextMenu(self._build_menu())

    def _set_proactive_enabled(self, enabled: bool) -> None:
        self.settings = replace(self.settings, proactive=replace(self.settings.proactive, enabled=enabled))
        self.settings_service.save_proactive(self.settings.proactive)
        if enabled and not self.observer.is_running:
            self.observer.start()
        elif not enabled and self.observer.is_running:
            self.observer.stop()
        self.tray.setContextMenu(self._build_menu())

    @Slot(int, object)
    def _on_segment_started(self, index: int, segment: ReplySegment) -> None:
        self.set_portrait(segment.emotion)
        self.bubble.say(segment.zh)
        self.chat_panel.add_assistant_message(segment.zh)

    @Slot()
    def _on_presentation_finished(self) -> None:
        self.bubble.hide_later(BUBBLE_LINGER_MS)
        self.idle_timer.start(IDLE_RESET_MS)

    def _reset_idle_portrait(self) -> None:
        self.set_portrait(self.profile.default_emotion)

    def _clear_history(self) -> None:
        answer = QMessageBox.question(
            self.chat_panel,
            "清空聊天记录",
            "确定要删除本地全部聊天记录吗？她会忘掉之前聊过的内容。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.presenter.stop()
        self.store.clear()
        self.chat_panel.clear_messages()
        self.chat_panel.add_system_message("聊天记录已清空")

    # ---- voice ----

    @Slot(bool)
    def _on_voice_toggled(self, enabled: bool) -> None:
        if self.engine is None:
            enabled = False
        self.presenter.set_voice_enabled(enabled)
        self.chat_panel.set_voice_enabled(enabled, available=self.engine is not None)
        self.settings = replace(self.settings, tts=replace(self.settings.tts, enabled=enabled))
        self.settings_service.save_tts(self.settings.tts)
        self.tray.setContextMenu(self._build_menu())
        if not enabled:
            self.chat_panel.set_status("")

    @Slot(str)
    def _on_voice_status(self, text: str) -> None:
        self.chat_panel.set_status(text)

    @Slot(str)
    def _on_voice_error(self, message: str) -> None:
        self.chat_panel.set_status(f"语音不可用：{message}")
        self.chat_panel.add_system_message(f"语音不可用，已继续文字聊天：{message}")

    # ---- settings ----

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self.profile, parent=self, base_dir=self.base_dir)
        if dialog.exec() != SettingsDialog.DialogCode.Accepted or dialog.result_settings is None:
            return
        new_settings = replace(
            dialog.result_settings,
            ui=replace(
                dialog.result_settings.ui,
                window_x=self.settings.ui.window_x,
                window_y=self.settings.ui.window_y,
                chat_panel_open=self.settings.ui.chat_panel_open,
            ),
        )
        self.apply_settings(new_settings)

    def apply_settings(self, new_settings: AppSettings) -> None:
        old = self.settings
        self.settings = new_settings
        self.settings_service.save(new_settings)

        if new_settings.llm != old.llm:
            self.client_changed.emit(OpenAICompatibleClient(new_settings.llm))
        self.store.context_turns = max(1, new_settings.ui.history_context_turns)
        self.bubble.typing_interval_ms = new_settings.ui.typing_interval_ms
        if new_settings.ui.portrait_size != old.ui.portrait_size:
            self._apply_portrait_size(new_settings.ui.portrait_size)
            self._restore_position()

        self.player.set_volume(new_settings.tts.volume)
        if self.engine is not None:
            self.engine.update_settings(new_settings.tts)
        voice_enabled = new_settings.tts.enabled and self.engine is not None
        self.presenter.set_voice_enabled(voice_enabled)
        self.chat_panel.set_voice_enabled(voice_enabled, available=self.engine is not None)

        self.observer.update_settings(new_settings.proactive)
        if new_settings.proactive.enabled and not self.observer.is_running:
            self.observer.start()
        elif not new_settings.proactive.enabled and self.observer.is_running:
            self.observer.stop()
        self.tray.setContextMenu(self._build_menu())

    # ---- lifecycle ----

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.observer.stop()
        self.presenter.stop()
        if self.engine is not None:
            self.engine.shutdown()
        cleanup_temp_audio()
        self.worker_thread.quit()
        self.worker_thread.wait(3000)
        self.tray.hide()
        self.chat_panel.close()
        QApplication.instance().quit()

    def closeEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        if self._quitting:
            event.accept()
            return
        event.ignore()
        self.hide()
        self.chat_panel.hide()
