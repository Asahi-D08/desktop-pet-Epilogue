from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ReplySegment:
    zh: str
    ja: str = ""
    emotion: str = ""

    @property
    def speech_text(self) -> str:
        return self.ja.strip() or ""


@dataclass(frozen=True)
class ChatReply:
    segments: list[ReplySegment] = field(default_factory=list)
    screen_summary: str = ""  # 主动观察时模型附带的画面摘要，用于下次判断“有没有变化”
    proactive: bool = False

    @property
    def is_silent(self) -> bool:
        return not any(segment.zh.strip() for segment in self.segments)

    @property
    def display_text(self) -> str:
        return "\n".join(segment.zh for segment in self.segments if segment.zh.strip())

    @property
    def emotion(self) -> str:
        for segment in self.segments:
            if segment.emotion.strip():
                return segment.emotion.strip()
        return ""


@dataclass(frozen=True)
class ParseResult:
    reply: ChatReply
    ok: bool
    reason: str = ""


def parse_reply(content: str) -> ParseResult:
    """把模型输出解析成分段回复；解析失败时把原文当作单段中文显示，不让坏 JSON 泄到界面。"""
    content = (content or "").strip()
    if not content:
        return ParseResult(ChatReply([]), ok=False, reason="empty")

    data = _try_load_json(content)
    if data is None:
        if _looks_structured(content):
            return ParseResult(ChatReply([]), ok=False, reason="invalid_json")
        return ParseResult(ChatReply([ReplySegment(zh=content)]), ok=True, reason="plain_text")

    segments = _parse_segments(data)
    summary = _first_text(data, "screen_summary", "summary") if isinstance(data, dict) else ""
    if not segments:
        # 显式给了空 segments（主动观察时“保持安静”）算合法；完全没给才算格式错误。
        explicit_empty = isinstance(data, dict) and isinstance(data.get("segments"), list)
        return ParseResult(
            ChatReply([], screen_summary=summary),
            ok=explicit_empty,
            reason="" if explicit_empty else "missing_segments",
        )
    return ParseResult(ChatReply(segments, screen_summary=summary), ok=True)


def _parse_segments(data: Any) -> list[ReplySegment]:
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        raw_segments = data.get("segments")
        if isinstance(raw_segments, list):
            items = raw_segments
        else:
            items = [data]
    else:
        return []

    segments: list[ReplySegment] = []
    for item in items:
        segment = _parse_segment(item)
        if segment is not None:
            segments.append(segment)
    return segments


def _parse_segment(item: Any) -> ReplySegment | None:
    if isinstance(item, str):
        text = item.strip()
        return ReplySegment(zh=text) if text else None
    if not isinstance(item, dict):
        return None
    zh = _first_text(item, "zh", "chinese", "text", "reply")
    ja = _first_text(item, "ja", "japanese", "speech")
    if not zh and not ja:
        return None
    if not zh:
        zh = ja
    emotion = _first_text(item, "emotion", "tone", "portrait")
    return ReplySegment(zh=zh, ja=ja, emotion=emotion)


def _first_text(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _try_load_json(content: str) -> Any | None:
    candidates = [_strip_code_fence(content)]
    extracted = _extract_json_object(candidates[0])
    if extracted and extracted not in candidates:
        candidates.append(extracted)
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except json.JSONDecodeError:
            continue
    return None


def _strip_code_fence(content: str) -> str:
    match = re.match(r"^```[a-zA-Z]*\s*\n([\s\S]*?)\n```\s*$", content.strip())
    return match.group(1).strip() if match else content


def _extract_json_object(content: str) -> str | None:
    start = content.find("{")
    end = content.rfind("}")
    if start < 0 or end <= start:
        return None
    return content[start : end + 1].strip()


def _looks_structured(content: str) -> bool:
    stripped = _strip_code_fence(content).strip()
    return stripped.startswith("{") or '"segments"' in stripped
