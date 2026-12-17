from __future__ import annotations

from typing import Any

from .base import ModelResponse, Usage

DEFAULT_MODEL = "claude-sonnet-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeModel:
    """Messages API adapter. The agent owns the loop (manual tool loop) so write tools can be gated."""

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        effort: str = "medium",
        max_tokens: int = 16000,
        fallbacks: bool = True,
        client: Any = None,
    ):
        if client is None:
            try:
                import anthropic
            except ImportError as exc:
                raise RuntimeError("install the 'llm' extra to use the Claude API: pip install -e '.[llm]'") from exc
            client = anthropic.Anthropic()
        self.client = client
        self.name = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.fallbacks = fallbacks

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        params: dict[str, Any] = {
            "model": self.name,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": messages,
            "tools": tools,
            "thinking": {"type": "adaptive"},
            "output_config": {"effort": self.effort},
            "cache_control": {"type": "ephemeral"},
        }
        if self.fallbacks:
            response = self.client.beta.messages.create(**params, betas=[FALLBACK_BETA], fallbacks="default")
        else:
            response = self.client.messages.create(**params)
        u = response.usage
        usage = Usage(
            input_tokens=u.input_tokens or 0,
            output_tokens=u.output_tokens or 0,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        content = [block.model_dump(mode="json", exclude_none=True) for block in response.content]
        return ModelResponse(content=content, stop_reason=response.stop_reason or "end_turn", usage=usage)
