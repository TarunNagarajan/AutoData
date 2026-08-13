"""Named policy profiles. PF behavior is separated from EE release gates."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PolicyProfile:
    name: str
    paper_faithful: bool
    weak_max: float
    strong_min: float
    strong_max: float
    gap_min: float
    require_manual_review: bool = False
    max_rounds: int = 10


POLICIES = {
    "cs_gap_v3": PolicyProfile("cs_gap_v3", True, 49.99, 65, 95, 20),
    "cs_meta_v3": PolicyProfile("cs_meta_v3", True, 49.99, 65, 95, 20),
    "legal_learnability_v3": PolicyProfile("legal_learnability_v3", True, 70, 60, 95, 15),
    "verifiable_majority": PolicyProfile("verifiable_majority", True, 65, 60, 100, 20),
    # EE: the local solver is an exact oracle, so the PF anti-triviality ceiling is not meaningful in replay.
    "local_replay_v1": PolicyProfile("local_replay_v1", False, 65, 60, 100, 20),
}


def get_policy(name: str) -> PolicyProfile:
    try:
        return POLICIES[name]
    except KeyError as exc:
        raise ValueError(f"unknown policy: {name}") from exc
