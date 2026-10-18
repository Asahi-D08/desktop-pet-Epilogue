from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QObject, Signal, Slot

from app.config.character import CharacterProfile
from app.core.conversation import ConversationStore
from app.llm.client import LLMError, OpenAICompatibleClient
from app.llm.prompts import build_proactive_instruction, build_repair_instruction, build_system_prompt
from app.llm.reply import ChatReply, ReplySegment, parse_reply


class ChatWorker(QObject):
    """跑在后台 QThread 里的对话执行器：拼上下文 → 调模型 → 解析 → 持久化。"""

    reply_ready = Signal(object)  # ChatReply（用户消息的回复）
    proactive_reply_ready = Signal(object)  # ChatReply（看屏幕后的主动搭话；可能为空=保持安静）
    failed = Signal(str)
    proactive_failed = Signal(str)
    busy_changed = Signal(bool)

    def __init__(
        self,
        client: OpenAICompatibleClient,
        profile: CharacterProfile,
        store: ConversationStore,
    ) -> None:
        super().__init__()
        self.client = client
        self.profile = profile
        self.store = store
        self._system_prompt = build_system_prompt(profile)
        self._last_screen_summary = (store.last_proactive.screen_summary if store.last_proactive else "")

    @Slot(object)
    def set_client(self, client: OpenAICompatibleClient) -> None:
        self.client = client

    @Slot(str)
    def handle_user_message(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        self.busy_changed.emit(True)
        try:
            self.store.append_user(text)
            messages = self._build_messages()
            raw = self.client.chat(messages)
            result = parse_reply(raw)
            if not result.ok or result.reply.is_silent:
                repair_messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": build_repair_instruction(self.profile)},
                ]
                raw = self.client.chat(repair_messages)
                result = parse_reply(raw)
            reply = result.reply if result.ok and not result.reply.is_silent else _fallback_reply(raw)
            reply = _normalize_emotions(reply, self.profile)
            self.store.append_assistant(reply, _canonical_raw(reply))
            self.reply_ready.emit(reply)
        except LLMError as exc:
            self.failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(f"对话出错：{exc}")
        finally:
            self.busy_changed.emit(False)

    @Slot(str)
    def handle_screen_observation(self, image_data_url: str) -> None:
        """定时截屏 → 让模型决定要不要主动开口。空回复表示保持安静。"""
        if not image_data_url:
            return
        self.busy_changed.emit(True)
        try:
            now = time.time()
            last_user = self.store.last_user_timestamp
            last_proactive = self.store.last_proactive
            instruction = build_proactive_instruction(
                self.profile,
                last_summary=self._last_screen_summary,
                seconds_since_user_message=int(now - last_user) if last_user else None,
                seconds_since_last_proactive=int(now - last_proactive.timestamp)
                if last_proactive and last_proactive.timestamp
                else None,
            )
            messages: list[dict[str, Any]] = [
                *self._build_messages(),
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": instruction},
                        {"type": "image_url", "image_url": {"url": image_data_url, "detail": "low"}},
                    ],
                },
            ]
            raw = self.client.chat(messages)
            result = parse_reply(raw)
            if not result.ok:
                # 主动搭话不值得为格式问题重试打扰用户；解析不了就当这次保持安静。
                self.proactive_reply_ready.emit(ChatReply([], proactive=True))
                return
            reply = replace(_normalize_emotions(result.reply, self.profile), proactive=True)
            if reply.screen_summary:
                self._last_screen_summary = reply.screen_summary
            if not reply.is_silent:
                self.store.append_assistant(reply, _canonical_raw(reply))
            self.proactive_reply_ready.emit(reply)
        except LLMError as exc:
            self.proactive_failed.emit(str(exc))
        except Exception as exc:  # noqa: BLE001
            self.proactive_failed.emit(f"主动观察出错：{exc}")
        finally:
            self.busy_changed.emit(False)

    def _build_messages(self) -> list[dict[str, Any]]:
        return [{"role": "system", "content": self._system_prompt}, *self.store.context_messages()]


def _fallback_reply(raw: str) -> ChatReply:
    text = (raw or "").strip()
    if not text or text.startswith("{"):
        text = "……抱歉，刚才有点走神了。再说一次好吗？"
    return ChatReply([ReplySegment(zh=text)])


def _normalize_emotions(reply: ChatReply, profile: CharacterProfile) -> ChatReply:
    segments = [
        ReplySegment(zh=segment.zh, ja=segment.ja, emotion=profile.normalize_emotion(segment.emotion))
        for segment in reply.segments
        if segment.zh.strip()
    ]
    return replace(reply, segments=segments)


def _canonical_raw(reply: ChatReply) -> str:
    return json.dumps(
        {"segments": [{"zh": s.zh, "ja": s.ja, "emotion": s.emotion} for s in reply.segments]},
        ensure_ascii=False,
    )
