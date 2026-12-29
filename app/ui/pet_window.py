from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QThread, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QActionGroup, QDesktopServices, QGuiApplication, QIcon, QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from app.config.character import CharacterProfile
from app.config.settings import AppSettings, BgmSettings, SettingsService
from app.core.chat_worker import ChatWorker
from app.core.conversation import ConversationStore
from app.core.presenter import ReplyPresenter
from app.core.screen_observer import ScreenObserver
from app.llm.client import OpenAICompatibleClient
from app.llm.reply import ChatReply, ReplySegment
from app.ui.bubble import SpeechBubble
from app.ui.chat_panel import ChatPanel, QuickInputBar
from app.ui.image_scale import load_scaled_image
from app.ui.live2d import Live2DWidget
from app.ui.music_panel import MusicPanel
from app.ui.settings_dialog import SettingsDialog
from app.ui.theme import build_stylesheet
from app.voice.bgm import BGM_MODES, BgmPlayer
from app.voice.gpt_sovits import GPTSoVITSEngine, cleanup_temp_audio
from app.voice.playback import AudioPlayer


BUBBLE_AREA_HEIGHT = 180
QUICK_INPUT_HEIGHT = 56
LITE_SPRITE_SIZE = 64
DRAG_THRESHOLD_PX = 6
CLICK_DEBOUNCE_MS = 180
IDLE_RESET_MS = 25_000
BUBBLE_LINGER_MS = 6_000
PANEL_GAP = 10
HISTORY_PRELOAD = 40
BGM_VOLUME_STEPS = (10, 20, 40, 60, 80, 100)


