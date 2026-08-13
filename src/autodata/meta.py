"""Guarded experimental meta-optimization over declarative policy mutations."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp
from typing import Any


@dataclass(frozen=True)
class PromptMutation:
    mutation_id: str
    description: str
    policy_delta: dict[str, float]


def boltzmann_weights(scores: dict[str, float], temperature: float = 0.1) -> dict[str, float]:
    if temperature <= 0:
        raise ValueError("temperature must be positive")
    if not scores:
        return {}
    maximum = max(scores.values())
    values = {key: exp((score - maximum) / temperature) for key, score in scores.items()}
    total = sum(values.values()) or 1.0
    return {key: value / total for key, value in values.items()}


def evaluate_mutation(parent_score: float, held_out_score: float, *, sandbox_passed: bool) -> dict[str, Any]:
    promoted = bool(sandbox_passed and held_out_score > parent_score)
    return {"status": "promoted" if promoted else "rolled_back", "parent_score": parent_score, "held_out_score": held_out_score, "sandbox_passed": sandbox_passed, "temperature": 0.1, "guardrails": ["declarative-only", "held-out-required", "sandbox-required", "strict-improvement"]}
