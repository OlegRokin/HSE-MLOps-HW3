from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI

from app.tools import MODEL_TOOL_DEFINITIONS


class LLMConfigurationError(RuntimeError):
    pass


def create_client() -> AsyncOpenAI:
    api_key = os.getenv("LLM_API_KEY", "").strip()
    if not api_key:
        raise LLMConfigurationError("LLM_API_KEY is not configured")
    base_url = os.getenv("LLM_BASE_URL", "").strip() or None
    timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "30"))
    return AsyncOpenAI(api_key=api_key, base_url=base_url, timeout=timeout, max_retries=1)


async def stream_completion(
    *,
    client: AsyncOpenAI,
    messages: list[dict[str, Any]],
    model: str,
    max_tokens: int,
    temperature: float,
) -> AsyncIterator[dict[str, Any]]:
    """Stream one tool-capable completion; tool-call JSON deltas are assembled safely."""
    stream = await client.chat.completions.create(
        model=model,
        messages=messages,
        tools=MODEL_TOOL_DEFINITIONS,
        tool_choice="auto",
        stream=True,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    text_parts: list[str] = []
    tool_calls: dict[int, dict[str, str]] = {}
    async for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            part = str(delta.content)
            text_parts.append(part)
            yield {"type": "token", "text": part}
        if delta.tool_calls:
            for call in delta.tool_calls:
                item = tool_calls.setdefault(call.index, {"id": "", "name": "", "arguments": ""})
                if call.id:
                    item["id"] += call.id
                if call.function and call.function.name:
                    item["name"] += call.function.name
                if call.function and call.function.arguments:
                    item["arguments"] += call.function.arguments
    yield {"type": "turn_end", "text": "".join(text_parts),
           "tool_calls": [tool_calls[k] for k in sorted(tool_calls)]}
