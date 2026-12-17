from __future__ import annotations

from collections.abc import Generator, Iterable
from typing import Any

from .base import ModelResponse, Usage, estimate_tokens

ToolCall = tuple[str, dict[str, Any]]
Policy = Generator[ToolCall, str, None]


def _last_tool_result(messages: list[dict[str, Any]]) -> str:
    last = messages[-1]
    content = last.get("content")
    if isinstance(content, str):
        return content
    texts = [b.get("content", "") for b in content if isinstance(b, dict) and b.get("type") == "tool_result"]
    return texts[-1] if texts else ""


class OfflinePolicyModel:
    """Base for deterministic offline models: a generator yields tool calls and receives tool output text."""

    name = "offline"

    def __init__(self) -> None:
        self._policy: Policy | None = None
        self._counter = 0

    def policy(self, brief: str) -> Policy:
        raise NotImplementedError
        yield

    def _response(
        self,
        content: list[dict[str, Any]],
        stop: str,
        system: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> ModelResponse:
        usage = Usage(input_tokens=estimate_tokens([system, messages, tools]), output_tokens=estimate_tokens(content))
        return ModelResponse(content=content, stop_reason=stop, usage=usage)

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        try:
            if self._policy is None:
                self._policy = self.policy(messages[0]["content"])
                call = next(self._policy)
            else:
                call = self._policy.send(_last_tool_result(messages))
        except StopIteration:
            return self._response(
                [{"type": "text", "text": "Investigation finished."}], "end_turn", system, messages, tools
            )
        self._counter += 1
        name, args = call
        block = {"type": "tool_use", "id": f"toolu_{self._counter:03d}", "name": name, "input": args}
        return self._response([block], "tool_use", system, messages, tools)


class ScriptedModel:
    """Replays a fixed list of turns. Each turn is a list of tool calls, a text string, or a full ModelResponse."""

    def __init__(
        self,
        turns: Iterable[list[ToolCall] | str | ModelResponse],
        name: str = "scripted",
        tokens_per_turn: tuple[int, int] | None = None,
    ):
        self.turns = list(turns)
        self.name = name
        self.tokens_per_turn = tokens_per_turn
        self.calls = 0
        self.seen_messages: list[list[dict[str, Any]]] = []

    def complete(self, system: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> ModelResponse:
        self.seen_messages.append(list(messages))
        idx = self.calls
        self.calls += 1
        turn = self.turns[idx] if idx < len(self.turns) else "done"
        if isinstance(turn, ModelResponse):
            return turn
        if isinstance(turn, str):
            content: list[dict[str, Any]] = [{"type": "text", "text": turn}]
            stop = "end_turn"
        else:
            content = [
                {"type": "tool_use", "id": f"toolu_{idx:03d}_{j}", "name": n, "input": a}
                for j, (n, a) in enumerate(turn)
            ]
            stop = "tool_use"
        if self.tokens_per_turn:
            usage = Usage(*self.tokens_per_turn)
        else:
            usage = Usage(estimate_tokens([system, messages]), estimate_tokens(content))
        return ModelResponse(content=content, stop_reason=stop, usage=usage)
