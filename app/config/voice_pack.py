from __future__ import annotations

from pathlib import Path


def voice_pack_ready(base_dir: Path) -> bool:
    """语音包是否已解压到桌宠目录：GPT-SoVITS 可运行 + 角色声线权重齐全。"""
    api = base_dir / "GPT-SoVITS" / "api_v2.py"
    python_exe = base_dir / "GPT-SoVITS" / "runtime" / "python.exe"
    models = base_dir / "character" / "voice" / "models"
    has_weights = any(models.glob("*.ckpt")) and any(models.glob("*.pth"))
    return api.is_file() and python_exe.is_file() and has_weights


def apply_voice_pack_paths(tts_enabled: bool = True) -> dict[str, object]:
    """返回写入 TTSSettings 的相对路径字段（相对桌宠根目录）。"""
    return {
        "enabled": tts_enabled,
        "api_url": "http://127.0.0.1:9880/tts",
        "work_dir": "GPT-SoVITS",
        "python_path": "GPT-SoVITS/runtime/python.exe",
    }


def voice_pack_status(base_dir: Path) -> str:
    """设置页显示的一行检测结果。"""
    parts: list[str] = []
    if (base_dir / "GPT-SoVITS" / "api_v2.py").is_file():
        parts.append("已找到 GPT-SoVITS")
    else:
        parts.append("未找到 GPT-SoVITS（请解压语音包）")
    models = base_dir / "character" / "voice" / "models"
    if any(models.glob("*.ckpt")) and any(models.glob("*.pth")):
        parts.append("声线权重齐全")
    else:
        parts.append("缺少声线权重 .ckpt/.pth")
    return "；".join(parts)
