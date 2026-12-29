from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


PORTRAIT_SUFFIXES = {".png", ".webp", ".jpg", ".jpeg"}
DEFAULT_EMOTION = "平静"


class CharacterConfigError(RuntimeError):
    """角色包缺失或格式错误。"""


@dataclass(frozen=True)
class ToneReference:
    emotion: str
    audio_path: Path
    text: str
    lang: str = "ja"


@dataclass(frozen=True)
class CharacterVoice:
    gpt_model_path: Path | None
    sovits_model_path: Path | None
    references: dict[str, ToneReference]
    ref_lang: str = "ja"
    text_lang: str = "ja"

    def reference_for(self, emotion: str | None, fallback: str) -> ToneReference:
        key = (emotion or "").strip()
        if key in self.references:
            return self.references[key]
        if fallback in self.references:
            return self.references[fallback]
        return next(iter(self.references.values()))


@dataclass(frozen=True)
class ThemeColors:
    primary_color: str = "#c93b4a"
    primary_hover_color: str = "#a82c3a"
    accent_color: str = "#e0b04a"
    text_color: str = "#3a2a2c"
    secondary_text_color: str = "#7a4a50"
    muted_text_color: str = "#9a6a70"
    page_background_color: str = "#fff8f6"
    panel_background_color: str = "#fdebe9"
    input_background_color: str = "#ffffff"
    bubble_background_color: str = "#fdebe9"
    border_color: str = "#f0b8bc"


@dataclass(frozen=True)
class CharacterProfile:
    id: str
    display_name: str
    package_dir: Path
    system_prompt: str
    initial_message: str
    emotions: list[str]
    default_emotion: str
    portrait_pools: dict[str, list[Path]]
    voice: CharacterVoice | None = None
    theme: ThemeColors = field(default_factory=ThemeColors)

    def pick_portrait(self, emotion: str | None, exclude: Path | None = None) -> Path:
        """同一情绪下随机换一张立绘；首次加载（exclude 为 None）优先用第一张。"""
        key = (emotion or "").strip()
        pool = self.portrait_pools.get(key) or self.portrait_pools.get(self.default_emotion)
        if not pool:
            pool = next(iter(self.portrait_pools.values()))
        if len(pool) == 1 or exclude is None:
            return pool[0]
        candidates = [path for path in pool if path != exclude]
        return random.choice(candidates or pool)

    def normalize_emotion(self, emotion: str | None) -> str:
        key = (emotion or "").strip()
        return key if key in self.emotions else self.default_emotion


def load_character(package_dir: Path) -> CharacterProfile:
    manifest_path = package_dir / "character.json"
    if not manifest_path.exists():
        raise CharacterConfigError(f"角色清单不存在：{manifest_path}")
    try:
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CharacterConfigError(f"角色清单无法读取：{manifest_path}") from exc
    if not isinstance(raw, dict):
        raise CharacterConfigError("角色清单必须是 JSON 对象。")

    character_id = _required_text(raw, "id")
    display_name = _required_text(raw, "display_name")
    initial_message = _optional_text(raw, "initial_message", "……嗯，我在这里哦。")

    card_path = package_dir / _required_text(raw, "card")
    if not card_path.exists():
        raise CharacterConfigError(f"角色卡不存在：{card_path}")
    system_prompt = card_path.read_text(encoding="utf-8").strip()
    if not system_prompt:
        raise CharacterConfigError(f"角色卡为空：{card_path}")

    portraits_data = raw.get("portraits") if isinstance(raw.get("portraits"), dict) else {}
    portraits_root = package_dir / _optional_text(portraits_data, "root", "portraits")
    default_emotion = _optional_text(portraits_data, "default_emotion", DEFAULT_EMOTION)
    portrait_pools = _scan_portraits(
        portraits_root,
        default_emotion=default_emotion,
        emotion_map=portraits_data.get("emotion_map"),
    )

    emotions = _load_emotions(raw.get("emotions"), portrait_pools)
    if default_emotion not in emotions:
        default_emotion = emotions[0]

    voice = _load_voice(package_dir, raw.get("voice"))
    theme = _load_theme(raw.get("theme"))

    return CharacterProfile(
        id=character_id,
        display_name=display_name,
        package_dir=package_dir,
        system_prompt=system_prompt,
        initial_message=initial_message,
        emotions=emotions,
        default_emotion=default_emotion,
        portrait_pools=portrait_pools,
        voice=voice,
        theme=theme,
    )


