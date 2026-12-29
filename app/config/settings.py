from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml


DEFAULT_GPT_SOVITS_API_URL = "http://127.0.0.1:9880/tts"


@dataclass(frozen=True)
class LLMSettings:
    base_url: str = "https://api.openai.com/v1"
    api_key: str = ""
    model: str = "gpt-4.1-mini"
    timeout_seconds: int = 60

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key.strip() and self.base_url.strip() and self.model.strip())


@dataclass(frozen=True)
class TTSSettings:
    enabled: bool = False
    api_url: str = DEFAULT_GPT_SOVITS_API_URL
    work_dir: str = ""
    python_path: str = ""
    tts_config_path: str = ""
    timeout_seconds: int = 120
    volume: int = 80


@dataclass(frozen=True)
class UISettings:
    portrait_size: int = 480
    lite_mode: bool = False  # 64x64 像素小人「电脑前上半身」轻量模式，关闭 Live2D 动画
    window_x: int | None = None
    window_y: int | None = None
    chat_panel_open: bool = False  # 有立绘下方常驻输入后，默认不打开完整聊天记录面板
    history_context_turns: int = 12
    typing_interval_ms: int = 30


@dataclass(frozen=True)
class ProactiveSettings:
    """定时截屏、按画面内容主动搭话。需要支持图片输入的模型。"""

    enabled: bool = True
    interval_seconds: int = 90
    reset_on_message: bool = True  # 用户每发一条消息就把倒计时重新计
    cooldown_seconds: int = 120
    max_image_width: int = 1280
    jpeg_quality: int = 70
    hide_own_windows: bool = True


@dataclass(frozen=True)
class BgmSettings:
    """背景音乐：曲目来自 data/bgm/。track 非空表示上次退出时正在播放，下次启动接着放。"""

    track: str = ""
    mode: str = "loop_one"  # loop_one / sequential / shuffle
    volume: int = 40
    duck_while_speaking: bool = True


@dataclass(frozen=True)
class AppSettings:
    llm: LLMSettings = field(default_factory=LLMSettings)
    tts: TTSSettings = field(default_factory=TTSSettings)
    ui: UISettings = field(default_factory=UISettings)
    proactive: ProactiveSettings = field(default_factory=ProactiveSettings)
    bgm: BgmSettings = field(default_factory=BgmSettings)


class SettingsService:
    """data/config/*.yaml 的读写。API key 单独放在 api.yaml 里，方便 gitignore。"""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = base_dir
        self.config_dir = base_dir / "data" / "config"
        self.api_path = self.config_dir / "api.yaml"
        self.system_path = self.config_dir / "system.yaml"
        # 便携包随包附带的预设（例如 tts 指向包内 GPT-SoVITS）；用户保存过 api.yaml 之后就不再看它。
        self.defaults_path = self.config_dir / "defaults.yaml"

    def load(self) -> AppSettings:
        api_data = _read_yaml(self.api_path) or _read_yaml(self.defaults_path)
        system_data = _read_yaml(self.system_path)
        llm = _dataclass_from_mapping(LLMSettings, api_data.get("llm"))
        tts = _dataclass_from_mapping(TTSSettings, api_data.get("tts"))
        ui = _dataclass_from_mapping(UISettings, system_data.get("ui"))
        proactive = _dataclass_from_mapping(ProactiveSettings, system_data.get("proactive"))
        bgm = _dataclass_from_mapping(BgmSettings, system_data.get("bgm"))
        return AppSettings(llm=llm, tts=tts, ui=ui, proactive=proactive, bgm=bgm)

    def save(self, settings: AppSettings) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        _write_yaml(self.api_path, {"llm": asdict(settings.llm), "tts": asdict(settings.tts)})
        _write_yaml(
            self.system_path,
            {"ui": asdict(settings.ui), "proactive": asdict(settings.proactive), "bgm": asdict(settings.bgm)},
        )

    def save_llm(self, llm: LLMSettings) -> AppSettings:
        settings = replace(self.load(), llm=llm)
        self.save(settings)
        return settings

    def save_tts(self, tts: TTSSettings) -> AppSettings:
        settings = replace(self.load(), tts=tts)
        self.save(settings)
        return settings

    def save_ui(self, ui: UISettings) -> AppSettings:
        settings = replace(self.load(), ui=ui)
        self.save(settings)
        return settings

    def save_proactive(self, proactive: ProactiveSettings) -> AppSettings:
        settings = replace(self.load(), proactive=proactive)
        self.save(settings)
        return settings

    def save_bgm(self, bgm: BgmSettings) -> AppSettings:
        settings = replace(self.load(), bgm=bgm)
        self.save(settings)
        return settings


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_yaml(path: Path, data: dict[str, Any]) -> None:
    path.write_text(
        yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )


def _dataclass_from_mapping(cls: type, data: Any):  # type: ignore[no-untyped-def]
    defaults = cls()
    if not isinstance(data, dict):
        return defaults
    kwargs: dict[str, Any] = {}
    for name, default_value in asdict(defaults).items():
        if name not in data:
            continue
        value = data[name]
        if value is None:
            kwargs[name] = default_value if default_value is not None else None
            continue
        if isinstance(default_value, bool):
            kwargs[name] = bool(value)
        elif isinstance(default_value, int):
            try:
                kwargs[name] = int(value)
            except (TypeError, ValueError):
                kwargs[name] = default_value
        elif isinstance(default_value, str):
            kwargs[name] = str(value)
        else:
            kwargs[name] = value
    return replace(defaults, **kwargs)
