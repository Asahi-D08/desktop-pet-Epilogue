from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, QUrl, Signal, Slot
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer


class AudioPlayer(QObject):
    """主线程上的单通道 WAV 播放器；播完自动删掉临时文件。"""

    finished = Signal()
    failed = Signal(str)
    playing_changed = Signal(bool)

    def __init__(self, volume_percent: int = 80, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._output = QAudioOutput(self)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.errorOccurred.connect(self._on_error)
        self._player.playbackStateChanged.connect(
            lambda state: self.playing_changed.emit(state == QMediaPlayer.PlaybackState.PlayingState)
        )
        self._current_path: Path | None = None
        self._done_emitted = True
        self.set_volume(volume_percent)

    def set_volume(self, percent: int) -> None:
        self._output.setVolume(max(0, min(100, int(percent))) / 100.0)

    @property
    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    def play_file(self, path: str) -> None:
        self.stop()
        self._current_path = Path(path)
        self._done_emitted = False
        self._player.setSource(QUrl.fromLocalFile(str(self._current_path)))
        self._player.play()

    def stop(self) -> None:
        if self._player.playbackState() != QMediaPlayer.PlaybackState.StoppedState:
            self._player.stop()
        self._player.setSource(QUrl())
        self._cleanup_file()
        self._done_emitted = True

    @Slot(QMediaPlayer.MediaStatus)
    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status in (
            QMediaPlayer.MediaStatus.EndOfMedia,
            QMediaPlayer.MediaStatus.InvalidMedia,
        ):
            self._finish()

    @Slot(QMediaPlayer.Error, str)
    def _on_error(self, error: QMediaPlayer.Error, message: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self.failed.emit(message or "音频播放失败")
        self._finish()

    def _finish(self) -> None:
        if self._done_emitted:
            return
        self._done_emitted = True
        self._player.setSource(QUrl())
        self._cleanup_file()
        self.finished.emit()

    def _cleanup_file(self) -> None:
        if self._current_path is not None:
            try:
                self._current_path.unlink(missing_ok=True)
            except OSError:
                pass
        self._current_path = None
