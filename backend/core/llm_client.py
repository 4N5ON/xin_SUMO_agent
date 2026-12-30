"""OpenAI 兼容大模型客户端（支持自定义 base_url，适配 DeepSeek / 通义千问 / OpenAI / Ollama 等）。"""
from __future__ import annotations

import time
from typing import Any

from openai import AsyncOpenAI

from backend.config.settings import get_config


class LLMClient:
    def _make_client(self) -> tuple[AsyncOpenAI, dict[str, Any]]:
        cfg = get_config()["llm"]
        client = AsyncOpenAI(
            api_key=cfg.get("api_key") or "EMPTY",
            base_url=(cfg.get("base_url") or "").rstrip("/") or None,
            timeout=float(cfg.get("timeout", 120)),
        )
        return client, cfg

    async def chat(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> Any:
        client, cfg = self._make_client()
        kwargs: dict[str, Any] = {
            "model": cfg.get("model", "gpt-4o-mini"),
            "messages": messages,
            "temperature": float(cfg.get("temperature", 0.2)),
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        resp = await client.chat.completions.create(**kwargs)
        return resp.choices[0].message

    async def test(self) -> dict[str, Any]:
        t0 = time.time()
        cfg = get_config()["llm"]
        if not cfg.get("api_key"):
            return {"ok": False, "error": "尚未填写 API Key（不填 Key 时智能体仍可使用本地规则指令模式）"}
        try:
            msg = await self.chat([
                {"role": "user", "content": "请只回复两个字：正常"},
            ])
            return {
                "ok": True,
                "model": cfg.get("model"),
                "reply": msg.content,
                "ms": round((time.time() - t0) * 1000, 1),
            }
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


llm_client = LLMClient()
