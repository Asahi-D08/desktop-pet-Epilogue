from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from app.config.character import ThemeColors
from app.ui.theme import assistant_message_style, system_message_style, user_message_style


class _MessageBubble(QLabel):
    def __init__(self, text: str, style: str, parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setWordWrap(True)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.setStyleSheet(style)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Minimum)


class ChatInputBox(QPlainTextEdit):
    """Enter 发送，Shift+Enter 换行。

    占位字在聚焦 / 中文输入法组字时隐藏，避免和正在输入的字叠在一起。
    内边距用 document margin，不用 stylesheet 的 padding（后者会让占位字和正文错位）。
    """

    submitted = Signal()
    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hint = ""
        self._composing = False
        self.document().setDocumentMargin(6)

    def setPlaceholderText(self, text: str) -> None:  # noqa: N802
        self._hint = text
        self._refresh_hint()

    def _refresh_hint(self) -> None:
        # 有焦点或 IME 组字时隐藏灰色提示，否则组字会和占位字重叠。
        visible = not self.hasFocus() and not self._composing
        super().setPlaceholderText(self._hint if visible else "")

    def focusInEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().focusInEvent(event)
        self._refresh_hint()

    def focusOutEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        super().focusOutEvent(event)
        self._composing = False
        self._refresh_hint()

    def inputMethodEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._composing = bool(event.preeditString())
        super().inputMethodEvent(event)
        self._refresh_hint()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not (
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        ):
            self.submitted.emit()
            return
        super().keyPressEvent(event)


