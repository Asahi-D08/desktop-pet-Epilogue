from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QThread, Signal, Slot
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.config.character import CharacterProfile
from app.config.settings import AppSettings, LLMSettings, TTSSettings
from app.llm.client import LLMError, OpenAICompatibleClient
from app.voice.gpt_sovits import detect_gpt_sovits_python, detect_gpt_sovits_work_dir


def _form_layout(parent: QWidget | None) -> QFormLayout:
    form = QFormLayout(parent) if parent is not None else QFormLayout()
    form.setSpacing(10)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
    form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
    return form


class _BackgroundCall(QObject):
    """在 QThread 里跑一个可能阻塞的网络调用（测试连接 / 拉模型列表）。"""

    finished = Signal(bool, object)  # ok, result-or-error-message

    def __init__(self, func: Callable[[], object]) -> None:
        super().__init__()
        self._func = func

    @Slot()
    def run(self) -> None:
        try:
            self.finished.emit(True, self._func())
        except LLMError as exc:
            self.finished.emit(False, str(exc))
        except Exception as exc:  # noqa: BLE001
            self.finished.emit(False, str(exc))


class SettingsDialog(QDialog):
    """首次启动的开屏配置 + 之后的设置页共用同一个对话框。"""

    def __init__(
        self,
        settings: AppSettings,
        profile: CharacterProfile | None,
        *,
        first_run: bool = False,
        base_dir: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.settings = settings
        self.profile = profile
        self.first_run = first_run
        self.base_dir = base_dir or Path(".")
        self.result_settings: AppSettings | None = None
        self._tester_thread: QThread | None = None
        self._bg_worker: _BackgroundCall | None = None

        title = "欢迎 · 先填一下 API" if first_run else "设置"
        self.setWindowTitle(title)
        self.setMinimumWidth(560)
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        if first_run:
            name = profile.display_name if profile else "桌宠"
            intro = QLabel(
                f"{name} 需要一个「AI 大脑」才能说话。\n"
                "请填写任意 OpenAI 兼容接口的地址、API Key 和模型名，保存后即可开始聊天。\n"
                "语音功能可以现在配置，也可以之后在设置里随时开启或关闭。"
            )
            intro.setWordWrap(True)
            intro.setObjectName("Hint")
            layout.addWidget(intro)

        self.tabs = QTabWidget(self)
        self.tabs.addTab(self._build_llm_tab(), "对话 API")
        self.tabs.addTab(self._build_voice_tab(), "语音（本地 GPT-SoVITS）")
        self.tabs.addTab(self._build_proactive_tab(), "主动搭话")
        self.tabs.addTab(self._build_ui_tab(), "外观")
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(self)
        self.save_button = buttons.addButton("开始聊天" if first_run else "保存", QDialogButtonBox.ButtonRole.AcceptRole)
        cancel = buttons.addButton("退出" if first_run else "取消", QDialogButtonBox.ButtonRole.RejectRole)
        cancel.setObjectName("Secondary")
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # ---- tabs ----

    def _build_llm_tab(self) -> QWidget:
        widget = QWidget(self)
        form = _form_layout(widget)
        llm = self.settings.llm

        self.base_url_edit = QLineEdit(llm.base_url, widget)
        self.base_url_edit.setPlaceholderText("https://api.openai.com/v1")
        self.api_key_edit = QLineEdit(llm.api_key, widget)
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("sk-...")
        self.model_combo = QComboBox(widget)
        self.model_combo.setEditable(True)
        self.model_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.model_combo.lineEdit().setPlaceholderText("先填地址和 Key，再点右边获取；也可以直接手输模型名")
        if llm.model:
            self.model_combo.addItem(llm.model)
            self.model_combo.setCurrentText(llm.model)
        self.fetch_models_button = QPushButton("获取模型列表", widget)
        self.fetch_models_button.setObjectName("Secondary")
        self.fetch_models_button.clicked.connect(self._fetch_models)
        model_row = QHBoxLayout()
        model_row.addWidget(self.model_combo, 1)
        model_row.addWidget(self.fetch_models_button)
        self.timeout_spin = QSpinBox(widget)
        self.timeout_spin.setRange(10, 600)
        self.timeout_spin.setValue(llm.timeout_seconds)
        self.timeout_spin.setSuffix(" 秒")

        show_key = QCheckBox("显示 Key", widget)
        show_key.toggled.connect(
            lambda checked: self.api_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password
            )
        )
        key_row = QHBoxLayout()
        key_row.addWidget(self.api_key_edit, 1)
        key_row.addWidget(show_key)

        form.addRow("API 地址", self.base_url_edit)
        form.addRow("API Key", key_row)
        form.addRow("模型", model_row)
        form.addRow("超时", self.timeout_spin)

        test_row = QHBoxLayout()
        self.test_button = QPushButton("测试连接", widget)
        self.test_button.setObjectName("Secondary")
        self.test_button.clicked.connect(self._test_connection)
        self.test_status = QLabel("", widget)
        self.test_status.setObjectName("Status")
        self.test_status.setWordWrap(True)
        test_row.addWidget(self.test_button)
        test_row.addWidget(self.test_status, 1)
        form.addRow("", test_row)
        return widget

    def _build_voice_tab(self) -> QWidget:
        widget = QWidget(self)
        outer = QVBoxLayout(widget)
        tts = self.settings.tts
        has_voice = self.profile is not None and self.profile.voice is not None

        self.voice_enabled_check = QCheckBox("开启语音（日语朗读，不影响文字聊天）", widget)
        self.voice_enabled_check.setChecked(tts.enabled and has_voice)
        self.voice_enabled_check.setEnabled(has_voice)
        outer.addWidget(self.voice_enabled_check)
        if not has_voice:
            warn = QLabel("当前角色包没有配置语音资源（character.json 的 voice 字段），无法开启语音。", widget)
            warn.setObjectName("Hint")
            warn.setWordWrap(True)
            outer.addWidget(warn)

        hint = QLabel(
            "语音是可选组件。请先把「语音包」解压到桌宠目录（与 main.py 同级），"
            "出现 GPT-SoVITS/ 和 character/voice/models/ 里的 .ckpt/.pth 后再开启。\n"
            "便携包路径一般填：GPT-SoVITS 与 GPT-SoVITS/runtime/python.exe（相对路径即可）。",
            widget,
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        from app.config.voice_pack import voice_pack_ready, voice_pack_status

        pack_label = QLabel(f"语音包检测：{voice_pack_status(self.base_dir)}", widget)
        pack_label.setObjectName("Hint")
        pack_label.setWordWrap(True)
        outer.addWidget(pack_label)
        if voice_pack_ready(self.base_dir) and not tts.work_dir.strip():
            # 设置页打开时若已有语音包、路径还空，自动填相对路径方便勾选。
            work_dir = "GPT-SoVITS"
            python_path = "GPT-SoVITS/runtime/python.exe"
        else:
            work_dir = tts.work_dir or detect_gpt_sovits_work_dir()
            python_path = tts.python_path or detect_gpt_sovits_python(work_dir)

        form = _form_layout(None)
        self.api_url_edit = QLineEdit(tts.api_url, widget)
        self.work_dir_edit = QLineEdit(work_dir, widget)
        self.work_dir_edit.setPlaceholderText("GPT-SoVITS（包含 api_v2.py）")
        self.python_path_edit = QLineEdit(python_path, widget)
        self.python_path_edit.setPlaceholderText("GPT-SoVITS/runtime/python.exe")
        self.tts_config_edit = QLineEdit(tts.tts_config_path, widget)
        self.tts_config_edit.setPlaceholderText("可选：GPT_SoVITS/configs/tts_infer.yaml")
        self.tts_timeout_spin = QSpinBox(widget)
        self.tts_timeout_spin.setRange(10, 600)
        self.tts_timeout_spin.setValue(tts.timeout_seconds)
        self.tts_timeout_spin.setSuffix(" 秒")

        self.volume_slider = QSlider(Qt.Orientation.Horizontal, widget)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(tts.volume)
        self.volume_label = QLabel(f"{tts.volume}%", widget)
        self.volume_slider.valueChanged.connect(lambda value: self.volume_label.setText(f"{value}%"))
        volume_row = QHBoxLayout()
        volume_row.addWidget(self.volume_slider, 1)
        volume_row.addWidget(self.volume_label)

        form.addRow("服务地址", self.api_url_edit)
        form.addRow("GPT-SoVITS 目录", self._with_browse(self.work_dir_edit, directory=True))
        form.addRow("Python 解释器", self._with_browse(self.python_path_edit, directory=False))
        form.addRow("推理配置", self._with_browse(self.tts_config_edit, directory=False))
        form.addRow("合成超时", self.tts_timeout_spin)
        form.addRow("音量", volume_row)
        outer.addLayout(form)

        if self.profile is not None and self.profile.voice is not None:
            voice = self.profile.voice
            info = QLabel(
                f"角色声线：{voice.gpt_model_path.name if voice.gpt_model_path else '未配置'} / "
                f"{voice.sovits_model_path.name if voice.sovits_model_path else '未配置'}\n"
                f"情绪参考音频：{'、'.join(voice.references)}",
                widget,
            )
            info.setObjectName("Hint")
            info.setWordWrap(True)
            outer.addWidget(info)
        outer.addStretch(1)
        return widget

    def _build_proactive_tab(self) -> QWidget:
        widget = QWidget(self)
        outer = QVBoxLayout(widget)
        proactive = self.settings.proactive

        self.proactive_enabled_check = QCheckBox("定时看一眼屏幕，根据画面内容主动搭话", widget)
        self.proactive_enabled_check.setChecked(proactive.enabled)
        outer.addWidget(self.proactive_enabled_check)

        hint = QLabel(
            "每隔一段时间截一张全屏图（截图前会先隐藏桌宠自己的窗口）发给模型，由她决定要不要开口；"
            "画面没变化、你正在私密聊天或刚聊过时会保持安静。\n"
            "需要「对话 API」里的模型支持图片输入（例如 gpt-4o / gemini-2.5-flash / qwen2.5-vl 等）。"
            "macOS 首次使用会请求「屏幕录制」权限；截图只发给你配置的 API，不会保存到本地。",
            widget,
        )
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        outer.addWidget(hint)

        form = _form_layout(None)
        self.proactive_interval_spin = QSpinBox(widget)
        self.proactive_interval_spin.setRange(30, 1800)
        self.proactive_interval_spin.setSingleStep(15)
        self.proactive_interval_spin.setValue(proactive.interval_seconds)
        self.proactive_interval_spin.setSuffix(" 秒")
        self.proactive_interval_hint = QLabel(widget)
        self.proactive_interval_hint.setObjectName("Hint")
        self.proactive_interval_spin.valueChanged.connect(self._update_interval_hint)
        self._update_interval_hint(proactive.interval_seconds)
        interval_row = QHBoxLayout()
        interval_row.addWidget(self.proactive_interval_spin, 1)
        interval_row.addWidget(self.proactive_interval_hint)

        self.proactive_reset_check = QCheckBox("我每发一条消息，就重新开始计时", widget)
        self.proactive_reset_check.setChecked(proactive.reset_on_message)
        self.proactive_reset_check.setToolTip(
            "勾选：聊天时她不会插话，等你停下来一个完整间隔后才看屏幕。\n"
            "不勾选：倒计时不受聊天影响，到点就看一次（仍会避开正在回复、正在输入的时刻）。"
        )

        self.proactive_cooldown_spin = QSpinBox(widget)
        self.proactive_cooldown_spin.setRange(0, 1800)
        self.proactive_cooldown_spin.setSingleStep(30)
        self.proactive_cooldown_spin.setValue(proactive.cooldown_seconds)
        self.proactive_cooldown_spin.setSuffix(" 秒")
        self.proactive_cooldown_spin.setToolTip("距离你上一条消息不足这个时长时，到点也跳过，不看屏幕。填 0 表示不限制。")
        self.proactive_width_spin = QSpinBox(widget)
        self.proactive_width_spin.setRange(640, 2560)
        self.proactive_width_spin.setSingleStep(128)
        self.proactive_width_spin.setValue(proactive.max_image_width)
        self.proactive_width_spin.setSuffix(" px")
        self.proactive_hide_check = QCheckBox("截图前隐藏桌宠和聊天框（避免自己出现在画面里）", widget)
        self.proactive_hide_check.setChecked(proactive.hide_own_windows)

        form.addRow("多久看一次屏幕", interval_row)
        form.addRow("", self.proactive_reset_check)
        form.addRow("发消息后至少静默", self.proactive_cooldown_spin)
        form.addRow("截图宽度", self.proactive_width_spin)
        form.addRow("", self.proactive_hide_check)
        outer.addLayout(form)
        outer.addStretch(1)
        return widget

    def _update_interval_hint(self, seconds: int) -> None:
        minutes, rest = divmod(int(seconds), 60)
        if minutes and rest:
            text = f"≈ {minutes} 分 {rest} 秒"
        elif minutes:
            text = f"= {minutes} 分钟"
        else:
            text = ""
        self.proactive_interval_hint.setText(text)

    def _build_ui_tab(self) -> QWidget:
        widget = QWidget(self)
        form = _form_layout(widget)
        ui = self.settings.ui

        self.lite_mode_check = QCheckBox("轻量模式（64×64 像素小人 · 真红坐在电脑前，关闭 Live2D 动画）", widget)
        self.lite_mode_check.setChecked(ui.lite_mode)

        lite_hint = QLabel(
            "开启后切换为 64×64 像素小人上半身电脑前形象，暂停 60fps OpenGL 动画以降低占用；"
            "对话、气泡、语音、背景音乐与主动搭话等全部功能保持不变。",
            widget,
        )
        lite_hint.setObjectName("Hint")
        lite_hint.setWordWrap(True)

        lite_preview_row = QHBoxLayout()
        lite_preview_row.setSpacing(10)
        lite_sprite = self.base_dir / "character" / "lite" / "shinku_pc_64.png"
        if lite_sprite.exists():
            pm = QPixmap(str(lite_sprite))
            if not pm.isNull():
                thumb = QLabel(widget)
                thumb.setFixedSize(68, 68)
                thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
                thumb.setStyleSheet(
                    "background: rgba(255, 245, 247, 220); "
                    "border: 1px solid rgba(220, 185, 195, 180); border-radius: 10px;"
                )
                thumb.setPixmap(pm)
                lite_preview_row.addWidget(thumb, 0, Qt.AlignmentFlag.AlignTop)
        lite_preview_row.addWidget(lite_hint, 1, Qt.AlignmentFlag.AlignVCenter)

        self.portrait_size_spin = QSpinBox(widget)
        self.portrait_size_spin.setRange(160, 900)
        self.portrait_size_spin.setSingleStep(20)
        self.portrait_size_spin.setValue(ui.portrait_size)
        self.portrait_size_spin.setSuffix(" px")
        self.portrait_size_spin.setEnabled(not ui.lite_mode)
        self.portrait_size_spin.setToolTip("仅在非轻量模式下生效；轻量模式固定为 64×64 像素。")
        self.lite_mode_check.toggled.connect(lambda checked: self.portrait_size_spin.setEnabled(not checked))

        self.context_turns_spin = QSpinBox(widget)
        self.context_turns_spin.setRange(1, 60)
        self.context_turns_spin.setValue(ui.history_context_turns)
        self.context_turns_spin.setSuffix(" 轮")

        self.typing_spin = QSpinBox(widget)
        self.typing_spin.setRange(0, 200)
        self.typing_spin.setValue(ui.typing_interval_ms)
        self.typing_spin.setSuffix(" ms/字")

        form.addRow("显示模式", self.lite_mode_check)
        form.addRow("", lite_preview_row)
        form.addRow("立绘大小", self.portrait_size_spin)
        form.addRow("携带历史", self.context_turns_spin)
        form.addRow("台词打字速度", self.typing_spin)
        return widget

    def _with_browse(self, edit: QLineEdit, *, directory: bool) -> QWidget:
        container = QWidget(self)
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        button = QPushButton("浏览…", container)
        button.setObjectName("Secondary")

        def browse() -> None:
            if directory:
                chosen = QFileDialog.getExistingDirectory(self, "选择目录", edit.text() or str(Path.home()))
            else:
                chosen, _ = QFileDialog.getOpenFileName(self, "选择文件", edit.text() or str(Path.home()))
            if chosen:
                edit.setText(chosen)
                if directory and edit is self.work_dir_edit and not self.python_path_edit.text().strip():
                    self.python_path_edit.setText(detect_gpt_sovits_python(chosen))

        button.clicked.connect(browse)
        row.addWidget(edit, 1)
        row.addWidget(button)
        return container

    # ---- actions ----

    def _collect_llm(self) -> LLMSettings:
        return LLMSettings(
            base_url=self.base_url_edit.text().strip(),
            api_key=self.api_key_edit.text().strip(),
            model=self.model_combo.currentText().strip(),
            timeout_seconds=int(self.timeout_spin.value()),
        )

    def _collect_tts(self) -> TTSSettings:
        return TTSSettings(
            enabled=self.voice_enabled_check.isChecked(),
            api_url=self.api_url_edit.text().strip() or TTSSettings().api_url,
            work_dir=self.work_dir_edit.text().strip(),
            python_path=self.python_path_edit.text().strip(),
            tts_config_path=self.tts_config_edit.text().strip(),
            timeout_seconds=int(self.tts_timeout_spin.value()),
            volume=int(self.volume_slider.value()),
        )

    def _run_in_background(self, func: Callable[[], object], on_done: Callable[[bool, object], None]) -> None:
        if self._tester_thread is not None:
            return
        thread = QThread(self)
        worker = _BackgroundCall(func)
        self._bg_worker = worker  # 必须持有引用，否则 Python 侧回收后 C++ 对象在子线程里悬空
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(on_done)
        worker.finished.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(thread.deleteLater)
        self._tester_thread = thread
        thread.start()

    def _test_connection(self) -> None:
        llm = self._collect_llm()
        if not llm.is_configured:
            self.test_status.setText("请先填完 API 地址、Key 和模型名。")
            return
        self.test_button.setEnabled(False)
        self.test_status.setText("正在连接…")
        self._run_in_background(OpenAICompatibleClient(llm).test_connection, self._on_test_finished)

    @Slot(bool, object)
    def _on_test_finished(self, ok: bool, result: object) -> None:
        self.test_button.setEnabled(True)
        self.test_status.setText(f"连接成功，模型回复：{result}" if ok else f"连接失败：{result}")
        self._tester_thread = None

    def _fetch_models(self) -> None:
        llm = self._collect_llm()
        if not llm.base_url or not llm.api_key:
            self.test_status.setText("请先填 API 地址和 Key，再获取模型列表。")
            return
        self.fetch_models_button.setEnabled(False)
        self.test_status.setText("正在获取模型列表…")
        self._run_in_background(OpenAICompatibleClient(llm).list_models, self._on_models_fetched)

    @Slot(bool, object)
    def _on_models_fetched(self, ok: bool, result: object) -> None:
        self.fetch_models_button.setEnabled(True)
        self._tester_thread = None
        if not ok:
            self.test_status.setText(f"获取模型列表失败：{result}")
            return
        models = list(result) if isinstance(result, (list, tuple)) else []
        current = self.model_combo.currentText().strip()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItems(models)
        self.model_combo.blockSignals(False)
        if current in models:
            self.model_combo.setCurrentText(current)
        else:
            self.model_combo.setCurrentIndex(0)
            self.model_combo.showPopup()
        self.test_status.setText(f"获取到 {len(models)} 个模型，请从下拉框中选择（看屏幕主动搭话需要支持图片的模型）。")

    def _on_accept(self) -> None:
        llm = self._collect_llm()
        if not llm.is_configured:
            QMessageBox.warning(self, "还差一点", "API 地址、API Key 和模型名都需要填写。")
            self.tabs.setCurrentIndex(0)
            return
        tts = self._collect_tts()
        if tts.enabled and not tts.api_url:
            QMessageBox.warning(self, "语音配置不完整", "请填写 GPT-SoVITS 服务地址。")
            self.tabs.setCurrentIndex(1)
            return
        ui = replace(
            self.settings.ui,
            portrait_size=int(self.portrait_size_spin.value()),
            lite_mode=self.lite_mode_check.isChecked(),
            history_context_turns=int(self.context_turns_spin.value()),
            typing_interval_ms=int(self.typing_spin.value()),
        )
        proactive = replace(
            self.settings.proactive,
            enabled=self.proactive_enabled_check.isChecked(),
            interval_seconds=int(self.proactive_interval_spin.value()),
            reset_on_message=self.proactive_reset_check.isChecked(),
            cooldown_seconds=int(self.proactive_cooldown_spin.value()),
            max_image_width=int(self.proactive_width_spin.value()),
            hide_own_windows=self.proactive_hide_check.isChecked(),
        )
        self.result_settings = AppSettings(llm=llm, tts=tts, ui=ui, proactive=proactive)
        self.accept()
