#!/usr/bin/env python3
"""组装 Windows 便携包（拆成三个可选组件）。

产物（均在 build/ 下）：
  ShinkuPet-core.zip        桌宠本体（必装）~600MB–1GB
  ShinkuPet-voice.zip       语音包 GPT-SoVITS + 声线权重 ~9–10GB
  ShinkuPet-chat-local.zip  本地聊天安装脚本（Ollama 按需下载模型）

用法：
  python scripts/build_windows_bundle.py              # 打三个包
  python scripts/build_windows_bundle.py --target core
  python scripts/build_windows_bundle.py --target voice --no-zip
  python scripts/build_windows_bundle.py --target chat

详细用户教程：docs/Windows安装教程.md
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
BUILD_DIR = PROJECT_ROOT / "build"
DOWNLOAD_DIR = BUILD_DIR / "downloads"
PACK_CHAT_LOCAL = PROJECT_ROOT / "pack" / "chat-local"
TUTORIAL = PROJECT_ROOT / "docs" / "Windows安装教程.md"

CORE_DIR = BUILD_DIR / "ShinkuPet-core"
VOICE_DIR = BUILD_DIR / "ShinkuPet-voice"
CHAT_DIR = BUILD_DIR / "ShinkuPet-chat-local"

PYTHON_VERSION = "3.12.10"
PYTHON_TAG = "312"
PYTHON_EMBED_URL = f"https://www.python.org/ftp/python/{PYTHON_VERSION}/python-{PYTHON_VERSION}-embed-amd64.zip"

PINNED_REQUIREMENTS = (
    "PySide6==6.11.1",
    "openai==2.41.0",
    "httpx==0.28.1",
    "PyYAML==6.0.3",
    "pillow==11.3.0",
)

SOVITS_PACKAGE_NAME = "GPT-SoVITS-v2pro-20250604.7z"
SOVITS_URLS = (
    f"https://www.modelscope.cn/models/FlowerCry/gpt-sovits-7z-pacakges/resolve/master/{SOVITS_PACKAGE_NAME}",
    f"https://hf-mirror.com/lj1995/GPT-SoVITS-windows-package/resolve/main/{SOVITS_PACKAGE_NAME}?download=true",
    f"https://huggingface.co/lj1995/GPT-SoVITS-windows-package/resolve/main/{SOVITS_PACKAGE_NAME}?download=true",
)

PROJECT_EXCLUDES = {
    ".git",
    ".gitignore",
    ".venv",
    "venv",
    "build",
    "data",
    "docs",
    "scripts",
    "pack",
    "__pycache__",
    ".DS_Store",
    ".idea",
    ".vscode",
}


def log(message: str) -> None:
    print(f"[bundle] {message}", flush=True)


def run(command: list[str], **kwargs) -> None:
    log("$ " + " ".join(command))
    subprocess.run(command, check=True, **kwargs)


def require_tool(name: str, hint: str) -> str:
    path = shutil.which(name)
    if not path:
        sys.exit(f"缺少 {name}：{hint}")
    return path


def download(url_candidates: tuple[str, ...] | str, target: Path) -> None:
    if target.exists() and target.stat().st_size > 0 and not target.with_suffix(target.suffix + ".part").exists():
        log(f"已存在，跳过下载：{target.name}")
        return
    urls = (url_candidates,) if isinstance(url_candidates, str) else url_candidates
    part = target.with_suffix(target.suffix + ".part")
    for url in urls:
        try:
            run(["curl", "-L", "-C", "-", "--retry", "5", "--retry-delay", "5", "--fail", "-o", str(part), url])
            part.rename(target)
            return
        except subprocess.CalledProcessError as exc:
            log(f"下载失败（{exc.returncode}）：{url}")
    sys.exit(f"所有地址都下载失败：{target.name}")


def prepare_python_runtime(runtime_dir: Path) -> Path:
    embed_zip = DOWNLOAD_DIR / f"python-{PYTHON_VERSION}-embed-amd64.zip"
    download(PYTHON_EMBED_URL, embed_zip)
    if not (runtime_dir / "python.exe").exists():
        runtime_dir.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(embed_zip) as archive:
            archive.extractall(runtime_dir)
        log(f"嵌入式 Python → {runtime_dir}")
    pth = runtime_dir / f"python{PYTHON_TAG}._pth"
    pth.write_text(
        "\n".join(
            [
                f"python{PYTHON_TAG}.zip",
                ".",
                r"Lib\site-packages",
                r"..\..",
                "",
                "import site",
                "",
            ]
        ),
        encoding="utf-8",
    )
    site_packages = runtime_dir / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    return site_packages


def install_wheels(site_packages: Path) -> None:
    wheel_dir = DOWNLOAD_DIR / "wheels"
    wheel_dir.mkdir(parents=True, exist_ok=True)
    if not any(wheel_dir.glob("*.whl")):
        run(
            [
                sys.executable,
                "-m",
                "pip",
                "download",
                "--quiet",
                "--dest",
                str(wheel_dir),
                "--platform",
                "win_amd64",
                "--only-binary=:all:",
                "--python-version",
                PYTHON_TAG,
                "--implementation",
                "cp",
                *PINNED_REQUIREMENTS,
            ]
        )
    wheels = sorted(wheel_dir.glob("*.whl"))
    marker = site_packages / ".wheels-installed.txt"
    wanted = "\n".join(w.name for w in wheels)
    if marker.exists() and marker.read_text(encoding="utf-8") == wanted:
        return
    for wheel in wheels:
        _unpack_wheel(wheel, site_packages)
    marker.write_text(wanted, encoding="utf-8")
    log(f"解包 {len(wheels)} 个 Windows 轮子")


def _unpack_wheel(wheel: Path, site_packages: Path) -> None:
    with zipfile.ZipFile(wheel) as archive:
        for member in archive.infolist():
            name = member.filename
            if name.endswith("/"):
                continue
            parts = name.split("/")
            if len(parts) > 1 and parts[0].endswith(".data"):
                if len(parts) > 2 and parts[1] in ("purelib", "platlib"):
                    name = "/".join(parts[2:])
                else:
                    continue
            target = site_packages / Path(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(member) as source, target.open("wb") as handle:
                shutil.copyfileobj(source, handle)


def extract_gpt_sovits() -> Path:
    """解压整合包到 staging，返回含 api_v2.py 的根目录。"""
    require_tool("7zz", "brew install sevenzip")
    archive = DOWNLOAD_DIR / SOVITS_PACKAGE_NAME
    download(SOVITS_URLS, archive)
    staging = BUILD_DIR / "sovits-staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    run(["7zz", "x", "-y", f"-o{staging}", str(archive)])
    candidates = [p for p in staging.rglob("api_v2.py") if p.is_file()]
    if not candidates:
        sys.exit("整合包里找不到 api_v2.py")
    return min(candidates, key=lambda p: len(p.parts)).parent


def copy_project(bundle_dir: Path, *, include_voice_weights: bool) -> None:
    def _ignore(directory: str, names: list[str]) -> list[str]:
        ignored = [n for n in names if n in ("__pycache__", ".DS_Store") or n.endswith(".pyc")]
        if not include_voice_weights and Path(directory).name == "models":
            ignored.extend(n for n in names if n.endswith((".ckpt", ".pth")))
        return ignored

    for item in PROJECT_ROOT.iterdir():
        if item.name in PROJECT_EXCLUDES or item.name.startswith("."):
            continue
        target = bundle_dir / item.name
        if item.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(item, target, ignore=_ignore)
        else:
            shutil.copy2(item, target)

    if include_voice_weights:
        weights = list((bundle_dir / "character" / "voice" / "models").glob("*"))
        if not any(w.suffix in (".ckpt", ".pth") for w in weights):
            sys.exit("缺少声线权重，请先放入 character/voice/models/")
    else:
        models_dir = bundle_dir / "character" / "voice" / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        readme = models_dir / "请解压语音包到此目录.txt"
        readme.write_text(
            "请将 ShinkuPet-voice.zip 解压到桌宠根目录（与 main.py 同级）。\n"
            "解压后这里会出现 .ckpt 和 .pth 文件，并出现 GPT-SoVITS 文件夹。\n"
            "详见 docs\\Windows安装教程.md 第五节。\n",
            encoding="utf-8-sig",
        )
    log("项目文件复制完成")


def write_core_launchers(bundle_dir: Path) -> None:
    (bundle_dir / "启动桌宠.bat").write_bytes(
        "\r\n".join(
            ["@echo off", 'cd /d "%~dp0"', 'start "" "%~dp0runtime\\python\\pythonw.exe" "%~dp0main.py"', ""]
        ).encode("ascii")
    )
    (bundle_dir / "启动桌宠-调试.bat").write_bytes(
        "\r\n".join(
            [
                "@echo off",
                'cd /d "%~dp0"',
                '"%~dp0runtime\\python\\python.exe" -X faulthandler "%~dp0main.py"',
                "pause",
                "",
            ]
        ).encode("ascii")
    )


def write_core_presets(bundle_dir: Path) -> None:
    config_dir = bundle_dir / "data" / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    for stale in ("chat_history", "logs"):
        shutil.rmtree(bundle_dir / "data" / stale, ignore_errors=True)
    (config_dir / "api.yaml").unlink(missing_ok=True)
    (config_dir / "system.yaml").write_text(
        "\n".join(
            [
                "ui:",
                "  portrait_size: 320",
                "  history_context_turns: 12",
                "  typing_interval_ms: 30",
                "  chat_panel_open: false",
                "proactive:",
                "  enabled: true",
                "  interval_seconds: 90",
                "  reset_on_message: true",
                "  cooldown_seconds: 120",
                "  max_image_width: 1280",
                "  jpeg_quality: 70",
                "  hide_own_windows: true",
                "",
            ]
        ),
        encoding="utf-8",
    )
    (config_dir / "defaults.yaml").write_text(
        "\n".join(
            [
                "tts:",
                "  enabled: false",
                "  api_url: http://127.0.0.1:9880/tts",
                "  work_dir: GPT-SoVITS",
                "  python_path: GPT-SoVITS/runtime/python.exe",
                "  tts_config_path: ''",
                "  timeout_seconds: 120",
                "  volume: 80",
                "",
            ]
        ),
        encoding="utf-8",
    )


def write_core_readme(bundle_dir: Path) -> None:
    short = "\n".join(
        [
            "真红桌宠 · 桌宠本体（ShinkuPet-core）",
            "",
            "【必装】这是三个包里的第一个。",
            "",
            "1. 解压到不含中文、不含空格的路径，例如 D:\\ShinkuPet",
            "2. 双击「启动桌宠.bat」",
            "3. 首次配置聊天 API（外部 OpenAI/中转站，或先装「本地聊天包」用 Ollama）",
            "",
            "【可选组件】",
            "· ShinkuPet-voice.zip      → 日语语音，解压到本目录",
            "· ShinkuPet-chat-local.zip → 本地 Ollama 聊天，任意位置解压后运行安装脚本",
            "",
            "完整图文教程：docs\\Windows安装教程.md",
            "出问题用：启动桌宠-调试.bat",
            "",
        ]
    )
    (bundle_dir / "使用说明.txt").write_text(short, encoding="utf-8-sig")
    if TUTORIAL.is_file():
        dest = bundle_dir / "docs"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy2(TUTORIAL, dest / TUTORIAL.name)


def verify_core(bundle_dir: Path) -> None:
    checks = [
        "启动桌宠.bat",
        "main.py",
        "app/ui/pet_window.py",
        "character/character.json",
        "docs/Windows安装教程.md",
        f"runtime/python/python{PYTHON_TAG}._pth",
        "runtime/python/Lib/site-packages/PySide6/__init__.py",
        "data/config/defaults.yaml",
    ]
    missing = [c for c in checks if not (bundle_dir / c).exists()]
    if missing:
        sys.exit("本体校验失败：\n  " + "\n  ".join(missing))
    weights = list((bundle_dir / "character" / "voice" / "models").glob("*.ckpt"))
    if not weights:
        sys.exit("本体包应包含声线权重 .ckpt，但未找到")
    log(f"本体已含声线权重：{[p.name for p in weights]}")


def build_core(*, clean: bool) -> Path:
    if clean and CORE_DIR.exists():
        shutil.rmtree(CORE_DIR)
    CORE_DIR.mkdir(parents=True, exist_ok=True)
    install_wheels(prepare_python_runtime(CORE_DIR / "runtime" / "python"))
    # 声线权重随本体一起发：用户不必先装语音包也能备好真红音色；
    # 要真正出声仍需解压 ShinkuPet-voice.zip（GPT-SoVITS runtime）。
    copy_project(CORE_DIR, include_voice_weights=True)
    write_core_presets(CORE_DIR)
    write_core_launchers(CORE_DIR)
    write_core_readme(CORE_DIR)
    verify_core(CORE_DIR)
    log(f"本体目录：{CORE_DIR}（{human_size(CORE_DIR)}）")
    return CORE_DIR


# 真红用 v2ProPlus 推理：只保留这些预训练资源；其余版本/训练工具全部剔除。
VOICE_PRETRAINED_KEEP = {
    "chinese-roberta-wwm-ext-large",
    "chinese-hubert-base",
    "s1v3.ckpt",
    "v2Pro",
    "sv",
    "fast_langdetect",
}
VOICE_V2PRO_KEEP = {
    "s2Gv2ProPlus.pth",  # 默认底座；桌宠启动后会切到真红权重
}
VOICE_TOOLS_KEEP = {
    "__init__.py",
    "i18n",
    "audio_sr.py",  # TTS.py 会 import；不启超分时不会加载权重
    "my_utils.py",
    "assets.py",
}
VOICE_ROOT_DROP = {
    "webui.py",
    "go-webui.bat",
    "go-webui.ps1",
    "install.ps1",
    "install.sh",
    "api.py",
    "batch_inference.py",
    "TEMP",
    "output",
    "logs",
}


def trim_gpt_sovits_for_inference(sovits_dir: Path) -> None:
    """从官方整合包里删掉训练工具、其它版本权重，只留真红 v2ProPlus 推理所需。"""
    pretrained = sovits_dir / "GPT_SoVITS" / "pretrained_models"
    if pretrained.is_dir():
        for child in list(pretrained.iterdir()):
            if child.name not in VOICE_PRETRAINED_KEEP:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
                log(f"剔除 pretrained：{child.name}")
        v2pro = pretrained / "v2Pro"
        if v2pro.is_dir():
            for child in list(v2pro.iterdir()):
                if child.name not in VOICE_V2PRO_KEEP:
                    child.unlink(missing_ok=True)
                    log(f"剔除 v2Pro 多余权重：{child.name}")

    tools = sovits_dir / "tools"
    if tools.is_dir():
        for child in list(tools.iterdir()):
            if child.name not in VOICE_TOOLS_KEEP:
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink(missing_ok=True)
                log(f"剔除 tools：{child.name}")

    for name in VOICE_ROOT_DROP:
        path = sovits_dir / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()

    # 空的训练输出目录
    for pattern in ("GPT_weights*", "SoVITS_weights*"):
        for path in sovits_dir.glob(pattern):
            if path.is_dir():
                shutil.rmtree(path)

    # 训练脚本体积小，但用户不需要；一并删掉减少干扰
    code_root = sovits_dir / "GPT_SoVITS"
    for name in (
        "prepare_datasets",
        "s1_train.py",
        "s2_train.py",
        "s2_train_v3.py",
        "s2_train_v3_lora.py",
        "inference_gui.py",
        "inference_webui.py",
        "inference_webui_fast.py",
        "export_torch_script.py",
        "export_torch_script_v3.py",
        "export_torch_script_v3v4.py",
        "onnx_export.py",
        "download.py",
    ):
        path = code_root / name
        if path.is_dir():
            shutil.rmtree(path)
        elif path.is_file():
            path.unlink()

    must = [
        sovits_dir / "api_v2.py",
        sovits_dir / "runtime" / "python.exe",
        pretrained / "s1v3.ckpt",
        pretrained / "chinese-roberta-wwm-ext-large",
        pretrained / "chinese-hubert-base",
        pretrained / "v2Pro" / "s2Gv2ProPlus.pth",
        pretrained / "sv",
        pretrained / "fast_langdetect",
        tools / "i18n",
    ]
    missing = [str(p.relative_to(sovits_dir)) for p in must if not p.exists()]
    if missing:
        sys.exit("精简后语音包缺关键文件：\n  " + "\n  ".join(missing))
    log(f"精简完成：{sovits_dir}（{human_size(sovits_dir)}）")


def build_voice(*, clean: bool) -> Path:
    if clean and VOICE_DIR.exists():
        shutil.rmtree(VOICE_DIR)
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    dest_sovits = VOICE_DIR / "GPT-SoVITS"
    # 已有未精简目录时可直接精简；否则从 7z 解压
    if dest_sovits.is_dir() and (dest_sovits / "api_v2.py").is_file() and not clean:
        log("复用已有 GPT-SoVITS 目录并精简")
    else:
        if dest_sovits.exists():
            shutil.rmtree(dest_sovits)
        sovits_root = extract_gpt_sovits()
        shutil.copytree(sovits_root, dest_sovits)
        shutil.rmtree(BUILD_DIR / "sovits-staging", ignore_errors=True)
    trim_gpt_sovits_for_inference(dest_sovits)

    models_src = PROJECT_ROOT / "character" / "voice" / "models"
    models_dest = VOICE_DIR / "character" / "voice" / "models"
    models_dest.mkdir(parents=True, exist_ok=True)
    for pattern in ("*.ckpt", "*.pth"):
        for f in models_src.glob(pattern):
            shutil.copy2(f, models_dest / f.name)
    if not any(models_dest.glob("*.ckpt")):
        sys.exit("character/voice/models 缺少 .ckpt")
    (VOICE_DIR / "使用说明.txt").write_text(
        "\n".join(
            [
                "真红桌宠 · 语音包（精简推理版）",
                "",
                "【可选】不装也能纯文字聊天。",
                "本包已剔除训练工具和其它版本预训练权重，只保留真红日语朗读所需。",
                "",
                "1. 先安装并解压「桌宠本体」到例如 D:\\ShinkuPet",
                "2. 把本 zip 全部内容解压到同一文件夹 D:\\ShinkuPet（覆盖/合并即可）",
                "3. 确认出现：",
                "   · D:\\ShinkuPet\\GPT-SoVITS\\api_v2.py",
                "   · D:\\ShinkuPet\\character\\voice\\models\\*.ckpt 和 *.pth",
                "4. 重启桌宠，按提示开启语音，或在 设置→语音 里勾选",
                "",
                "详见 docs\\Windows安装教程.md 第五节",
                "",
            ]
        ),
        encoding="utf-8-sig",
    )
    log(f"语音包目录：{VOICE_DIR}（{human_size(VOICE_DIR)}）")
    return VOICE_DIR


def build_chat_local(*, clean: bool) -> Path:
    if clean and CHAT_DIR.exists():
        shutil.rmtree(CHAT_DIR)
    CHAT_DIR.mkdir(parents=True, exist_ok=True)
    if not PACK_CHAT_LOCAL.is_dir():
        sys.exit(f"缺少 {PACK_CHAT_LOCAL}")
    for item in PACK_CHAT_LOCAL.iterdir():
        dest = CHAT_DIR / item.name
        if item.is_dir():
            shutil.copytree(item, dest)
        else:
            shutil.copy2(item, dest)
    if TUTORIAL.is_file():
        shutil.copy2(TUTORIAL, CHAT_DIR / "Windows安装教程.md")
    log(f"本地聊天包目录：{CHAT_DIR}（{human_size(CHAT_DIR)}）")
    return CHAT_DIR


def make_zip(source_dir: Path, zip_name: str) -> Path:
    require_tool("7zz", "brew install sevenzip")
    zip_path = BUILD_DIR / zip_name
    zip_path.unlink(missing_ok=True)
    run(["7zz", "a", "-tzip", "-mx=1", "-mcu=on", str(zip_path), source_dir.name], cwd=str(BUILD_DIR))
    log(f"已打包：{zip_path}（{human_size(zip_path)}）")
    return zip_path


def human_size(path: Path) -> str:
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.is_dir() else path.stat().st_size
    for unit in ("B", "KB", "MB", "GB"):
        if total < 1024:
            return f"{total:.1f} {unit}"
        total /= 1024
    return f"{total:.1f} TB"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--target",
        choices=("all", "core", "voice", "chat"),
        default="all",
        help="打哪个包（默认 all）",
    )
    parser.add_argument("--no-zip", action="store_true", help="只组装目录，不打 zip")
    parser.add_argument("--clean", action="store_true", help="组装前删除对应 build 子目录")
    args = parser.parse_args()

    require_tool("curl", "系统需要 curl")
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    BUILD_DIR.mkdir(parents=True, exist_ok=True)

    targets = ("core", "voice", "chat") if args.target == "all" else (args.target,)
    zip_map = {
        "core": ("ShinkuPet-core", build_core),
        "voice": ("ShinkuPet-voice", build_voice),
        "chat": ("ShinkuPet-chat-local", build_chat_local),
    }

    for key in targets:
        name, builder = zip_map[key]
        directory = builder(clean=args.clean)
        if not args.no_zip:
            make_zip(directory, f"{name}.zip")

    log("全部完成。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
