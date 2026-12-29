from __future__ import annotations

import time

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from app.voice.bgm import BGM_MODES, BgmPlayer


class MusicPanel(QWidget):
    """点输入条上的 ♪ 弹出的选曲面板；点面板外面自动收起。"""

    mode_changed = Signal(str)
    volume_committed = Signal(int)
    open_folder_requested = Signal()

    def __init__(self, bgm: BgmPlayer, volume: int, parent: QWidget | None = None) -> None:
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.bgm = bgm
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(300, 440)
        self._hidden_at = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        frame = QWidget(self)
        frame.setObjectName("ChatPanel")
        root.addWidget(frame)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("背景音乐", frame)
        title.setObjectName("PanelTitle")
        header.addWidget(title)
        header.addStretch(1)
        folder_button = QPushButton("文件夹", frame)
        folder_button.setObjectName("Icon")
        folder_button.setToolTip("打开 data/bgm/，可以往里放音乐或给曲目改名")
        folder_button.clicked.connect(self.open_folder_requested)
        header.addWidget(folder_button)
        layout.addLayout(header)

        self.now_label = QLabel("", frame)
        self.now_label.setObjectName("Status")
        layout.addWidget(self.now_label)

        self.search_box = QLineEdit(frame)
        self.search_box.setPlaceholderText("搜索曲目…")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.textChanged.connect(self._apply_filter)
        layout.addWidget(self.search_box)

        self.track_list = QListWidget(frame)
        self.track_list.itemClicked.connect(self._on_item_clicked)
        layout.addWidget(self.track_list, 1)

        controls = QHBoxLayout()
        self.play_button = QPushButton("▶ 播放", frame)
        self.play_button.clicked.connect(self.bgm.toggle_pause)
        controls.addWidget(self.play_button, 1)
        next_button = QPushButton("⏭ 下一首", frame)
        next_button.setObjectName("Secondary")
        next_button.clicked.connect(self.bgm.skip_next)
        controls.addWidget(next_button, 1)
        self.stop_button = QPushButton("■ 停止", frame)
        self.stop_button.setObjectName("Secondary")
        self.stop_button.clicked.connect(self.bgm.stop)
        controls.addWidget(self.stop_button, 1)
        layout.addLayout(controls)

        options = QHBoxLayout()
        self.mode_box = QComboBox(frame)
        for mode, label in BGM_MODES.items():
            self.mode_box.addItem(label, mode)
        self.mode_box.currentIndexChanged.connect(
            lambda _index: self.mode_changed.emit(self.mode_box.currentData())
        )
        options.addWidget(self.mode_box)
        options.addWidget(QLabel("音量", frame))
        self.volume_slider = QSlider(Qt.Orientation.Horizontal, frame)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(volume)
        self.volume_slider.valueChanged.connect(self.bgm.set_volume)
        self.volume_slider.sliderReleased.connect(
            lambda: self.volume_committed.emit(self.volume_slider.value())
        )
        options.addWidget(self.volume_slider, 1)
        layout.addLayout(options)

        self.bgm.track_changed.connect(lambda _name: self.refresh_state())
        self.bgm.playing_changed.connect(lambda _playing: self.refresh_state())

    # ---- public ----

    def toggle_at(self, anchor: QWidget) -> None:
        # Popup 在点到外面时先自己关掉，紧接着按钮的 clicked 又会把它打开；这一下点击直接吞掉。
        if self.isVisible() or time.monotonic() - self._hidden_at < 0.25:
            self.hide()
            return
        self.reload_tracks()
        self.search_box.clear()
        self.mode_box.blockSignals(True)
        self.mode_box.setCurrentIndex(max(0, self.mode_box.findData(self.bgm.mode)))
        self.mode_box.blockSignals(False)
        self._place_above(anchor)
        self.show()
        self.track_list.setFocus()

    def set_volume(self, volume: int) -> None:
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(volume)
        self.volume_slider.blockSignals(False)

    def reload_tracks(self) -> None:
        self.track_list.clear()
        for track in self.bgm.tracks():
            item = QListWidgetItem(track.stem, self.track_list)
            item.setData(Qt.ItemDataRole.UserRole, track.stem)
        if self.track_list.count() == 0:
            item = QListWidgetItem("（data/bgm/ 里还没有音乐）", self.track_list)
            item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.refresh_state()

    def refresh_state(self) -> None:
        current = self.bgm.current_name
        if self.bgm.is_playing:
            self.now_label.setText(f"♪ 正在播放：{current}")
            self.play_button.setText("⏸ 暂停")
        elif self.bgm.is_paused:
            self.now_label.setText(f"已暂停：{current}")
            self.play_button.setText("▶ 继续")
        else:
            self.now_label.setText("未在播放，点一首开始")
            self.play_button.setText("▶ 播放")
        self.stop_button.setEnabled(bool(current))
        for row in range(self.track_list.count()):
            item = self.track_list.item(row)
            name = item.data(Qt.ItemDataRole.UserRole)
            selected = bool(current) and name == current
            item.setText(f"♪  {name}" if selected else name)
            if selected:
                self.track_list.setCurrentItem(item)

    # ---- internal ----

    def hideEvent(self, event) -> None:  # type: ignore[no-untyped-def]  # noqa: N802
        self._hidden_at = time.monotonic()
        super().hideEvent(event)

    def _on_item_clicked(self, item: QListWidgetItem) -> None:
        name = item.data(Qt.ItemDataRole.UserRole)
        if not name:
            return
        if name == self.bgm.current_name and (self.bgm.is_playing or self.bgm.is_paused):
            self.bgm.toggle_pause()
        else:
            self.bgm.play(name)

    def _apply_filter(self, text: str) -> None:
        needle = text.strip().lower()
        for row in range(self.track_list.count()):
            item = self.track_list.item(row)
            name = item.data(Qt.ItemDataRole.UserRole) or ""
            item.setHidden(bool(needle) and needle not in name.lower())

    def _place_above(self, anchor: QWidget) -> None:
        screen = (anchor.screen() or QGuiApplication.primaryScreen()).availableGeometry()
        top_left = anchor.mapToGlobal(QPoint(0, 0))
        x = top_left.x() + anchor.width() - self.width()
        y = top_left.y() - self.height() - 6
        if y < screen.top():
            y = top_left.y() + anchor.height() + 6
        x = max(screen.left(), min(x, screen.right() - self.width()))
        y = max(screen.top(), min(y, screen.bottom() - self.height()))
        self.move(x, y)
