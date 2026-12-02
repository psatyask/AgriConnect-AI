"""Thin wrapper over the model API so the agent loop can be tested with a scripted fake (no network, no key)."""
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..config import settings


@dataclass
class Reply:
    text: str
    tool_calls: list[dict] = field(default_factory=list)  # {"id", "name", "input"}
    raw_content: list[dict] = field(default_factory=list)  # assistant blocks to send back on the next round
    tokens_in: int = 0
    tokens_out: int = 0


class LLM(Protocol):
    def complete(self, system: str, messages: list[dict], tools: list[dict], max_tokens: int = 1200) -> Reply: ...


class AnthropicLLM:
    def __init__(self, api_key: str, model: str):
        import anthropic
        self.client = anthropic.Anthropic(api_key=api_key, timeout=45.0, max_retries=2)
        self.model = model

    def complete(self, system: str, messages: list[dict], tools: list[dict], max_tokens: int = 1200) -> Reply:
        r = self.client.messages.create(model=self.model, system=system, messages=messages, tools=tools, max_tokens=max_tokens)
        text = "".join(b.text for b in r.content if b.type == "text")
        calls = [{"id": b.id, "name": b.name, "input": b.input} for b in r.content if b.type == "tool_use"]
        raw: list[dict[str, Any]] = []
        for b in r.content:
            if b.type == "text":
                raw.append({"type": "text", "text": b.text})
            elif b.type == "tool_use":
                raw.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
        return Reply(text, calls, raw, r.usage.input_tokens, r.usage.output_tokens)


def get_llm() -> LLM | None:
    """FastAPI dependency. None means no API key is set; the endpoints then say so instead of failing."""
    if not settings.assistant_configured:
        return None
    return AnthropicLLM(settings.anthropic_api_key.strip(), settings.assistant_model)
