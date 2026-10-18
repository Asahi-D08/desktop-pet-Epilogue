from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from app.llm.reply import ChatReply


@dataclass(frozen=True)
class HistoryEntry:
    role: str  # "user" | "assistant"
    text: str  # 用户输入原文，或助手的中文台词
    raw: str = ""  # 助手回复时保存原始 JSON，方便回喂给模型保持格式
    emotion: str = ""
    timestamp: float = 0.0
    kind: str = "chat"  # "chat" | "proactive"（看屏幕后主动说的）
    screen_summary: str = ""


class ConversationStore:
    """聊天历史（JSONL 持久化）+ 供模型使用的上下文窗口。"""

    def __init__(self, history_path: Path, *, context_turns: int = 12) -> None:
        self.history_path = history_path
        self.context_turns = max(1, context_turns)
        self.entries: list[HistoryEntry] = self._load()

    def _load(self) -> list[HistoryEntry]:
        if not self.history_path.exists():
            return []
        entries: list[HistoryEntry] = []
        for line in self.history_path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(data, dict) or data.get("role") not in ("user", "assistant"):
                continue
            entries.append(
                HistoryEntry(
                    role=str(data.get("role")),
                    text=str(data.get("text", "")),
                    raw=str(data.get("raw", "")),
                    emotion=str(data.get("emotion", "")),
                    timestamp=float(data.get("timestamp", 0.0) or 0.0),
                    kind=str(data.get("kind", "chat") or "chat"),
                    screen_summary=str(data.get("screen_summary", "")),
                )
            )
        return entries

    @property
    def last_user_timestamp(self) -> float | None:
        for entry in reversed(self.entries):
            if entry.role == "user":
                return entry.timestamp or None
        return None

    @property
    def last_proactive(self) -> HistoryEntry | None:
        for entry in reversed(self.entries):
            if entry.kind == "proactive":
                return entry
        return None

    def append_user(self, text: str) -> HistoryEntry:
        entry = HistoryEntry(role="user", text=text, timestamp=time.time())
        self._append(entry)
        return entry

    def append_assistant(self, reply: ChatReply, raw: str) -> HistoryEntry:
        entry = HistoryEntry(
            role="assistant",
            text=reply.display_text,
            raw=raw,
            emotion=reply.emotion,
            timestamp=time.time(),
            kind="proactive" if reply.proactive else "chat",
            screen_summary=reply.screen_summary,
        )
        self._append(entry)
        return entry

    def _append(self, entry: HistoryEntry) -> None:
        self.entries.append(entry)
        self.history_path.parent.mkdir(parents=True, exist_ok=True)
        with self.history_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")

    def clear(self) -> None:
        self.entries.clear()
        if self.history_path.exists():
            self.history_path.unlink()

    def context_messages(self) -> list[dict[str, Any]]:
        """最近 N 轮对话，助手一侧优先回喂原始 JSON 以稳定输出格式。"""
        recent = self.entries[-(self.context_turns * 2) :]
        messages: list[dict[str, Any]] = []
        for entry in recent:
            if entry.role == "assistant":
                if entry.kind == "proactive":
                    # 主动搭话没有对应的用户输入，补一条事件说明保持 user/assistant 交替。
                    summary = f"（画面：{entry.screen_summary}）" if entry.screen_summary else ""
                    messages.append({"role": "user", "content": f"[事件] 你看了一眼用户的屏幕{summary}，主动开口："})
                content = entry.raw.strip() or json.dumps(
                    {"segments": [{"zh": entry.text, "ja": "", "emotion": entry.emotion}]},
                    ensure_ascii=False,
                )
            else:
                content = entry.text
            if content.strip():
                messages.append({"role": entry.role, "content": content})
        return messages
