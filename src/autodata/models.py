"""Serializable domain contracts for the engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class RubricCriterion:
    criterion_id: str
    description: str
    weight: int
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class SolverProfile:
    task_type: str
    provider: str
    model: str
    temperature: float = 0.0
    seed: int = 0
    token_budget: int = 0
    privileged_context: bool = False
    tools: tuple[str, ...] = ()
    retry_policy: str = "bounded"


@dataclass(frozen=True)
class CandidateExample:
    candidate_id: str
    task_type: str
    split: str
    grounding: str
    question: str
    reference_answer: str
    aliases: tuple[str, ...]
    rubric: tuple[RubricCriterion, ...]
    answerable: bool = True
    source_id: str = "source-0"
    context_hash: str = ""
    schema_version: int = 1
    source_refs: tuple[str, ...] = ()
    reasoning_tags: tuple[str, ...] = ()
    angle: str = ""
    claims_to_evidence: tuple[dict[str, Any], ...] = ()
    intended_use: str = "training"
    prompt_hash: str = ""
    lineage: tuple[str, ...] = ()


@dataclass(frozen=True)
class SolverAttempt:
    solver: str
    candidate_id: str
    response: str
    status: str
    latency_ms: int
    attempt: int = 1
    error_code: str | None = None
    provider: str = "deterministic"
    model: str = "local-fixture"
    prompt_hash: str = ""
    temperature: float = 0.0
    seed: int = 0
    token_budget: int = 0
    tools: tuple[str, ...] = ()
    privileged_context: bool = False
    retry_policy: str = "bounded"
    response_hash: str = ""


@dataclass(frozen=True)
class JudgeScore:
    solver: str
    candidate_id: str
    score: float
    passed: bool
    criteria_passed: int
    criteria_total: int
    reasons: tuple[str, ...] = ()
    confidence: float = 1.0
    criterion_scores: tuple[tuple[str, float], ...] = ()
    rationale: str = ""
    judge_version: str = "judge-v2"


@dataclass(frozen=True)
class EvidenceRef:
    stage: str
    candidate_id: str
    rule: str
    artifact_hash: str
    source_hash: str = ""
    source_revision: str = ""
    spans: tuple[tuple[int, int], ...] = ()
    excerpt_hash: str = ""
    lineage: tuple[str, ...] = ()
    verifier_version: str = "1"


@dataclass(frozen=True)
class FailureYield:
    failure_id: str
    candidate_id: str
    category: str
    yield_value: float
    feedback: str
    evidence: tuple[EvidenceRef, ...]


FailureDigest = FailureYield


@dataclass
class CandidateResult:
    candidate: CandidateExample
    quality: dict[str, Any]
    weak_attempts: list[SolverAttempt] = field(default_factory=list)
    strong_attempts: list[SolverAttempt] = field(default_factory=list)
    weak_score: JudgeScore | None = None
    strong_score: JudgeScore | None = None
    accepted: bool = False
    failures: list[FailureYield] = field(default_factory=list)


@dataclass(frozen=True)
class RoundReport:
    round_index: int
    input_hash: str
    status: str
    generated: int
    quality_passed: int
    evaluated: int
    accepted: int
    rejected: int
    failure_categories: dict[str, int]
    learnings: tuple[str, ...]
    artifact_hash: str


@dataclass(frozen=True)
class RunConfig:
    mode: str = "deterministic"
    seed: int = 17
    rounds: int = 3
    candidates_per_round: int = 6
    solver_votes: int = 3
    max_workers: int = 4
    max_retries: int = 2
    task_mix: tuple[str, ...] = ("grounded_qa", "structured_reasoning", "abstention")
    output_dir: str = "outputs/runs"
    grounding_text: str = "The Delta Archive uses four stages: ingest, normalize, validate, and publish. Validation blocks publication when a required field is missing."
    run_id: str | None = None
    weak_model: str | None = None
    strong_model: str | None = None
    challenger_model: str | None = None
    judge_model: str | None = None
    base_url: str = "https://openrouter.ai/api/v1"
    target_checkpoint: str | None = None
    timeout_seconds: float = 45.0
    policy_name: str = "local_replay_v1"
    budget_units: float = 100000.0
    source_revision: str = "fixture-v1"
    license_id: str = "MIT"
    diversity_min_tasks: int = 1
    concentration_max: float = 1.0

    def validate(self) -> None:
        if self.mode not in {"deterministic", "local", "live"}:
            raise ValueError("mode must be deterministic, local, or live")
        if self.rounds < 1 or self.rounds > 100:
            raise ValueError("rounds must be between 1 and 100")
        if self.candidates_per_round < 1 or self.candidates_per_round > 1000:
            raise ValueError("candidates_per_round must be between 1 and 1000")
        if self.solver_votes < 1 or self.solver_votes > 9:
            raise ValueError("solver_votes must be between 1 and 9")
        if self.max_workers < 1 or self.max_workers > 64:
            raise ValueError("max_workers must be between 1 and 64")
        if self.max_retries < 0 or self.max_retries > 5:
            raise ValueError("max_retries must be between 0 and 5")
        if not self.task_mix:
            raise ValueError("task_mix must not be empty")
        if self.mode in {"local", "live"} and not self.target_checkpoint:
            raise ValueError("local/live mode requires target_checkpoint for the external solver contract")
        if self.budget_units <= 0:
            raise ValueError("budget_units must be positive")
        if not self.source_revision.strip() or not self.license_id.strip():
            raise ValueError("source revision and license must be explicit")
        if self.diversity_min_tasks < 1:
            raise ValueError("diversity_min_tasks must be positive")
        if not 0 < self.concentration_max <= 1:
            raise ValueError("concentration_max must be in (0,1]")

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)
