from __future__ import annotations

import random
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QUrl, Signal, Slot
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer


BGM_EXTENSIONS = (".ogg", ".mp3", ".wav", ".flac", ".m4a")
BGM_MODES = {
    "loop_one": "单曲循环",
    "sequential": "顺序播放",
    "shuffle": "随机播放",
}
DUCK_RATIO = 0.3
VOLUME_FADE_MS = 500  # 调音量、说话时压低 / 恢复
TRANSITION_FADE_MS = 800  # 开始播放、切歌、暂停、停止


class BgmPlayer(QObject):
    """data/bgm/ 下的背景音乐，和语音用独立的播放器；所有音量变化都是渐变的。"""

    track_changed = Signal(str)  # 当前曲目名（文件名去掉扩展名），停止时为空
    playing_changed = Signal(bool)  # 正在出声（暂停 / 停止时为 False）
    failed = Signal(str)

    def __init__(self, music_dir: Path, volume_percent: int = 40, mode: str = "loop_one", parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.music_dir = music_dir
        self._output = QAudioOutput(self)
        self._output.setVolume(0.0)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._output)
        self._player.mediaStatusChanged.connect(self._on_status)
        self._player.errorOccurred.connect(self._on_error)
        self._player.playbackStateChanged.connect(lambda _state: self.playing_changed.emit(self.is_playing))
        self._fade = QPropertyAnimation(self._output, b"volume", self)
        self._fade.setEasingCurve(QEasingCurve.Type.InOutSine)
        self._fade.finished.connect(self._on_fade_finished)
        # 淡出结束后要做的事（暂停 / 停止 / 换曲）；新的渐变会顶掉还没执行的那件。
        self._pending: Callable[[], None] | None = None
        self._pending_kind = ""
        self._current: Path | None = None
        self._volume = max(0, min(100, int(volume_percent)))
        self._ducked = False
        self.mode = mode if mode in BGM_MODES else "loop_one"

    # ---- library ----

    def tracks(self) -> list[Path]:
        if not self.music_dir.is_dir():
            return []
        return sorted(
            (p for p in self.music_dir.iterdir() if p.is_file() and p.suffix.lower() in BGM_EXTENSIONS),
            key=lambda p: p.stem,
        )

    def find(self, name: str) -> Path | None:
        return next((p for p in self.tracks() if p.stem == name), None)

    @property
    def current_name(self) -> str:
        return self._current.stem if self._current is not None else ""

    @property
    def is_playing(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState

    @property
    def is_paused(self) -> bool:
        return self._player.playbackState() == QMediaPlayer.PlaybackState.PausedState

    # ---- control ----

    def play(self, name: str) -> bool:
        path = self.find(name)
        if path is None:
            return False
        self._start(path)
        return True

    def toggle_pause(self) -> None:
        """暂停 / 继续；还没选曲时从第一首开始放。正在淡出暂停时再点一下就是反悔，音量淡回来。"""
        if self._pending_kind == "switch":
            return
        if self._pending_kind in ("pause", "stop"):
            self._fade_to(self._target_volume(), TRANSITION_FADE_MS)
        elif self.is_playing:
            self._fade_to(0.0, TRANSITION_FADE_MS, self._player.pause, "pause")
        elif self.is_paused:
            self._output.setVolume(0.0)
            self._player.play()
            self._fade_to(self._target_volume(), TRANSITION_FADE_MS)
        else:
            self.skip_next()

    def skip_next(self) -> None:
        following = self._next_track()
        if following is not None:
            self._start(following)

    def stop(self, *, fade: bool = True) -> None:
        if fade and self.is_playing:
            self._fade_to(0.0, TRANSITION_FADE_MS, self._stop_now, "stop")
        else:
            self._stop_now()

    def set_mode(self, mode: str) -> None:
        if mode not in BGM_MODES:
            return
        self.mode = mode
        self._player.setLoops(QMediaPlayer.Loops.Infinite if mode == "loop_one" else QMediaPlayer.Loops.Once)

    def set_volume(self, percent: int) -> None:
        self._volume = max(0, min(100, int(percent)))
        self._retarget()

    def set_ducked(self, ducked: bool) -> None:
        if ducked != self._ducked:
            self._ducked = ducked
            self._retarget()

    # ---- fading ----

    def _target_volume(self) -> float:
        return self._volume / 100.0 * (DUCK_RATIO if self._ducked else 1.0)

    def _retarget(self) -> None:
        # 正在淡出（要暂停 / 停止 / 换曲）时不打断它；新音量会在下一次淡入时生效。
        if self.is_playing and not self._pending_kind:
            self._fade_to(self._target_volume(), VOLUME_FADE_MS)

    def _fade_to(self, volume: float, duration_ms: int, then: Callable[[], None] | None = None, kind: str = "") -> None:
        self._fade.stop()
        self._pending = then
        self._pending_kind = kind if then is not None else ""
        start = self._output.volume()
        if abs(start - volume) < 0.005:
            self._output.setVolume(volume)
            self._on_fade_finished()
            return
        self._fade.setStartValue(start)
        self._fade.setEndValue(volume)
        self._fade.setDuration(duration_ms)
        self._fade.start()

    @Slot()
    def _on_fade_finished(self) -> None:
        action = self._pending
        self._pending = None
        self._pending_kind = ""
        if action is not None:
            action()

    # ---- internal ----

    def _start(self, path: Path) -> None:
        self._current = path
        self.track_changed.emit(path.stem)
        if self.is_playing:
            self._fade_to(0.0, TRANSITION_FADE_MS, lambda: self._load_and_play(path), "switch")
        else:
            self._load_and_play(path)

    def _load_and_play(self, path: Path) -> None:
        self._fade.stop()
        self._output.setVolume(0.0)
        self._player.setSource(QUrl.fromLocalFile(str(path)))
        self.set_mode(self.mode)
        self._player.play()
        self._fade_to(self._target_volume(), TRANSITION_FADE_MS)

    def _stop_now(self) -> None:
        self._fade.stop()
        self._pending = None
        self._pending_kind = ""
        self._player.stop()
        self._player.setSource(QUrl())
        self._output.setVolume(0.0)
        if self._current is not None:
            self._current = None
            self.track_changed.emit("")

    def _next_track(self) -> Path | None:
        tracks = self.tracks()
        if not tracks:
            return None
        if self.mode == "shuffle":
            others = [t for t in tracks if t != self._current] or tracks
            return random.choice(others)
        if self._current in tracks:
            return tracks[(tracks.index(self._current) + 1) % len(tracks)]
        return tracks[0]

    @Slot(QMediaPlayer.MediaStatus)
    def _on_status(self, status: QMediaPlayer.MediaStatus) -> None:
        if status != QMediaPlayer.MediaStatus.EndOfMedia or self._current is None:
            return
        if self.mode == "loop_one":
            return
        following = self._next_track()
        if following is None:
            self.stop(fade=False)
        else:
            self._start(following)

    @Slot(QMediaPlayer.Error, str)
    def _on_error(self, error: QMediaPlayer.Error, message: str) -> None:
        if error == QMediaPlayer.Error.NoError:
            return
        self.failed.emit(message or "背景音乐播放失败")
        self.stop(fade=False)
