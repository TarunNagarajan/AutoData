"""Persistable lifecycle state machine. Paper-faithful gates are explicit and ordered."""

from __future__ import annotations

from enum import Enum
from typing import Callable


class LifecycleState(str, Enum):
    READY = "READY"
    CHALLENGE = "CHALLENGE"
    VERIFY = "VERIFY"
    WEAK_EVAL = "WEAK_EVAL"
    STRONG_EVAL = "STRONG_EVAL"
    JUDGE = "JUDGE"
    ACCEPTED = "ACCEPTED"
    REFINE = "REFINE"
    REJECTED = "REJECTED"
    EXHAUSTED = "EXHAUSTED"


TRANSITIONS: dict[LifecycleState, set[LifecycleState]] = {
    LifecycleState.READY: {LifecycleState.CHALLENGE, LifecycleState.EXHAUSTED},
    LifecycleState.CHALLENGE: {LifecycleState.VERIFY, LifecycleState.REJECTED},
    LifecycleState.VERIFY: {LifecycleState.WEAK_EVAL, LifecycleState.REFINE, LifecycleState.REJECTED},
    LifecycleState.WEAK_EVAL: {LifecycleState.STRONG_EVAL, LifecycleState.REFINE, LifecycleState.REJECTED},
    LifecycleState.STRONG_EVAL: {LifecycleState.JUDGE, LifecycleState.REFINE, LifecycleState.REJECTED},
    LifecycleState.JUDGE: {LifecycleState.ACCEPTED, LifecycleState.REFINE, LifecycleState.REJECTED},
    LifecycleState.REFINE: {LifecycleState.CHALLENGE, LifecycleState.EXHAUSTED},
    LifecycleState.ACCEPTED: set(),
    LifecycleState.REJECTED: set(),
    LifecycleState.EXHAUSTED: set(),
}

TERMINAL_STATES = {LifecycleState.ACCEPTED, LifecycleState.REJECTED, LifecycleState.EXHAUSTED}

ACCEPTANCE_GATES = {
    "challenge",
    "quality_initial",
    "weak_eval",
    "strong_eval",
    "judge",
    "quality_final",
    "evidence",
    "release",
}


class InvalidTransition(ValueError):
    pass


class CandidateStateMachine:
    def __init__(self, candidate_id: str, *, state: LifecycleState = LifecycleState.READY, on_transition: Callable[[LifecycleState, LifecycleState], None] | None = None):
        self.candidate_id = candidate_id
        self.state = state
        self.on_transition = on_transition

    def transition(self, destination: LifecycleState) -> None:
        if destination not in TRANSITIONS[self.state]:
            raise InvalidTransition(f"{self.state}->{destination} is not allowed")
        previous = self.state
        self.state = destination
        if self.on_transition:
            self.on_transition(previous, destination)