def _scan_portraits(
    root: Path,
    *,
    default_emotion: str = DEFAULT_EMOTION,
    emotion_map: Any = None,
) -> dict[str, list[Path]]:
    """支持三种立绘组织方式：character.json 的 emotion_map、portraits/<情绪>/*.png、或根目录平铺图片。"""
    if not root.is_dir():
        raise CharacterConfigError(f"立绘目录不存在：{root}")

    if isinstance(emotion_map, dict) and emotion_map:
        pools: dict[str, list[Path]] = {}
        for emotion, files in emotion_map.items():
            if not isinstance(emotion, str) or not emotion.strip() or not isinstance(files, list):
                continue
            resolved = [
                root / name
                for name in files
                if isinstance(name, str)
                and (root / name).is_file()
                and (root / name).suffix.lower() in PORTRAIT_SUFFIXES
            ]
            if resolved:
                pools[emotion.strip()] = resolved
        if pools:
            return pools

    pools = {}
    for emotion_dir in sorted(root.iterdir()):
        if not emotion_dir.is_dir() or emotion_dir.name.startswith("."):
            continue
        images = sorted(
            path
            for path in emotion_dir.iterdir()
            if path.is_file() and path.suffix.lower() in PORTRAIT_SUFFIXES and not path.name.startswith(".")
        )
        if images:
            pools[emotion_dir.name] = images
    if not pools:
        flat_images = sorted(
            path
            for path in root.iterdir()
            if path.is_file() and path.suffix.lower() in PORTRAIT_SUFFIXES and not path.name.startswith(".")
        )
        if flat_images:
            pools[default_emotion] = flat_images
    if not pools:
        raise CharacterConfigError(f"立绘目录下没有任何图片：{root}")
    return pools


def _load_emotions(raw_emotions: Any, portrait_pools: dict[str, list[Path]]) -> list[str]:
    if isinstance(raw_emotions, list):
        emotions = [item.strip() for item in raw_emotions if isinstance(item, str) and item.strip()]
        if emotions:
            return emotions
    return list(portrait_pools)


def _load_voice(package_dir: Path, voice_data: Any) -> CharacterVoice | None:
    if voice_data is None:
        return None
    if not isinstance(voice_data, dict):
        raise CharacterConfigError("voice 必须是对象。")

    ref_lang = _optional_text(voice_data, "ref_lang", "ja")
    text_lang = _optional_text(voice_data, "text_lang", "ja")
    refs_path = package_dir / _required_text(voice_data, "tone_refs")
    if not refs_path.exists():
        raise CharacterConfigError(f"语气参考表不存在：{refs_path}")

    references: dict[str, ToneReference] = {}
    for line_no, line in enumerate(refs_path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [part.strip() for part in line.split("|")]
        if len(parts) < 4:
            raise CharacterConfigError(f"语气参考表第 {line_no} 行格式错误，应为：音频路径|语言|参考文本|情绪")
        audio_path = package_dir / parts[0]
        if not audio_path.exists():
            raise CharacterConfigError(f"参考音频不存在：{audio_path}")
        emotion = parts[3]
        references[emotion] = ToneReference(
            emotion=emotion,
            audio_path=audio_path,
            text=parts[2],
            lang=parts[1].lower() or ref_lang,
        )
    if not references:
        raise CharacterConfigError(f"语气参考表为空：{refs_path}")

    return CharacterVoice(
        gpt_model_path=_optional_file(package_dir, voice_data.get("gpt_model")),
        sovits_model_path=_optional_file(package_dir, voice_data.get("sovits_model")),
        references=references,
        ref_lang=ref_lang,
        text_lang=text_lang,
    )


def _load_theme(theme_data: Any) -> ThemeColors:
    if not isinstance(theme_data, dict):
        return ThemeColors()
    defaults = ThemeColors()
    kwargs = {
        name: str(theme_data[name]).strip()
        for name in ThemeColors.__dataclass_fields__
        if isinstance(theme_data.get(name), str) and theme_data[name].strip()
    }
    return ThemeColors(**{**defaults.__dict__, **kwargs})


def _optional_file(package_dir: Path, value: Any) -> Path | None:
    """清单里写了路径但文件还没装（例如未解压语音包）时返回 None，不阻断启动。"""
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(value.strip())
    if not path.is_absolute():
        path = package_dir / path
    if not path.exists():
        return None
    return path


def _required_text(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise CharacterConfigError(f"角色清单缺少文本字段：{key}")
    return value.strip()


def _optional_text(data: dict[str, Any], key: str, default: str) -> str:
    value = data.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return default
