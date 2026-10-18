# 真红桌宠（Shinku Desktop Pet）

## 功能

- **开屏配置**：第一次启动直接弹出配置页，填任意 OpenAI 兼容接口的地址、API Key、模型名即可开始聊天（支持 OpenAI / 各类中转站 / Ollama / LM Studio 等）。
- **角色显示**：无边框透明窗口，立绘按 AI 返回的情绪标签切换（同一情绪内随机换图），可拖动、右键菜单、托盘图标。
- **常驻输入**：立绘下方始终有输入条，Enter 即可发送，不必打开聊天记录。
- **聊天记录面板**：双击立绘或托盘菜单打开，查看历史、开关语音、设置、清空；默认收起。
- **语音（可开关）**：本地 GPT-SoVITS 合成日语语音，按情绪选择参考音频。关掉语音完全不影响文字聊天；开着时每段台词先显示文字再播放语音，语音失败自动降级为纯文字。
- **看屏幕主动搭话（可开关）**：每隔 1–2 分钟（默认 90 秒）截一张屏幕发给模型，由她决定要不要根据画面开口；画面没变化、你正在私密聊天、刚聊过时会保持安静。
- **单角色载入**：`character/` 目录就是唯一的角色包，启动时直接加载。



## 快速开始

```bash
# 1. 安装依赖（Python 3.10+）
bash scripts/install.sh          # 或者：pip install -r requirements.txt

# 2. 启动
bash scripts/start.sh            # 或者：python main.py
```

第一次启动会弹出配置窗口：

1. **对话 API**：填 API 地址（例如 `https://api.openai.com/v1`）、API Key、模型名，可点「测试连接」验证。
2. **语音**（可选）：勾选「开启语音」，填 GPT-SoVITS 源码目录和它的 Python 解释器。程序会在需要时自动拉起 `api_v2.py` 并切换到角色声线；如果你已经手动启动了服务，只要地址一致即可。
3. **主动搭话**：多久看一次屏幕（30 秒–30 分钟）、你每发一条消息是否重新计时、发消息后至少静默多久、截图宽度、截图前是否隐藏桌宠自己。
4. **外观**：立绘大小、携带多少轮历史、台词打字速度。

配置保存在 `data/config/api.yaml`（含 Key，已 gitignore）和 `data/config/system.yaml`。删除 `api.yaml` 就会重新出现开屏配置。

## 语音（本地 GPT-SoVITS）

