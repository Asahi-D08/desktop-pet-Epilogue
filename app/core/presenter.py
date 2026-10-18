from __future__ import annotations

from PySide6.QtCore import QObject, QTimer, Signal, Slot

from app.llm.reply import ChatReply, ReplySegment
from app.voice.gpt_sovits import GPTSoVITSEngine
from app.voice.playback import AudioPlayer


SEGMENT_GAP_MS = 350
MIN_SEGMENT_HOLD_MS = 1400
PER_CHAR_HOLD_MS = 110
VOICE_WAIT_TIMEOUT_MS = 150_000


class ReplyPresenter(QObject):
    """把一条分段回复按顺序“演”出来：切表情 → 显示台词 → （可选）播语音 → 下一段。

    语音开着时以音频播完为节拍；关着时按文字长度定时推进。两条路径对 UI 完全一致。
    """

    segment_started = Signal(int, object)  # index, ReplySegment
    finished = Signal()
    voice_status = Signal(str)
    voice_error = Signal(str)

    def __init__(self, player: AudioPlayer, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.player = player
        self.player.finished.connect(self._on_audio_finished)
        self.player.failed.connect(self._on_audio_failed)
        self._engine: GPTSoVITSEngine | None = None
        self.voice_enabled = False

        self._segments: list[ReplySegment] = []
        self._index = -1
        self._job_base = 0
        self._next_job_id = 1
        self._ready_audio: dict[int, str] = {}
        self._failed_jobs: set[int] = set()
        self._waiting_job: int | None = None
        self._error_reported = False

        self._advance_timer = QTimer(self)
        self._advance_timer.setSingleShot(True)
        self._advance_timer.timeout.connect(self._advance)
        self._voice_timeout = QTimer(self)
        self._voice_timeout.setSingleShot(True)
        self._voice_timeout.timeout.connect(self._on_voice_timeout)

    # ---- engine / voice switch ----

    def attach_engine(self, engine: GPTSoVITSEngine | None) -> None:
        if self._engine is not None:
            self._engine.audio_ready.disconnect(self._on_audio_ready)
            self._engine.audio_failed.disconnect(self._on_job_failed)
            self._engine.status_changed.disconnect(self.voice_status)
        self._engine = engine
        if engine is not None:
            engine.audio_ready.connect(self._on_audio_ready)
            engine.audio_failed.connect(self._on_job_failed)
            engine.status_changed.connect(self.voice_status)

    def set_voice_enabled(self, enabled: bool) -> None:
        self.voice_enabled = enabled and self._engine is not None
        if self.voice_enabled and self._engine is not None:
            self._engine.warm_up()
        if not self.voice_enabled:
            self._drop_pending_audio()
            if self.player.is_playing:
                self.player.stop()
                if self._index >= 0:
                    self._schedule_advance(SEGMENT_GAP_MS)

    @property
    def is_presenting(self) -> bool:
        return 0 <= self._index < len(self._segments)

    # ---- presenting ----

    def present(self, reply: ChatReply) -> None:
        self.stop()
        self._segments = list(reply.segments)
        if not self._segments:
            self.finished.emit()
            return
        self._error_reported = False
        self._job_base = self._next_job_id
        self._next_job_id += len(self._segments)
        if self.voice_enabled and self._engine is not None:
            for offset, segment in enumerate(self._segments):
                if segment.speech_text:
                    self._engine.submit(self._job_base + offset, segment.speech_text, segment.emotion)
        self._index = -1
        self._advance()

    def stop(self) -> None:
        self._advance_timer.stop()
        self._voice_timeout.stop()
        self._drop_pending_audio()
        self.player.stop()
        self._segments = []
        self._index = -1
        self._waiting_job = None

    def _advance(self) -> None:
        self._index += 1
        if self._index >= len(self._segments):
            self._index = -1
            self._segments = []
            self.finished.emit()
            return
        segment = self._segments[self._index]
        self.segment_started.emit(self._index, segment)

        job_id = self._job_base + self._index
        if self.voice_enabled and segment.speech_text and job_id not in self._failed_jobs:
            path = self._ready_audio.pop(job_id, None)
            if path is not None:
                self.player.play_file(path)
            else:
                self._waiting_job = job_id
                self._voice_timeout.start(VOICE_WAIT_TIMEOUT_MS)
            return
        self._schedule_advance(_hold_ms(segment))

    def _schedule_advance(self, delay_ms: int) -> None:
        self._advance_timer.start(max(0, delay_ms))

    # ---- engine callbacks ----

    @Slot(int, str)
    def _on_audio_ready(self, job_id: int, path: str) -> None:
        if not self._is_current_reply_job(job_id):
            _unlink(path)
            return
        if self._waiting_job == job_id:
            self._waiting_job = None
            self._voice_timeout.stop()
            self.player.play_file(path)
        else:
            self._ready_audio[job_id] = path

    @Slot(int, str)
    def _on_job_failed(self, job_id: int, message: str) -> None:
        if job_id < 0:
            self.voice_error.emit(message)
            return
        if not self._is_current_reply_job(job_id):
            return
        self._failed_jobs.add(job_id)
        if not self._error_reported:
            self._error_reported = True
            self.voice_error.emit(message)
        if self._waiting_job == job_id:
            self._waiting_job = None
            self._voice_timeout.stop()
            self._schedule_advance(_hold_ms(self._segments[self._index]))

    def _on_voice_timeout(self) -> None:
        if self._waiting_job is None:
            return
        self._failed_jobs.add(self._waiting_job)
        self._waiting_job = None
        if not self._error_reported:
            self._error_reported = True
            self.voice_error.emit("语音合成等待超时，已继续显示文字。")
        if self.is_presenting:
            self._schedule_advance(SEGMENT_GAP_MS)

    # ---- player callbacks ----

    @Slot()
    def _on_audio_finished(self) -> None:
        if self.is_presenting:
            self._schedule_advance(SEGMENT_GAP_MS)

    @Slot(str)
    def _on_audio_failed(self, message: str) -> None:
        if not self._error_reported:
            self._error_reported = True
            self.voice_error.emit(f"音频播放失败：{message}")

    # ---- helpers ----

    def _is_current_reply_job(self, job_id: int) -> bool:
        return bool(self._segments) and self._job_base <= job_id < self._job_base + len(self._segments)

    def _drop_pending_audio(self) -> None:
        if self._engine is not None:
            self._engine.cancel_all()
            if self._waiting_job is not None:
                self._engine.cancel(self._waiting_job)
        for path in self._ready_audio.values():
            _unlink(path)
        self._ready_audio.clear()
        self._failed_jobs.clear()
        self._waiting_job = None
        self._voice_timeout.stop()


def _hold_ms(segment: ReplySegment) -> int:
    return max(MIN_SEGMENT_HOLD_MS, PER_CHAR_HOLD_MS * len(segment.zh)) + SEGMENT_GAP_MS


def _unlink(path: str) -> None:
    from pathlib import Path

    try:
        Path(path).unlink(missing_ok=True)
    except OSError:
        pass
