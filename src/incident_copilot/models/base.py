from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

PRICING_PER_MTOK: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
}


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens + self.cache_read_tokens + self.cache_write_tokens

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens
        self.cache_write_tokens += other.cache_write_tokens

    def cost(self, model: str) -> float:
        price_in, price_out = PRICING_PER_MTOK.get(model, (0.0, 0.0))
        return (
            self.input_tokens * price_in
            + self.cache_read_tokens * price_in * 0.1
            + self.cache_write_tokens * price_in * 1.25
            + self.output_tokens * price_out
        ) / 1_000_000


@dataclass
class ModelResponse:
    content: list[dict[str, Any]]
    stop_reason: str
    usage: Usage = field(default_factory=Usage)

    @property
    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]

    @property
    def text(self) -> str:
        return "\n".join(b["text"] for b in self.content if b.get("type") == "text" and b.get("text"))


class ModelClient(Protocol):
    name: str

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse: ...


def estimate_tokens(payload: Any) -> int:
    """Rough 4-chars-per-token estimate so offline models exercise token budgets deterministically."""
    return max(1, len(json.dumps(payload, default=str)) // 4)