class PetWindow(QWidget):
    """桌宠主窗口：全身立绘 + 回复气泡；待机时隐藏聊天框，单击立绘呼出快捷输入，双击打开聊天记录。"""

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
        self._drag_origin: QPoint | None = None
        self._dragged = False
        self._live2d_drag_offset: QPoint | None = None
        self._current_portrait: Path | None = None
        self._quitting = False
        self._voice_playing = False

        self._click_timer = QTimer(self)
        self._click_timer.setSingleShot(True)
        self._click_timer.timeout.connect(self.toggle_quick_input)

        self._hover_hide_timer = QTimer(self)
        self._hover_hide_timer.setSingleShot(True)
        self._hover_hide_timer.timeout.connect(self._hide_hover_chat_btn_if_unhovered)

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
        self.bubble.typing_started.connect(self._sync_live2d_speaking)
        self.bubble.typing_finished.connect(self._sync_live2d_speaking)
        layout.addWidget(self.bubble, 0, Qt.AlignmentFlag.AlignHCenter)

        live2d_dir = base_dir / "character" / "live2d"
        self.live2d: Live2DWidget | None = None
        self._static_portrait: QLabel | None = None
        if (live2d_dir / "base.png").exists():
            self.live2d = Live2DWidget(live2d_dir, self)
            self.live2d.reaction_triggered.connect(self._on_live2d_reaction)
            self.live2d.window_drag_started.connect(self._on_live2d_drag_start)
            self.live2d.window_drag_moved.connect(self._on_live2d_drag_move)
            self.live2d.window_drag_ended.connect(self._on_live2d_drag_end)
            self.live2d.double_clicked.connect(self._on_live2d_double_click)
            self.live2d.hover_changed.connect(self._on_live2d_hover_changed)
            self.portrait: QWidget = self.live2d
            layout.addWidget(self.live2d, 0, Qt.AlignmentFlag.AlignHCenter)
        else:
            self._static_portrait = QLabel(self)
            self._static_portrait.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
            self._static_portrait.setStyleSheet("background: transparent;")
            self.portrait = self._static_portrait
            layout.addWidget(self._static_portrait, 0, Qt.AlignmentFlag.AlignHCenter)

        # 轻量模式：64x64 像素小人真红坐电脑前上半身形象（关闭 Live2D 动画以节省占用）
        self._lite_sprite_path = base_dir / "character" / "lite" / "shinku_pc_64.png"
        self._lite_portrait = QLabel(self)
        self._lite_portrait.setAlignment(Qt.AlignmentFlag.AlignBottom | Qt.AlignmentFlag.AlignHCenter)
        self._lite_portrait.setStyleSheet("background: transparent;")
        self._lite_portrait.setFixedSize(LITE_SPRITE_SIZE, LITE_SPRITE_SIZE)
        self._lite_portrait.setCursor(Qt.CursorShape.PointingHandCursor)
        self._lite_portrait.hide()
        layout.addWidget(self._lite_portrait, 0, Qt.AlignmentFlag.AlignHCenter)
        self._lite_mode = False

        # 底部预留固定透明槽位，快捷输入条/悬停对话胶囊隐藏/显示时立绘位置完全不跳动，且透明区域鼠标穿透。
        self._quick_input_slot = QWidget(self)
        self._quick_input_slot.setObjectName("QuickInputSlot")
        self._quick_input_slot.setFixedHeight(QUICK_INPUT_HEIGHT)
        slot_layout = QVBoxLayout(self._quick_input_slot)
        slot_layout.setContentsMargins(0, 0, 0, 0)
        self.quick_input = QuickInputBar(profile.theme, self._quick_input_slot)
        self.quick_input.send_requested.connect(self._on_send)
        self.quick_input.dismiss_requested.connect(self.hide_quick_input)
        self.quick_input.hide()
        slot_layout.addWidget(self.quick_input, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        self._hover_chat_btn = QPushButton("💬 和真红说话", self._quick_input_slot)
        self._hover_chat_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hover_chat_btn.setFixedHeight(32)
        self._hover_chat_btn.setStyleSheet(
            f"QPushButton {{"
            f"  background-color: rgba(255, 250, 252, 232);"
            f"  color: {profile.theme.text_color};"
            f"  border: 1.5px solid {profile.theme.border_color};"
            f"  border-radius: 16px;"
            f"  padding: 0 16px;"
            f"  font-size: 13px;"
            f"}}"
            f"QPushButton:hover {{"
            f"  background-color: {profile.theme.accent_color};"
            f"  color: #ffffff;"
            f"  border-color: {profile.theme.accent_color};"
            f"}}"
        )
        self._hover_chat_btn.clicked.connect(self.show_quick_input)
        self._hover_chat_btn.installEventFilter(self)
        self._hover_chat_btn.hide()
        slot_layout.addWidget(self._hover_chat_btn, 0, Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self._quick_input_slot)

        self._apply_display_mode(settings.ui.lite_mode, settings.ui.portrait_size)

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

        # 背景音乐
        self.bgm = BgmPlayer(base_dir / "data" / "bgm", settings.bgm.volume, settings.bgm.mode, self)
        self.bgm.track_changed.connect(self._on_bgm_track_changed)
        self.bgm.failed.connect(lambda message: self.chat_panel.set_status(f"背景音乐：{message}"))
        self.player.playing_changed.connect(self._on_voice_playing_changed)
        self.bgm.playing_changed.connect(self._refresh_music_button)
        self.music_panel = MusicPanel(self.bgm, settings.bgm.volume, self)
        self.music_panel.mode_changed.connect(self._set_bgm_mode)
        self.music_panel.volume_committed.connect(self._set_bgm_volume)
        self.music_panel.open_folder_requested.connect(self._open_bgm_folder)
        self.quick_input.music_requested.connect(self.toggle_music_panel)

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
        if settings.bgm.track:
            self.bgm.play(settings.bgm.track)

    # ---- window / layout ----

    def _render_lite_sprite(self) -> None:
        if not self._lite_sprite_path.exists():
            return
        pm = QPixmap(str(self._lite_sprite_path))
        if pm.isNull():
            return
        if pm.width() != LITE_SPRITE_SIZE or pm.height() != LITE_SPRITE_SIZE:
            pm = pm.scaled(
                LITE_SPRITE_SIZE,
                LITE_SPRITE_SIZE,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        self._lite_portrait.setPixmap(pm)

    def _apply_display_mode(self, lite_mode: bool, size: int) -> None:
        use_lite = lite_mode and self._lite_sprite_path.exists()
        self._lite_mode = use_lite
        if use_lite:
            self._hover_hide_timer.stop()
            self._hover_chat_btn.hide()
            if self.live2d is not None:
                self.live2d.set_active(False)
                self.live2d.hide()
            if self._static_portrait is not None:
                self._static_portrait.hide()
            self._render_lite_sprite()
            self._lite_portrait.show()
            self.portrait = self._lite_portrait
            bubble_width = 260
            input_width = 280
            self.bubble.set_max_bubble_width(bubble_width)
            self.quick_input.setFixedWidth(input_width)
            window_width = max(LITE_SPRITE_SIZE, bubble_width, input_width)
            self.setFixedSize(window_width, LITE_SPRITE_SIZE + BUBBLE_AREA_HEIGHT + QUICK_INPUT_HEIGHT + 12)
        else:
            self._lite_portrait.hide()
            if self.live2d is not None:
                self.live2d.show()
                self.live2d.set_active(True)
                self.portrait = self.live2d
            elif self._static_portrait is not None:
                self._static_portrait.show()
                self.portrait = self._static_portrait
            self._apply_portrait_size(size)

    def _apply_portrait_size(self, size: int) -> None:
        if self._lite_mode:
            return
        if self.live2d is not None:
            # 734x1024 + tight motion padding -> crisp aspect ~0.82
            l2d_w = max(260, round(size * 0.84))
            self.live2d.setFixedSize(l2d_w, size)
            portrait_w = l2d_w
        else:
            self.portrait.setFixedSize(size, size)
            portrait_w = size
        bubble_width = min(max(240, int(size * 0.85)), 380)
        input_width = min(max(260, int(size * 0.85)), 380)
        self.bubble.set_max_bubble_width(bubble_width)
        self.quick_input.setFixedWidth(input_width)
        window_width = max(portrait_w, bubble_width, input_width)
        self.setFixedSize(window_width, size + BUBBLE_AREA_HEIGHT + QUICK_INPUT_HEIGHT + 12)
        if self._static_portrait is not None and self._current_portrait is not None:
            self._render_portrait(self._current_portrait)

    def set_portrait(self, emotion: str | None) -> None:
        if self.live2d is not None:
            self.live2d.set_emotion(emotion)
        path = self.profile.pick_portrait(emotion, exclude=self._current_portrait)
        self._current_portrait = path
        if self._static_portrait is not None:
            self._render_portrait(path)

    def _render_portrait(self, path: Path) -> None:
        self._current_portrait = path
        if self._static_portrait is None:
            return
        ratio = self.devicePixelRatioF()
        size = self._static_portrait.size()
        image = load_scaled_image(str(path), round(size.width() * ratio), round(size.height() * ratio))
        if image.isNull():
            return
        scaled = QPixmap.fromImage(image)
        scaled.setDevicePixelRatio(ratio)
        self._static_portrait.setPixmap(scaled)

    # ---- Live2D interaction callbacks ----

    @Slot(str, str)
    def _on_live2d_reaction(self, zone: str, line: str) -> None:
        self._last_user_activity = time.time()
        if self.settings.proactive.reset_on_message:
            self.observer.postpone()
        if self.presenter.is_presenting or self._worker_busy:
            return
        self.bubble.say(line, auto_hide_ms=3800)

    @Slot(QPoint)
    def _on_live2d_drag_start(self, global_pos: QPoint) -> None:
        self._live2d_drag_offset = global_pos - self.frameGeometry().topLeft()

    @Slot(QPoint, int, int)
    def _on_live2d_drag_move(self, global_pos: QPoint, _dx: int, _dy: int) -> None:
        if self._live2d_drag_offset is not None:
            self.move(global_pos - self._live2d_drag_offset)

    @Slot()
    def _on_live2d_drag_end(self) -> None:
        if self._live2d_drag_offset is not None:
            self._live2d_drag_offset = None
            self._save_position()

    @Slot()
    def _on_live2d_double_click(self) -> None:
        self._click_timer.stop()
        self.hide_quick_input()
        self.toggle_chat_panel()

    @Slot(bool)
    def _on_live2d_hover_changed(self, hovered: bool) -> None:
        if self._lite_mode:
            return
        if hovered:
            self._hover_hide_timer.stop()
            if not self.quick_input.isVisible():
                self._hover_chat_btn.show()
        else:
            self._hover_hide_timer.start(420)

    def _hide_hover_chat_btn_if_unhovered(self) -> None:
        if not self._hover_chat_btn.underMouse() and (self.live2d is None or not self.live2d.underMouse()):
            self._hover_chat_btn.hide()

    @Slot(bool)
    def _on_voice_playing_changed(self, playing: bool) -> None:
        self._voice_playing = playing
        self.bgm.set_ducked(playing and self.settings.bgm.duck_while_speaking)
        self._sync_live2d_speaking()

    @Slot()
    def _sync_live2d_speaking(self) -> None:
        if self.live2d is not None:
            self.live2d.set_speaking(self._voice_playing or self.bubble.is_typing)

    def eventFilter(self, watched, event) -> bool:  # type: ignore[no-untyped-def]  # noqa: N802
        if watched is self._hover_chat_btn:
            if event.type() == QEvent.Type.Enter:
                self._hover_hide_timer.stop()
            elif event.type() == QEvent.Type.Leave:
                self._hover_hide_timer.start(260)
        return super().eventFilter(watched, event)

    def event(self, event: QEvent) -> bool:  # noqa: N802
        # 拖到另一块缩放比例不同的屏幕上时，按新的物理像素重新缩放立绘。
        if event.type() == QEvent.Type.DevicePixelRatioChange and self._current_portrait is not None:
            self._render_portrait(self._current_portrait)
        elif event.type() == QEvent.Type.WindowDeactivate:
            # 点到桌宠外面且未输入草稿时自动收起快捷输入条，回到干净待机。
            if (
                self.quick_input.isVisible()
                and not self.quick_input.has_draft()
                and not self.music_panel.isVisible()
            ):
                self.quick_input.hide()
        return super().event(event)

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
        panel_height = max(panel.minimumHeight(), min(self.height(), 640))
        panel.resize(panel.width(), panel_height)
        x = self.x() - panel.width() - PANEL_GAP
        if x < screen.left():
            x = self.x() + self.width() + PANEL_GAP
        y = self.y() + self.height() - panel_height
        y = max(screen.top(), min(y, screen.bottom() - panel_height))
        panel.move(x, y)

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().showEvent(event)

    def moveEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().moveEvent(event)
        if self.chat_panel.isVisible():
            self._place_chat_panel()

    # ---- mouse ----

    def _is_on_quick_input(self, local_pos: QPoint) -> bool:
        if not self.quick_input.isVisible():
            return False
        slot_pos = self._quick_input_slot.mapFromParent(local_pos)
        return self.quick_input.geometry().contains(slot_pos)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.MiddleButton:
            self.toggle_quick_input()
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            if self._is_on_quick_input(event.position().toPoint()):
                self._drag_offset = None
                self._drag_origin = None
                self._dragged = False
            elif self.live2d is None or self._lite_mode:
                self._drag_origin = event.globalPosition().toPoint()
                self._drag_offset = self._drag_origin - self.frameGeometry().topLeft()
                self._dragged = False
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.MouseButton.LeftButton:
            pos = event.globalPosition().toPoint()
            if self._drag_origin is not None and (pos - self._drag_origin).manhattanLength() >= DRAG_THRESHOLD_PX:
                self._dragged = True
            if self._dragged:
                self.move(pos - self._drag_offset)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._drag_offset is not None:
            was_drag = self._dragged
            self._drag_offset = None
            self._drag_origin = None
            self._dragged = False
            if was_drag:
                self._save_position()
            else:
                self._click_timer.start(CLICK_DEBOUNCE_MS)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._click_timer.stop()
            if not self._is_on_quick_input(event.position().toPoint()):
                self.hide_quick_input()
                self.toggle_chat_panel()
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._build_menu().exec(event.globalPos())

    def _save_position(self) -> None:
        self.settings = replace(self.settings, ui=replace(self.settings.ui, window_x=self.x(), window_y=self.y()))
        self.settings_service.save_ui(self.settings.ui)

    # ---- tray / menu ----

    def _build_tray(self) -> None:
        raw = QPixmap(str(self.profile.pick_portrait(self.profile.default_emotion)))
        if not raw.isNull() and raw.height() > raw.width():
            # 全身立绘取上半身头部方框做托盘图标，小尺寸下更清楚。
            side = min(raw.width(), int(raw.height() * 0.45))
            raw = raw.copy((raw.width() - side) // 2, 0, side, side)
        icon_pixmap = raw.scaled(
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
        quick_chat = QAction("收起快捷输入框" if self.quick_input.isVisible() else "打开快捷输入框", menu)
        quick_chat.triggered.connect(self.toggle_quick_input)
        menu.addAction(quick_chat)

        toggle_chat = QAction("显示 / 收起聊天记录", menu)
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

        lite_action = QAction("轻量模式（64×64 像素小人）", menu)
        lite_action.setCheckable(True)
        lite_action.setChecked(self._lite_mode)
        lite_action.setEnabled(self._lite_sprite_path.exists())
        lite_action.toggled.connect(self._set_lite_mode)
        menu.addAction(lite_action)

        menu.addMenu(self._build_bgm_menu(menu))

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

    def _build_bgm_menu(self, parent: QMenu) -> QMenu:
        current = self.bgm.current_name
        menu = QMenu(f"背景音乐：{current}" if current else "背景音乐", parent)

        pick_action = QAction("选择曲目…", menu)
        pick_action.triggered.connect(lambda: QTimer.singleShot(0, self.toggle_music_panel))
        menu.addAction(pick_action)

        pause_action = QAction("暂停" if self.bgm.is_playing else "继续 / 播放", menu)
        pause_action.triggered.connect(self.bgm.toggle_pause)
        menu.addAction(pause_action)

        stop_action = QAction("停止播放", menu)
        stop_action.setEnabled(bool(current))
        stop_action.triggered.connect(self._stop_bgm)
        menu.addAction(stop_action)

        mode_menu = menu.addMenu("播放模式")
        mode_group = QActionGroup(mode_menu)
        for mode, label in BGM_MODES.items():
            action = QAction(label, mode_menu)
            action.setCheckable(True)
            action.setChecked(self.bgm.mode == mode)
            action.triggered.connect(lambda _=False, m=mode: self._set_bgm_mode(m))
            mode_group.addAction(action)
            mode_menu.addAction(action)

        volume_menu = menu.addMenu(f"音量（{self.settings.bgm.volume}%）")
        volume_group = QActionGroup(volume_menu)
        for step in BGM_VOLUME_STEPS:
            action = QAction(f"{step}%", volume_menu)
            action.setCheckable(True)
            action.setChecked(self.settings.bgm.volume == step)
            action.triggered.connect(lambda _=False, v=step: self._set_bgm_volume(v))
            volume_group.addAction(action)
            volume_menu.addAction(action)

        duck_action = QAction("说话时压低音乐", menu)
        duck_action.setCheckable(True)
        duck_action.setChecked(self.settings.bgm.duck_while_speaking)
        duck_action.toggled.connect(self._set_bgm_duck)
        menu.addAction(duck_action)

        open_action = QAction("打开音乐文件夹…", menu)
        open_action.triggered.connect(self._open_bgm_folder)
        menu.addAction(open_action)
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

    def show_quick_input(self) -> None:
        if not self.isVisible():
            self.show()
        self._hover_hide_timer.stop()
        self._hover_chat_btn.hide()
        self.quick_input.show()
        self.activateWindow()
        self.raise_()
        self.quick_input.focus_input()

    def hide_quick_input(self) -> None:
        self.quick_input.hide()
        if not self._lite_mode and self.live2d is not None and self.live2d.underMouse():
            self._hover_chat_btn.show()

    def toggle_quick_input(self) -> None:
        if self.quick_input.isVisible():
            self.hide_quick_input()
        else:
            self.show_quick_input()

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
        if self._current_portrait is None:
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
        self.hide_quick_input()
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
        self.chat_panel.add_system_message(f"出错了：{message}")
        self.chat_panel.set_status("发送失败，可在「设置」里检查 API 配置。")
        if self.chat_panel.isVisible():
            self.bubble.hide()
        else:
            self.bubble.say(f"出错了：{message}", auto_hide_ms=BUBBLE_LINGER_MS)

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

    # ---- bgm ----

    def toggle_music_panel(self) -> None:
        if not self.isVisible():
            self.show()
        anchor = self.quick_input if self.quick_input.isVisible() else self.portrait
        self.music_panel.toggle_at(anchor)

    @Slot(str)
    def _on_bgm_track_changed(self, name: str) -> None:
        self._save_bgm(replace(self.settings.bgm, track=name))
        if name:
            self.chat_panel.set_status(f"♪ 正在播放：{name}")
        self._refresh_music_button()

    def _refresh_music_button(self) -> None:
        self.quick_input.set_music_state(self.bgm.is_playing, self.bgm.current_name)
        if self.live2d is not None:
            self.live2d.set_bgm_playing(self.bgm.is_playing)
        self.tray.setContextMenu(self._build_menu())

    def _stop_bgm(self) -> None:
        self.bgm.stop()
        self.chat_panel.set_status("")

    def _set_bgm_mode(self, mode: str) -> None:
        self.bgm.set_mode(mode)
        self._save_bgm(replace(self.settings.bgm, mode=mode))
        self.tray.setContextMenu(self._build_menu())

    def _set_bgm_volume(self, volume: int) -> None:
        self.bgm.set_volume(volume)
        self.music_panel.set_volume(volume)
        self._save_bgm(replace(self.settings.bgm, volume=volume))
        self.tray.setContextMenu(self._build_menu())

    def _set_bgm_duck(self, enabled: bool) -> None:
        if not enabled:
            self.bgm.set_ducked(False)
        self._save_bgm(replace(self.settings.bgm, duck_while_speaking=enabled))
        self.tray.setContextMenu(self._build_menu())

    def _open_bgm_folder(self) -> None:
        self.bgm.music_dir.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.bgm.music_dir)))

    def _save_bgm(self, bgm: BgmSettings) -> None:
        self.settings = replace(self.settings, bgm=bgm)
        self.settings_service.save_bgm(bgm)

    # ---- settings ----

    def open_settings(self) -> None:
        dialog = SettingsDialog(self.settings, self.profile, parent=self, base_dir=self.base_dir)
        if dialog.exec() != SettingsDialog.DialogCode.Accepted or dialog.result_settings is None:
            return
        new_settings = replace(
            dialog.result_settings,
            bgm=self.settings.bgm,
            ui=replace(
                dialog.result_settings.ui,
                window_x=self.settings.ui.window_x,
                window_y=self.settings.ui.window_y,
                chat_panel_open=self.settings.ui.chat_panel_open,
            ),
        )
        self.apply_settings(new_settings)

    def _reanchor_display_mode(self, lite_mode: bool, portrait_size: int) -> None:
        """切换轻量/常规模式或立绘尺寸时保持底边中心位置锚定，防止跳飞出屏。"""
        anchor_cx = self.x() + self.width() // 2
        anchor_bottom = self.y() + self.height()
        self._apply_display_mode(lite_mode, portrait_size)
        screen = QGuiApplication.primaryScreen().availableGeometry()
        nx = max(screen.left(), min(anchor_cx - self.width() // 2, screen.right() - self.width()))
        ny = max(screen.top(), min(anchor_bottom - self.height(), screen.bottom() - self.height()))
        self.move(nx, ny)
        self._save_position()
        if self.chat_panel.isVisible():
            self._place_chat_panel()

    def _set_lite_mode(self, enabled: bool) -> None:
        if enabled == self.settings.ui.lite_mode:
            return
        self.settings = replace(self.settings, ui=replace(self.settings.ui, lite_mode=enabled))
        self.settings_service.save_ui(self.settings.ui)
        self._reanchor_display_mode(enabled, self.settings.ui.portrait_size)
        self.tray.setContextMenu(self._build_menu())

    def apply_settings(self, new_settings: AppSettings) -> None:
        old = self.settings
        self.settings = new_settings
        self.settings_service.save(new_settings)

        if new_settings.llm != old.llm:
            self.client_changed.emit(OpenAICompatibleClient(new_settings.llm))
        self.store.context_turns = max(1, new_settings.ui.history_context_turns)
        self.bubble.typing_interval_ms = new_settings.ui.typing_interval_ms
        if (
            new_settings.ui.lite_mode != old.ui.lite_mode
            or new_settings.ui.portrait_size != old.ui.portrait_size
        ):
            self._reanchor_display_mode(new_settings.ui.lite_mode, new_settings.ui.portrait_size)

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
        # 退出时不清空 bgm.track，下次启动接着放。
        self.bgm.track_changed.disconnect(self._on_bgm_track_changed)
        self.bgm.stop(fade=False)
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
