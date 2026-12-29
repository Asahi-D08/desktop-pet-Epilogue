from __future__ import annotations

import ipaddress
from typing import Any
from urllib.parse import urlparse

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, AuthenticationError, OpenAI

from app.config.settings import LLMSettings


class LLMError(RuntimeError):
    """LLM 调用失败，附带对用户友好的中文说明。"""


class OpenAICompatibleClient:
    """任何 OpenAI Chat Completions 兼容接口（OpenAI / 中转站 / Ollama / vLLM ...）。"""

    def __init__(self, settings: LLMSettings) -> None:
        self.settings = settings
        base_url = settings.base_url.strip().rstrip("/")
        # 本机 / 内网地址（Ollama、LM Studio、vLLM）不能走系统代理，否则会被代理吞掉返回 502。
        http_client = httpx.Client(trust_env=not _is_local_url(base_url), timeout=settings.timeout_seconds)
        self._client = OpenAI(
            api_key=settings.api_key.strip(),
            base_url=base_url,
            timeout=settings.timeout_seconds,
            max_retries=1,
            http_client=http_client,
            # 部分中转站的 nginx/WAF 会拦截 OpenAI Python SDK 默认的 User-Agent 返回 403。
            default_headers={"User-Agent": "EpilogueDesktopPet/1.0"},
        )

    def chat(self, messages: list[dict[str, Any]], *, json_mode: bool = True) -> str:
        kwargs: dict[str, Any] = {
            "model": self.settings.model,
            "messages": messages,
            "temperature": 0.9,
        }
        try:
            if json_mode:
                try:
                    response = self._client.chat.completions.create(
                        response_format={"type": "json_object"}, **kwargs
                    )
                except APIStatusError as exc:
                    # 部分中转/开源模型不支持 response_format，退回普通模式。
                    if exc.status_code not in (400, 404, 422):
                        raise
                    response = self._client.chat.completions.create(**kwargs)
            else:
                response = self._client.chat.completions.create(**kwargs)
        except AuthenticationError as exc:
            raise LLMError("API Key 无效或没有权限，请检查设置。") from exc
        except APITimeoutError as exc:
            raise LLMError("模型响应超时，请稍后再试或检查网络。") from exc
        except APIConnectionError as exc:
            raise LLMError(f"无法连接到 API 地址 {self.settings.base_url}：{exc}") from exc
        except APIStatusError as exc:
            raise LLMError(f"API 返回错误 HTTP {exc.status_code}：{_short(exc.message)}") from exc

        if not response.choices:
            raise LLMError("模型没有返回任何内容。")
        content = response.choices[0].message.content
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return (content or "").strip()

    def list_models(self) -> list[str]:
        """设置页“获取模型列表”用：GET /models，返回排序后的模型 id。"""
        try:
            page = self._client.models.list()
        except AuthenticationError as exc:
            raise LLMError("API Key 无效或没有权限，请检查设置。") from exc
        except APITimeoutError as exc:
            raise LLMError("获取模型列表超时，请稍后再试或检查网络。") from exc
        except APIConnectionError as exc:
            raise LLMError(f"无法连接到 API 地址 {self.settings.base_url}：{exc}") from exc
        except APIStatusError as exc:
            raise LLMError(f"API 返回错误 HTTP {exc.status_code}：{_short(exc.message)}") from exc
        ids = sorted({str(item.id) for item in getattr(page, "data", []) or [] if getattr(item, "id", None)})
        if not ids:
            raise LLMError("接口没有返回任何模型，请手动填写模型名。")
        return ids

    def test_connection(self) -> str:
        """设置页“测试连接”用；返回模型的一句话回复。"""
        return self.chat(
            [{"role": "user", "content": "请只回复两个字：你好"}],
            json_mode=False,
        )


def _is_local_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "host.docker.internal") or host.endswith(".local"):
        return True
    try:
        return ipaddress.ip_address(host).is_private or ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _short(text: str, limit: int = 200) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"