class QuickInputBar(QWidget):
    """贴在立绘下方的快捷输入条：待机时隐藏，单击立绘呼出，发完消息自动收起。"""

    send_requested = Signal(str)
    music_requested = Signal()
    dismiss_requested = Signal()

    def __init__(self, theme: ThemeColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("QuickInputBar")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(6)

        self.input_box = ChatInputBox(self)
        self.input_box.setPlaceholderText("和她说点什么…（Enter 发送，Esc 收起）")
        self.input_box.setFixedHeight(40)
        self.input_box.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.input_box.submitted.connect(self._submit)
        self.input_box.escape_pressed.connect(self.dismiss_requested)
        layout.addWidget(self.input_box, 1)

        self.music_button = QPushButton("♪", self)
        self.music_button.setObjectName("Music")
        self.music_button.setFixedSize(36, 40)
        self.music_button.setToolTip("背景音乐：选曲 / 暂停 / 音量")
        self.music_button.clicked.connect(self.music_requested)
        layout.addWidget(self.music_button)

        self.send_button = QPushButton("发送", self)
        self.send_button.setFixedSize(56, 40)
        self.send_button.clicked.connect(self._submit)
        layout.addWidget(self.send_button)

        self._busy = False

    def set_music_state(self, playing: bool, track: str) -> None:
        self.music_button.setProperty("active", playing)
        self.music_button.style().unpolish(self.music_button)
        self.music_button.style().polish(self.music_button)
        self.music_button.setToolTip(f"正在播放：{track}（点击选曲）" if playing else "背景音乐：选曲 / 暂停 / 音量")

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_button.setEnabled(not busy)
        self.send_button.setText("…" if busy else "发送")
        self.input_box.setEnabled(not busy)

    def focus_input(self) -> None:
        self.input_box.setFocus()

    def has_draft(self) -> bool:
        return bool(self.input_box.toPlainText().strip())

    def _submit(self) -> None:
        if self._busy:
            return
        text = self.input_box.toPlainText().strip()
        if not text:
            return
        self.input_box.clear()
        self.send_requested.emit(text)


class ChatPanel(QWidget):
    """聊天面板：消息流 + 输入框 + 语音开关。作为独立无边框窗口贴在桌宠旁边。"""

    send_requested = Signal(str)
    voice_toggled = Signal(bool)
    settings_requested = Signal()
    clear_requested = Signal()
    hide_requested = Signal()

    def __init__(self, display_name: str, theme: ThemeColors, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.theme = theme
        self.setObjectName("ChatPanel")
        # 注意不能用 Qt.Tool：macOS 上无父窗口的 Tool 窗口在应用失焦时会被系统自动隐藏。
        self.setWindowFlags(
            Qt.WindowType.Window
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(360)
        self.setMinimumHeight(420)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        frame = QWidget(self)
        frame.setObjectName("ChatPanel")
        root.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel(display_name, frame)
        title.setObjectName("PanelTitle")
        header.addWidget(title)
        header.addStretch(1)
        self.voice_button = QPushButton("语音 关", frame)
        self.voice_button.setObjectName("Icon")
        self.voice_button.setCheckable(True)
        self.voice_button.setToolTip("开启 / 关闭日语语音朗读")
        self.voice_button.toggled.connect(self._on_voice_toggled)
        header.addWidget(self.voice_button)
        settings_button = QPushButton("设置", frame)
        settings_button.setObjectName("Icon")
        settings_button.clicked.connect(self.settings_requested)
        header.addWidget(settings_button)
        hide_button = QPushButton("收起", frame)
        hide_button.setObjectName("Icon")
        hide_button.clicked.connect(self.hide_requested)
        header.addWidget(hide_button)
        layout.addLayout(header)

        self.scroll = QScrollArea(frame)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages_host = QWidget(self.scroll)
        self.messages_host.setStyleSheet("background: transparent;")
        self.messages_layout = QVBoxLayout(self.messages_host)
        self.messages_layout.setContentsMargins(2, 2, 6, 2)
        self.messages_layout.setSpacing(8)
        self.messages_layout.addStretch(1)
        self.scroll.setWidget(self.messages_host)
        layout.addWidget(self.scroll, 1)

        self.status_label = QLabel("", frame)
        self.status_label.setObjectName("Status")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        input_row = QHBoxLayout()
        self.input_box = ChatInputBox(frame)
        self.input_box.setPlaceholderText("和她说点什么…（Enter 发送，Shift+Enter 换行）")
        self.input_box.setFixedHeight(64)
        self.input_box.submitted.connect(self._submit)
        input_row.addWidget(self.input_box, 1)
        self.send_button = QPushButton("发送", frame)
        self.send_button.setFixedHeight(64)
        self.send_button.clicked.connect(self._submit)
        input_row.addWidget(self.send_button)
        layout.addLayout(input_row)

        footer = QHBoxLayout()
        clear_button = QPushButton("清空记录", frame)
        clear_button.setObjectName("Icon")
        clear_button.clicked.connect(self.clear_requested)
        footer.addWidget(clear_button)
        footer.addStretch(1)
        layout.addLayout(footer)

        self.input_box.installEventFilter(self)
        self._busy = False

    # ---- public ----

    def set_voice_enabled(self, enabled: bool, *, available: bool = True) -> None:
        self.voice_button.blockSignals(True)
        self.voice_button.setChecked(enabled and available)
        self.voice_button.setEnabled(available)
        self.voice_button.setText("语音 开" if enabled and available else "语音 关")
        if not available:
            self.voice_button.setToolTip("角色包没有配置语音资源")
        self.voice_button.blockSignals(False)

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.send_button.setEnabled(not busy)
        self.send_button.setText("思考中…" if busy else "发送")

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)
        self.status_label.setVisible(bool(text))

    def add_user_message(self, text: str) -> None:
        self._add_bubble(text, user_message_style(self.theme), align_right=True)

    def add_assistant_message(self, text: str) -> None:
        self._add_bubble(text, assistant_message_style(self.theme), align_right=False)

    def add_system_message(self, text: str) -> None:
        label = QLabel(text, self.messages_host)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setStyleSheet(system_message_style(self.theme))
        self.messages_layout.insertWidget(self.messages_layout.count() - 1, label)
        self._scroll_to_bottom()

    def clear_messages(self) -> None:
        while self.messages_layout.count() > 1:
            item = self.messages_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def focus_input(self) -> None:
        self.input_box.setFocus()

    # ---- internal ----

    def _add_bubble(self, text: str, style: str, *, align_right: bool) -> None:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        bubble = _MessageBubble(text, style, self.messages_host)
        bubble.setMaximumWidth(int(self.width() * 0.78))
        if align_right:
            row.addStretch(1)
            row.addWidget(bubble)
        else:
            row.addWidget(bubble)
            row.addStretch(1)
        holder = QWidget(self.messages_host)
        holder.setStyleSheet("background: transparent;")
        holder.setLayout(row)
        self.messages_layout.insertWidget(self.messages_layout.count() - 1, holder)
        self._scroll_to_bottom()

    def _scroll_to_bottom(self) -> None:
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().maximum()))

    def _submit(self) -> None:
        if self._busy:
            return
        text = self.input_box.toPlainText().strip()
        if not text:
            return
        self.input_box.clear()
        self.send_requested.emit(text)

    def _on_voice_toggled(self, checked: bool) -> None:
        self.voice_button.setText("语音 开" if checked else "语音 关")
        self.voice_toggled.emit(checked)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if watched is self.input_box and event.type() == QEvent.Type.FocusIn:
            self.set_status(self.status_label.text())
        return super().eventFilter(watched, event)
