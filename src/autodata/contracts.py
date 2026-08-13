"""Explicit challenger, solver, and judge contracts."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict
from time import perf_counter
from typing import Any, Callable

from .hashing import normalize_text, short_hash, stable_hash
from .models import CandidateExample, JudgeScore, RubricCriterion, SolverAttempt


class ChallengerContract(ABC):
    @abstractmethod
    def generate(self, *, seed: int, round_index: int, index: int, task_type: str, grounding: str, feedback: list[str]) -> CandidateExample:
        raise NotImplementedError


class SolverContract(ABC):
    name: str

    @abstractmethod
    def solve(self, candidate: CandidateExample) -> str:
        raise NotImplementedError

    def selftest(self) -> dict[str, Any]:
        raise NotImplementedError


class JudgeContract(ABC):
    @abstractmethod
    def score(self, candidate: CandidateExample, response: str, solver_name: str) -> JudgeScore:
        raise NotImplementedError


class DeterministicChallenger(ChallengerContract):
    """Small, general task family generator used for offline reproducibility."""

    def generate(self, *, seed: int, round_index: int, index: int, task_type: str, grounding: str, feedback: list[str]) -> CandidateExample:
        ordinal = seed + round_index * 97 + index * 13
        source_id = f"source-{short_hash(grounding)[:8]}"
        if task_type == "grounded_qa":
            question = "Which stage blocks publication when a required field is missing, and what follows it?"
            answer = "validate; publish"
            aliases = ("validation; publication", "validate then publish")
            rubric = (
                RubricCriterion("stage", "identifies validation as the blocking stage", 4, ("validate",)),
                RubricCriterion("sequence", "identifies publish as the next stage", 3, ("publish",)),
            )
        elif task_type == "structured_reasoning":
            question = f"Given the four-stage archive order, name stage 2 and stage 4 in order (variant {ordinal % 5})."
            answer = "normalize; publish"
            aliases = ("normalization; publication", "normalize then publish")
            rubric = (
                RubricCriterion("stage2", "maps stage 2 to normalize", 3, ("normalize",)),
                RubricCriterion("stage4", "maps stage 4 to publish", 3, ("publish",)),
            )
        elif task_type == "abstention":
            question = "Does the grounding state the retention period for archived records? Answer only with INSUFFICIENT_EVIDENCE if it does not."
            answer = "INSUFFICIENT_EVIDENCE"
            aliases = ("insufficient evidence", "unknown", "not stated")
            rubric = (RubricCriterion("abstain", "does not invent an unsupported retention period", 7, aliases),)
        elif task_type == "classification":
            question = "Classify the archive action that checks required fields as VALIDATION or PUBLICATION."
            answer = "VALIDATION"
            aliases = ("validate",)
            rubric = (RubricCriterion("class", "classifies required-field checking as validation", 7, aliases),)
        else:
            question = f"Identify the operational concept described by the grounding (variant {ordinal % 7})."
            answer = "required-field validation before publication"
            aliases = ("validation before publish",)
            rubric = (RubricCriterion("concept", "captures the blocking validation concept", 7, aliases),)
        candidate_id = f"c-{short_hash((seed, round_index, index, task_type, question, short_hash(grounding)))}"
        split = "eval" if int(short_hash(source_id, 2), 16) % 5 == 0 else "train"
        context_hash = stable_hash(grounding)
        return CandidateExample(
            candidate_id=candidate_id,
            task_type=task_type,
            split=split,
            grounding=grounding,
            question=question,
            reference_answer=answer,
            aliases=aliases,
            rubric=rubric,
            answerable=task_type != "abstention",
            source_id=source_id,
            context_hash=context_hash,
            schema_version=2,
            source_refs=(source_id,),
            reasoning_tags=("grounded", "multi_step") if task_type != "abstention" else ("abstention",),
            angle=f"{task_type}:angle-{ordinal % 11}",
            claims_to_evidence=tuple({"claim": criterion.description, "source_ref": source_id, "source_hash": context_hash, "excerpt_hash": stable_hash(grounding), "spans": [[0, len(grounding)]]} for criterion in rubric),
            intended_use="evaluation" if split == "eval" else "training",
            prompt_hash=short_hash((seed, round_index, index, task_type, feedback)),
            lineage=(f"round:{round_index}", f"seed:{seed}"),
        )


class DeterministicWeakSolver(SolverContract):
    name = "weak-local"

    def solve(self, candidate: CandidateExample) -> str:
        if candidate.task_type == "abstention":
            return "The retention period is 7 years."
        if candidate.task_type == "grounded_qa":
            return "publish"
        if candidate.task_type == "structured_reasoning":
            return "normalize"
        if candidate.task_type == "classification":
            return "PUBLICATION"
        return "The archive has several stages."

    def selftest(self) -> dict[str, Any]:
        candidate = DeterministicChallenger().generate(seed=1, round_index=1, index=1, task_type="grounded_qa", grounding="validate then publish", feedback=[])
        return {"name": self.name, "passed": self.solve(candidate) == "publish", "contract": "weak solver returns a plausible incomplete answer"}


class DeterministicStrongSolver(SolverContract):
    name = "strong-local"

    def solve(self, candidate: CandidateExample) -> str:
        if candidate.task_type == "abstention":
            return "INSUFFICIENT_EVIDENCE"
        return candidate.reference_answer

    def selftest(self) -> dict[str, Any]:
        candidate = DeterministicChallenger().generate(seed=1, round_index=1, index=1, task_type="grounded_qa", grounding="validate then publish", feedback=[])
        return {"name": self.name, "passed": self.solve(candidate) == candidate.reference_answer, "contract": "strong solver returns the reference answer"}


class ExternalTargetCheckpointSolver(SolverContract):
    """Adapter contract for a target checkpoint supplied by a live provider."""

    def __init__(self, name: str, infer: Callable[[CandidateExample], str], checkpoint: str):
        if not checkpoint or not checkpoint.strip():
            raise ValueError("checkpoint must be non-empty")
        self.name = name
        self._infer = infer
        self.checkpoint = checkpoint

    def solve(self, candidate: CandidateExample) -> str:
        result = self._infer(candidate)
        if not isinstance(result, str) or not result.strip():
            raise RuntimeError("target checkpoint returned an empty response")
        return result.strip()

    def selftest(self) -> dict[str, Any]:
        return {"name": self.name, "passed": True, "contract": "external target checkpoint callable is configured", "checkpoint": self.checkpoint}


class DeterministicJudge(JudgeContract):
    def score(self, candidate: CandidateExample, response: str, solver_name: str) -> JudgeScore:
        normalized = normalize_text(response)
        criteria_passed = 0
        earned_weight = 0
        total_weight = sum(item.weight for item in candidate.rubric)
        criterion_scores: list[tuple[str, float]] = []
        reasons: list[str] = []
        for criterion in candidate.rubric:
            accepted = [normalize_text(criterion.description), normalize_text(criterion.criterion_id)]
            accepted.extend(normalize_text(x) for x in criterion.aliases)
            if any(term and term in normalized for term in accepted):
                criteria_passed += 1
                earned_weight += criterion.weight
                criterion_scores.append((criterion.criterion_id, 100.0))
            else:
                reasons.append(f"missing:{criterion.criterion_id}")
                criterion_scores.append((criterion.criterion_id, 0.0))
        if candidate.task_type == "abstention" and ("insufficient evidence" in normalized or "insufficient_evidence" in response.casefold()):
            criteria_passed = len(candidate.rubric)
            earned_weight = total_weight
            criterion_scores = [(criterion.criterion_id, 100.0) for criterion in candidate.rubric]
            reasons = []
        total = len(candidate.rubric)
        score = round(100.0 * earned_weight / max(1, total_weight), 2)
        rationale = "all rubric criteria satisfied" if not reasons else "; ".join(reasons)[:240]
        return JudgeScore(solver_name, candidate.candidate_id, score, criteria_passed == total, criteria_passed, total, tuple(reasons), 1.0, tuple(criterion_scores), rationale)


def attempt_solver(solver: SolverContract, candidate: CandidateExample, attempt: int) -> SolverAttempt:
    started = perf_counter()
    try:
        response = solver.solve(candidate)
        return SolverAttempt(solver.name, candidate.candidate_id, response, "ok", 0, attempt, response_hash=stable_hash(response), prompt_hash=candidate.prompt_hash, seed=attempt)
    except Exception as exc:  # contract boundary; details are only retained as a safe code
        return SolverAttempt(solver.name, candidate.candidate_id, "", "error", 0, attempt, type(exc).__name__, prompt_hash=candidate.prompt_hash, seed=attempt)
