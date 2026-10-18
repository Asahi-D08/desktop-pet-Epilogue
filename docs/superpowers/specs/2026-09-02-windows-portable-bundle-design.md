# Windows 便携包设计

日期：2026-09-02

## 目标

把真红桌宠（项目代码 + 人设立绘 + 真红声线权重 + 本地 GPT-SoVITS 语音）打成一个 zip，Windows 用户解压后双击 `启动桌宠.bat` 即可使用，不需要安装 Python、conda 或 Docker。

Docker 被否决：PySide6 桌面窗口、系统音频、宿主机截屏三项都无法从 WSL2 容器里做到，且接收方还得先装 Docker Desktop。

## 接收方环境假设

- Windows 10/11 x64。
- NVIDIA RTX 40 系及更旧显卡 → 使用 GPT-SoVITS 官方标准整合包 `GPT-SoVITS-v2pro-20250604.7z`（内含 runtime、预训练模型、api_v2.py）。没有 N 卡时同一个包会自动回退 CPU，只是慢。
- 解压到不含中文、空格的路径（GPT-SoVITS 的要求）。

## 包结构

```text
ShinkuPet-win64/
├── 启动桌宠.bat              # pythonw 启动，不留黑窗
├── 启动桌宠-调试.bat          # python 启动，保留控制台输出
├── 使用说明.txt
├── main.py
├── app/
├── character/                # 含 voice/models 权重（357MB）
├── requirements.txt
├── runtime/python/           # python.org 3.12.10 embeddable + Lib/site-packages（Windows 轮子解包）
├── GPT-SoVITS/               # 整合包解压结果
└── data/config/system.yaml   # 预设 tts.work_dir=GPT-SoVITS、python_path=GPT-SoVITS/runtime/python.exe（相对路径）
```

`data/config/api.yaml` 不预置：首次启动进入开屏配置页，用户填地址与 Key，点「获取模型列表」从 `GET /models` 拉取后选择模型。

## 代码改动

1. `app/llm/client.py`：新增 `list_models()`，返回排序后的模型 id 列表，错误统一映射为 `LLMError`。
2. `app/ui/settings_dialog.py`：模型输入框改为可编辑 `QComboBox` + 「获取模型列表」按钮，后台线程拉取；地址不预填。
3. `app/config/settings.py` / `app/voice/gpt_sovits.py`：`work_dir`、`python_path`、`tts_config_path` 支持相对项目根目录的路径；Windows 下启动 `api_v2.py` 用 `CREATE_NO_WINDOW`，不弹控制台；自动探测目录时把 `<项目根>/GPT-SoVITS` 列为首选。
4. 字体栈已含 `Microsoft YaHei`，无需改动。

## 构建脚本 `scripts/build_windows_bundle.py`

在 macOS/Linux 上运行，步骤幂等、可重复：

1. 下载 `python-3.12.10-embed-amd64.zip`，解压到 `runtime/python`，改写 `python312._pth`：加入 `Lib\site-packages` 与 `..\..`（项目根）。
2. `pip download --platform win_amd64 --python-version 3.12 --only-binary=:all:`，版本钉在本机已验证的组合（PySide6 6.11.1、openai 2.41.0、httpx 0.28.1、PyYAML 6.0.3），轮子直接解包到 `Lib/site-packages`。
3. 下载整合包 7z（魔搭直链，支持断点续传），用 `7zz` 解压到 `GPT-SoVITS/`。
4. 复制 `main.py`、`app/`、`character/`、`requirements.txt`、`README.md`，排除 `__pycache__`。
5. 写入 `data/config/system.yaml` 预设、两个 bat、`使用说明.txt`。
6. `7zz a -tzip` 打成 `ShinkuPet-win64.zip`。

下载缓存放在 `build/downloads/`，产物在 `build/ShinkuPet-win64/` 与 `build/ShinkuPet-win64.zip`，均已 gitignore。

## 验证

- 本机能验证：轮子集合在 `cp312-win_amd64` 下解析完整、`._pth` 内容、目录布局、yaml 预设、bat 引用路径存在。
- 无法验证：在真实 Windows 上双击启动。风险通过 `启动桌宠-调试.bat` + `data/logs/gpt_sovits.log` 兜底，并建议发送前在自己的 Windows 机器上跑一次。
