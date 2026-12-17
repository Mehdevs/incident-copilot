from __future__ import annotations

from collections.abc import Callable

from .base import ModelClient, ModelResponse, Usage
from .heuristic import HeuristicSREModel
from .naive import NaiveBlameDeployModel
from .offline import ScriptedModel

OFFLINE_MODELS: dict[str, Callable[[], ModelClient]] = {
    "mock": HeuristicSREModel,
    "mock-heuristic": HeuristicSREModel,
    "naive": NaiveBlameDeployModel,
    "mock-naive": NaiveBlameDeployModel,
}


def model_factory(name: str, effort: str = "medium", fallbacks: bool = True) -> Callable[[], ModelClient]:
    if name in OFFLINE_MODELS:
        return OFFLINE_MODELS[name]
    if name.startswith("claude-"):
        from .claude import ClaudeModel

        return lambda: ClaudeModel(model=name, effort=effort, fallbacks=fallbacks)
    raise ValueError(f"unknown model {name!r}; use one of {sorted(OFFLINE_MODELS)} or a claude-* model id")


__all__ = ["ModelClient", "ModelResponse", "ScriptedModel", "Usage", "model_factory"]
