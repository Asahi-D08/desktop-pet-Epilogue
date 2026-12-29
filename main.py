from __future__ import annotations

import sys
import time
import traceback
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.config.character import CharacterConfigError, load_character
from app.config.settings import SettingsService
from app.config.voice_pack import apply_voice_pack_paths, voice_pack_ready
from app.ui.live2d.widget import configure_live2d_surface_format
from app.ui.pet_window import PetWindow
from app.ui.settings_dialog import SettingsDialog
from app.ui.theme import build_stylesheet


BASE_DIR = Path(__file__).resolve().parent
CHARACTER_DIR = BASE_DIR / "character"
LOG_DIR = BASE_DIR / "data" / "logs"
VOICE_OFFER_MARKER = BASE_DIR / "data" / "config" / "voice_offer.done"


def _setup_crash_logging() -> None:
    """用 pythonw.exe（无控制台）启动时 stdout/stderr 是 None，报错会无声消失；写到日志里。"""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / "app.log"
    if sys.stderr is None or sys.stdout is None:
        handle = log_path.open("a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = handle
        if sys.stderr is None:
            sys.stderr = handle

    def excepthook(exc_type, exc, tb) -> None:  # type: ignore[no-untyped-def]
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未捕获异常\n{text}")
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "桌宠出错了", f"{exc_type.__name__}: {exc}\n\n详细信息见 {log_path}")

    sys.excepthook = excepthook


def _maybe_offer_voice(settings_service: SettingsService, settings):  # type: ignore[no-untyped-def]
    """解压了语音包但还没开语音时，询问一次是否开启。"""
    if not voice_pack_ready(BASE_DIR):
        return settings
    if settings.tts.enabled:
        return settings
    if VOICE_OFFER_MARKER.exists():
        return settings
    answer = QMessageBox.question(
        None,
        "发现语音包",
        "检测到本目录已安装「语音包」（GPT-SoVITS + 真红声线）。\n\n"
        "是否开启日语语音朗读？\n"
        "（第一次说话前加载模型大约要 30–90 秒；之后可在设置或托盘菜单随时关闭。）",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    VOICE_OFFER_MARKER.parent.mkdir(parents=True, exist_ok=True)
    VOICE_OFFER_MARKER.write_text("asked\n", encoding="utf-8")
    if answer != QMessageBox.StandardButton.Yes:
        return settings
    from dataclasses import replace

    tts = replace(settings.tts, **apply_voice_pack_paths(True))
    return settings_service.save_tts(tts)


def main() -> int:
    _setup_crash_logging()
    configure_live2d_surface_format()
    app = QApplication(sys.argv)
    app.setApplicationName("Shinku Desktop Pet")
    app.setQuitOnLastWindowClosed(False)

    try:
        profile = load_character(CHARACTER_DIR)
    except CharacterConfigError as exc:
        QMessageBox.critical(None, "角色包加载失败", str(exc))
        return 1

    app.setStyleSheet(build_stylesheet(profile.theme))
    settings_service = SettingsService(BASE_DIR)
    settings = settings_service.load()

    # 开屏：没有可用的 API 配置就先让用户填。
    if not settings.llm.is_configured:
        # 若已解压语音包，首次设置页默认勾选语音并填好相对路径。
        if voice_pack_ready(BASE_DIR) and not settings.tts.enabled:
            from dataclasses import replace

            settings = replace(settings, tts=replace(settings.tts, **apply_voice_pack_paths(True)))
        dialog = SettingsDialog(settings, profile, first_run=True, base_dir=BASE_DIR)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.result_settings is None:
            return 0
        settings = dialog.result_settings
        settings_service.save(settings)
        VOICE_OFFER_MARKER.parent.mkdir(parents=True, exist_ok=True)
        VOICE_OFFER_MARKER.write_text("asked\n", encoding="utf-8")
    else:
        settings = _maybe_offer_voice(settings_service, settings)

    window = PetWindow(BASE_DIR, settings_service, settings, profile)
    app.aboutToQuit.connect(window.quit_app)
    window.show()
    QTimer.singleShot(400, window.greet)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
