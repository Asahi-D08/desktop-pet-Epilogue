from __future__ import annotations

import json
import os
import queue
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, Signal

from app.config.character import CharacterVoice
from app.config.settings import TTSSettings


SERVER_START_TIMEOUT_SECONDS = 180
# 本地服务不走系统代理
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PROJECT_ROOT = Path(__file__).resolve().parents[2]
COMMON_WORK_DIRS = (
    PROJECT_ROOT / "GPT-SoVITS",  # Windows 便携包：整合包就放在项目根目录下
    Path.home() / "code" / "GPT-SoVITS",
    Path.home() / "GPT-SoVITS",
    Path.home() / "Desktop" / "GPT-SoVITS",
    Path.home() / "Documents" / "GPT-SoVITS",
)
COMMON_PYTHON_PATHS = (
    Path("/opt/anaconda3/envs/GPTSoVits/bin/python"),
    Path("/opt/miniconda3/envs/GPTSoVits/bin/python"),
    Path.home() / "miniconda3" / "envs" / "GPTSoVits" / "bin" / "python",
    Path.home() / "anaconda3" / "envs" / "GPTSoVits" / "bin" / "python",
    Path.home() / "miniforge3" / "envs" / "GPTSoVits" / "bin" / "python",
)


class TTSError(RuntimeError):
    """GPT-SoVITS 不可用或合成失败。"""


def resolve_project_path(value: str, base_dir: Path = PROJECT_ROOT) -> Path | None:
    """配置里的路径允许写成相对项目根目录（便携包整个文件夹随便放哪都能用）。"""
    text = value.strip()
    if not text:
        return None
    path = Path(text).expanduser()
    return path if path.is_absolute() else (base_dir / path)


def detect_gpt_sovits_work_dir() -> str:
    for candidate in COMMON_WORK_DIRS:
        if (candidate / "api_v2.py").is_file():
            return str(candidate)
    return ""