- 需要一份可运行的 [GPT-SoVITS](https://github.com/RVC-Boss/GPT-SoVITS) 源码（含预训练模型）和对应的 Python 环境。
- 角色声线权重在 `character/voice/models/`（v2ProPlus：`Nikaidou_2h-e15.ckpt` + `Nikaidou_2h_e8_s824.pth`），体积大，不进 git，需要自行放入。
- 启动流程：探测 `api_url` 端口 → 未启动则用配置的 Python 在 GPT-SoVITS 目录运行 `api_v2.py -a host -p port [-c 配置]` → `GET /set_gpt_weights`、`/set_sovits_weights` 切到角色权重 → `POST /tts` 合成 → Qt Multimedia 播放。
- 服务日志：`data/logs/gpt_sovits.log`。
- macOS 首次加载模型约 10–30 秒，之后每句 2–5 秒；开启语音后会在后台预热。



## 打包成 Windows 便携包（三件套）

用户按需下载三个独立 zip，详见 `docs/Windows安装教程.md`（逐步说明外部 API / 本地 Ollama / 语音包怎么装）。


| 包                          | 内容                        | 大约体积       |
| -------------------------- | ------------------------- | ---------- |
| `ShinkuPet-core.zip`       | 桌宠本体 + 立绘人设 + 真红声线权重 + 嵌入式 Python | ~600MB |
| `ShinkuPet-voice.zip`      | GPT-SoVITS 推理精简包 + 真红声线权重 | ~5.4GB（压缩） |
| `ShinkuPet-chat-local.zip` | Ollama 安装脚本（模型运行时下载）      | 几 MB       |


在 macOS/Linux 上构建：

```bash
brew install sevenzip
python scripts/build_windows_bundle.py              # 三个都打
python scripts/build_windows_bundle.py --target core
python scripts/build_windows_bundle.py --target voice
python scripts/build_windows_bundle.py --target chat
```

产物在 `build/`。② 解压到 ① 同一目录；③ 任意位置运行安装脚本即可。

旧版单文件 `ShinkuPet-win64.zip` 已弃用，请改用上述拆分方案。

## 看屏幕主动搭话

- **前提**：「对话 API」里填的模型必须支持图片输入（gpt-4o / gpt-4.1 / gemini-2.5-flash / claude / qwen-vl 等）。纯文本模型会报错，连续失败 3 次后自动关闭并在聊天框提示。
- **流程**：`ScreenObserver` 定时触发 → 先把桌宠和聊天框透明 160ms → `QScreen.grabWindow` 整屏截图 → 缩到 1280px 宽的 JPEG（约 100–150KB）→ 和人设、最近对话一起发给模型 → 模型返回 `screen_summary` + `segments`；`segments` 为空就什么都不做，否则走和普通回复一样的立绘 / 字幕 / 语音流程，并写入聊天记录（标记为 `proactive`）。
- **什么时候会跳过**：桌宠隐藏、模型正忙、正在播放上一句、你正在输入框打字、距离你上次发消息不足「聊天后静默」时长。
- **隐私**：截图只在内存里编码后发给你配置的 API，不落盘；提示词里要求她不要复述聊天窗口内容、不要编造看不清的文字。不想要就在托盘菜单「看屏幕主动搭话」或设置里关掉。
- **macOS 权限**：第一次截屏系统会弹「屏幕录制」授权，给运行它的终端 / Python 授权后重启程序即可；没授权时截到的是空桌面，她会以为你什么都没开。
- **用 Ollama 本地视觉模型**：例如 `ollama pull qwen2.5vl:7b`。Ollama 默认 4096 的上下文放不下人设 + 图片，需要用 `OLLAMA_CONTEXT_LENGTH=16384 ollama serve` 启动，否则 runner 会直接崩掉返回 500；7B 模型在 M 系列芯片上一次观察大约 40–60 秒，期间聊天消息会排队，云端 API 一般只要几秒。



## 角色包结构

```text
character/
├── character.json        # 清单：名字、开场白、情绪列表、语音配置、主题色
├── card.md               # 人格提示词（system prompt 主体）
├── portraits/
│   ├── 平静/*.png         # 每个情绪一个文件夹，文件夹名 = 情绪标签
│   ├── 开心/*.png
│   └── ...               # 害羞 傲娇 生气 伤心 大哭 委屈 惊讶 无语
└── voice/
    ├── refs/ref.txt      # 每行：音频路径|语言|参考文本|情绪
    ├── refs/*.wav        # 各情绪的参考音频（3–10 秒）
    └── models/           # GPT-SoVITS 权重（.ckpt / .pth）
```

模型被要求只返回这样的 JSON，UI 只消费这份结构：

```json
{"segments":[{"zh":"晚安，悠马。","ja":"おやすみ、ゆうま。","emotion":"平静"}]}
```

- `zh` → 聊天框 / 立绘上方气泡显示
- `ja` → 交给 GPT-SoVITS 合成
- `emotion` → 同时决定立绘文件夹和参考音频

想换角色：替换 `character/` 下的内容即可，情绪标签只要保证 `portraits/` 文件夹名、`ref.txt` 最后一列、`character.json` 的 `emotions` 三处一致。

## 项目结构

```text
main.py                       # 入口：加载角色 → 首次配置 → PetWindow
app/
├── config/
│   ├── settings.py           # YAML 配置读写（LLM / TTS / UI）
│   └── character.py          # 单角色包加载（清单、卡、立绘池、语音参考）
├── llm/
│   ├── client.py             # OpenAI 兼容客户端（本机地址自动绕过代理）
│   ├── prompts.py            # system prompt = 人格卡 + 桌宠规则 + JSON 格式要求
│   └── reply.py              # 分段 JSON 解析与容错
├── core/
│   ├── conversation.py       # 聊天历史 JSONL + 上下文窗口
│   ├── chat_worker.py        # 后台线程：调模型、坏格式重试、持久化；也处理截屏观察
│   ├── screen_observer.py    # 定时截屏（隐藏自身窗口 → grab → JPEG data URL）
│   └── presenter.py          # 按段“演出”：切表情 → 显示文字 → 播语音 → 下一段
├── voice/
│   ├── gpt_sovits.py         # 拉起 api_v2、切权重、合成（后台串行队列）
│   └── playback.py           # QMediaPlayer 播放并清理临时 wav
└── ui/
    ├── pet_window.py         # 桌宠主窗口 + 托盘 + 设置应用
    ├── chat_panel.py         # 聊天面板（语音开关在这里）
    ├── bubble.py             # 台词气泡（逐字显示）
    ├── settings_dialog.py    # 开屏配置 / 设置页
    └── theme.py              # 由 character.json 主题色生成 QSS
```



## 数据目录

```text
data/
├── config/api.yaml           # API Key、模型、TTS 配置（gitignore）
├── config/system.yaml        # 窗口位置、面板开关等
├── chat_history/shinku.jsonl # 聊天记录
└── logs/gpt_sovits.log       # 语音服务日志
```