def detect_gpt_sovits_python(work_dir: str = "") -> str:
    candidates = list(COMMON_PYTHON_PATHS)
    if work_dir:
        root = resolve_project_path(work_dir) or Path(work_dir)
        candidates = [
            root / "runtime" / "python.exe",
            root / "runtime" / "bin" / "python",
            root / ".venv" / "bin" / "python",
            root / "venv" / "bin" / "python",
            *candidates,
        ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return ""


@dataclass
class _SynthesisJob:
    job_id: int
    text: str
    emotion: str


class GPTSoVITSEngine(QObject):
    """后台线程串行处理合成请求；确保本地 api_v2 服务在线并已切换到角色权重。"""

    audio_ready = Signal(int, str)  # job_id, wav path
    audio_failed = Signal(int, str)  # job_id, message
    status_changed = Signal(str)  # 给 UI 显示“正在启动语音服务…”之类

    def __init__(self, settings: TTSSettings, voice: CharacterVoice, base_dir: Path) -> None:
        super().__init__()
        self.settings = settings
        self.voice = voice
        self.base_dir = base_dir
        self._queue: queue.Queue[_SynthesisJob | None] = queue.Queue()
        self._cancelled: set[int] = set()
        self._lock = threading.Lock()
        self._weights_ready = False
        self._server_process: subprocess.Popen[bytes] | None = None
        self._thread = threading.Thread(target=self._run, name="gpt-sovits-engine", daemon=True)
        self._thread.start()

    # ---- public API（主线程调用） ----

    def update_settings(self, settings: TTSSettings) -> None:
        with self._lock:
            if settings.api_url != self.settings.api_url:
                self._weights_ready = False
            self.settings = settings

    def submit(self, job_id: int, text: str, emotion: str) -> None:
        self._queue.put(_SynthesisJob(job_id, text, emotion))

    def cancel(self, job_id: int) -> None:
        with self._lock:
            self._cancelled.add(job_id)

    def cancel_all(self) -> None:
        drained: list[_SynthesisJob] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except queue.Empty:
                break
            if item is not None:
                drained.append(item)
        with self._lock:
            for job in drained:
                self._cancelled.add(job.job_id)

    def warm_up(self) -> None:
        """开启语音时提前拉起服务 + 切权重，避免第一句话等太久。"""
        self._queue.put(_SynthesisJob(-1, "", ""))

    def shutdown(self) -> None:
        self._queue.put(None)
        process = self._server_process
        if process is not None and process.poll() is None:
            try:
                process.terminate()
                process.wait(timeout=5)
            except Exception:  # noqa: BLE001
                process.kill()
        self._server_process = None

    # ---- worker thread ----

    def _run(self) -> None:
        while True:
            job = self._queue.get()
            if job is None:
                return
            with self._lock:
                if job.job_id in self._cancelled:
                    self._cancelled.discard(job.job_id)
                    continue
            try:
                self._ensure_service()
                self._ensure_weights()
                if job.job_id < 0:
                    self.status_changed.emit("")
                    continue
                wav_path = self._synthesize(job)
            except TTSError as exc:
                self.status_changed.emit("")
                if job.job_id >= 0:
                    self.audio_failed.emit(job.job_id, str(exc))
                else:
                    self.audio_failed.emit(-1, str(exc))
                continue
            except Exception as exc:  # noqa: BLE001
                self.status_changed.emit("")
                self.audio_failed.emit(job.job_id, f"语音合成异常：{exc}")
                continue
            with self._lock:
                cancelled = job.job_id in self._cancelled
                self._cancelled.discard(job.job_id)
            if cancelled:
                Path(wav_path).unlink(missing_ok=True)
                continue
            self.audio_ready.emit(job.job_id, wav_path)

    def _ensure_service(self) -> None:
        host, port = self._host_port()
        own_process = self._server_process is not None and self._server_process.poll() is None
        if _probe_port(host, port, 1.0):
            if self._probe_docs():
                return
            if own_process:
                # 端口开着但 HTTP 不响应：可能还在加载模型，交给 _wait_for_port 等。
                self.status_changed.emit("语音服务正在启动，请稍候…")
                self._wait_for_port(host, port)
                return
            # 别的进程占着端口却不响应（常见于上次没退干净的残留 api_v2.py），
            # 不能把请求发过去白等两分钟。
            raise TTSError(
                f"端口 {port} 被一个无响应的进程占用（多半是残留的 GPT-SoVITS api_v2.py）。"
                f"请结束它后重试：lsof -nP -iTCP:{port} 查 PID，然后 kill -9 <PID>。"
            )
        if own_process:
            self.status_changed.emit("语音服务正在启动，请稍候…")
            self._wait_for_port(host, port)
            return

        settings = self.settings
        work_dir = resolve_project_path(settings.work_dir, self.base_dir)
        python_path = resolve_project_path(settings.python_path, self.base_dir)
        config_path = resolve_project_path(settings.tts_config_path, self.base_dir)
        if work_dir is None or not (work_dir / "api_v2.py").is_file():
            raise TTSError(
                f"GPT-SoVITS 服务未运行（{settings.api_url}），且未配置有效的 GPT-SoVITS 目录，无法自动启动。"
            )
        if python_path is None or not python_path.is_file():
            raise TTSError("GPT-SoVITS 服务未运行，且未配置 GPT-SoVITS 的 Python 解释器路径，无法自动启动。")
        if not _is_loopback(host):
            raise TTSError(f"GPT-SoVITS 服务地址不是本机（{settings.api_url}），无法自动启动，请手动启动服务。")

        command = [str(python_path), "api_v2.py", "-a", host, "-p", str(port)]
        if config_path is not None:
            command.extend(["-c", str(config_path)])

        log_dir = self.base_dir / "data" / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / "gpt_sovits.log"
        self.status_changed.emit("正在启动本地语音服务（首次加载模型可能需要一两分钟）…")
        env = os.environ.copy()
        env.setdefault("PYTHONUNBUFFERED", "1")
        env.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "1")
        popen_kwargs: dict[str, object] = {}
        if sys.platform == "win32":
            # 整合包的 python.exe 是控制台程序，不加这个会弹一个黑窗口。
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            popen_kwargs["start_new_session"] = True
        try:
            log_handle = log_path.open("ab")
            self._server_process = subprocess.Popen(  # noqa: S603
                command,
                cwd=str(work_dir),
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                env=env,
                **popen_kwargs,
            )
        except OSError as exc:
            raise TTSError(f"启动 GPT-SoVITS 失败：{exc}") from exc
        self._wait_for_port(host, port, log_path)

    def _wait_for_port(self, host: str, port: int, log_path: Path | None = None) -> None:
        deadline = time.monotonic() + SERVER_START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            process = self._server_process
            if process is not None and process.poll() is not None:
                hint = f"，日志：{log_path}" if log_path else ""
                raise TTSError(f"GPT-SoVITS 进程已退出（code {process.returncode}）{hint}")
            if _probe_port(host, port, 1.0) and self._probe_docs():
                self.status_changed.emit("")
                return
            time.sleep(1.0)
        raise TTSError("GPT-SoVITS 启动超时，请检查 data/logs/gpt_sovits.log。")

    def _probe_docs(self) -> bool:
        base = self._base_url()
        try:
            with _NO_PROXY_OPENER.open(f"{base}/openapi.json", timeout=3) as response:  # noqa: S310
                return response.status == 200
        except Exception:  # noqa: BLE001
            return False

    def _ensure_weights(self) -> None:
        with self._lock:
            if self._weights_ready:
                return
        self.status_changed.emit("正在加载角色声线…")
        for endpoint, path in (
            ("set_gpt_weights", self.voice.gpt_model_path),
            ("set_sovits_weights", self.voice.sovits_model_path),
        ):
            if path is None:
                continue
            url = f"{self._base_url()}/{endpoint}?{urllib.parse.urlencode({'weights_path': str(path)})}"
            try:
                with _NO_PROXY_OPENER.open(url, timeout=self.settings.timeout_seconds) as response:  # noqa: S310
                    response.read()
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", errors="replace")
                raise TTSError(f"切换声线失败（{endpoint}）：HTTP {exc.code} {body[:200]}") from exc
            except (urllib.error.URLError, TimeoutError) as exc:
                raise TTSError(f"切换声线失败（{endpoint}）：{exc}") from exc
        with self._lock:
            self._weights_ready = True
        self.status_changed.emit("")

    def _synthesize(self, job: _SynthesisJob) -> str:
        reference = self.voice.reference_for(job.emotion, fallback=next(iter(self.voice.references)))
        payload = {
            "text": job.text,
            "text_lang": self.voice.text_lang,
            "ref_audio_path": str(reference.audio_path),
            "prompt_text": reference.text,
            "prompt_lang": reference.lang or self.voice.ref_lang,
            "text_split_method": "cut5",
            "batch_size": 1,
            "media_type": "wav",
            "streaming_mode": False,
            "top_k": 15,
            "top_p": 1,
            "temperature": 1,
            "speed_factor": 1.0,
            "repetition_penalty": 1.35,
        }
        request = urllib.request.Request(
            url=self.settings.api_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={"Content-Type": "application/json"},
        )
        try:
            with _NO_PROXY_OPENER.open(request, timeout=self.settings.timeout_seconds) as response:  # noqa: S310
                audio = response.read()
        except urllib.error.HTTPError as exc:
            body = exc.read().decode("utf-8", errors="replace")
            raise TTSError(f"语音合成失败：HTTP {exc.code} {body[:200]}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            raise TTSError(f"语音合成请求失败：{exc}") from exc
        if not audio:
            raise TTSError("语音服务返回了空音频。")
        with tempfile.NamedTemporaryFile(prefix="shinku_tts_", suffix=".wav", delete=False) as handle:
            handle.write(audio)
            return handle.name

    def _host_port(self) -> tuple[str, int]:
        parsed = urllib.parse.urlparse(self.settings.api_url)
        host = parsed.hostname or "127.0.0.1"
        if host == "localhost":
            host = "127.0.0.1"
        port = parsed.port or 9880
        return host, port

    def _base_url(self) -> str:
        parsed = urllib.parse.urlparse(self.settings.api_url)
        return f"{parsed.scheme or 'http'}://{parsed.netloc}"


def _probe_port(host: str, port: int, timeout: float) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def cleanup_temp_audio() -> None:
    tmp = Path(tempfile.gettempdir())
    for path in tmp.glob("shinku_tts_*.wav"):
        try:
            path.unlink()
        except OSError:
            pass


__all__ = [
    "GPTSoVITSEngine",
    "TTSError",
    "cleanup_temp_audio",
    "detect_gpt_sovits_python",
    "detect_gpt_sovits_work_dir",
]
