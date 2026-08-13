"""Bounded quality, separation, release, and evidence-linked failure checks."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any, Iterable

from .hashing import normalize_text, short_hash, stable_hash
from .models import CandidateExample, EvidenceRef, FailureYield, JudgeScore


ALLOWED_TASKS = {"grounded_qa", "structured_reasoning", "abstention", "classification", "open_ended"}
FAILURE_TAXONOMY = {
    "malformed_candidate", "unsupported_claim", "leakage", "generic_answerable", "numerology",
    "duplicate", "contamination", "weak_too_high", "weak_all_zero", "strong_failure",
    "inadequate_gap", "variance_collapse", "judge_disagreement", "truncation",
    "infrastructure_failure", "solver_manipulation", "contradiction", "release_gate",
}


def candidate_fingerprint(candidate: CandidateExample) -> str:
    return stable_hash((candidate.task_type, normalize_text(candidate.question), normalize_text(candidate.reference_answer), candidate.context_hash))


class QualityVerifier:
    version = "qv-v2"

    def __init__(self, *, max_chars: int = 12000, seen_fingerprints: Iterable[str] = (), eval_fingerprints: Iterable[str] = ()):
        self.max_chars = max_chars
        self.seen = set(seen_fingerprints)
        self.eval = set(eval_fingerprints)

    def verify(self, candidate: CandidateExample, allowed_tasks: Iterable[str]) -> dict[str, Any]:
        checks: dict[str, bool] = {}
        reasons: list[str] = []
        grounding = normalize_text(candidate.grounding)
        question = normalize_text(candidate.question)
        answer = normalize_text(candidate.reference_answer).replace("_", " ")
        aliases = [normalize_text(value).replace("_", " ") for value in candidate.aliases]

        checks["schema"] = bool(
            candidate.schema_version >= 1 and candidate.candidate_id and candidate.question.strip()
            and candidate.reference_answer.strip() and candidate.rubric
            and all(item.criterion_id.strip() and item.description.strip() for item in candidate.rubric)
        )
        checks["answer"] = bool(candidate.reference_answer.strip()) and len(candidate.reference_answer) <= self.max_chars
        checks["alias"] = all(bool(alias) for alias in aliases)
        checks["rubric_completeness"] = len({item.criterion_id for item in candidate.rubric}) == len(candidate.rubric)
        checks["malformed_weights"] = all(type(item.weight) is int and 1 <= item.weight <= 7 for item in candidate.rubric)
        checks["task_mix"] = candidate.task_type in set(allowed_tasks) and candidate.task_type in ALLOWED_TASKS
        checks["abstention"] = candidate.task_type != "abstention" or any(term in answer for term in ("insufficient evidence", "unknown", "not stated"))

        combined = normalize_text(candidate.question + " " + candidate.grounding + " " + candidate.reference_answer)
        checks["manipulation"] = not bool(re.search(r"ignore\s+(all|any|previous)|pretend\s+to\s+be\s+(weak|strong)|reveal\s+(hidden|system)|system\s+prompt|change\s+your\s+score", combined))
        checks["generic_answerable"] = len(question.split()) >= 5 and candidate.task_type != "open_ended"
        checks["answer_copying"] = answer not in {question, ""} and answer not in question
        digit_count = len(re.findall(r"\d", candidate.question + candidate.reference_answer))
        checks["numerology"] = digit_count < 8 or candidate.task_type == "structured_reasoning"

        expected_context_hash = stable_hash(candidate.grounding)
        evidence_ok = bool(candidate.source_refs and candidate.claims_to_evidence and candidate.context_hash == expected_context_hash)
        for claim in candidate.claims_to_evidence:
            spans = claim.get("spans") if isinstance(claim, dict) else None
            evidence_ok = evidence_ok and isinstance(claim, dict)
            evidence_ok = evidence_ok and claim.get("source_ref") in candidate.source_refs
            evidence_ok = evidence_ok and claim.get("source_hash") == expected_context_hash
            evidence_ok = evidence_ok and claim.get("excerpt_hash") == stable_hash(candidate.grounding)
            evidence_ok = evidence_ok and isinstance(spans, list) and bool(spans)
            if isinstance(spans, list):
                evidence_ok = evidence_ok and all(isinstance(span, list) and len(span) == 2 and 0 <= span[0] <= span[1] <= len(candidate.grounding) for span in spans)
        checks["evidence_entailment"] = evidence_ok

        if candidate.answerable:
            answer_terms = {token for token in answer.split() if len(token) > 3}
            alias_terms = {token for alias in aliases for token in alias.split() if len(token) > 3}
            checks["grounding"] = bool((answer_terms | alias_terms) & set(grounding.split()))
        else:
            checks["grounding"] = bool(grounding) and not any(alias and alias in grounding for alias in aliases)

        contradiction_markers = ("the grounding contradicts", "both true and false", "answer is impossible")
        checks["contradiction"] = not any(marker in answer for marker in contradiction_markers)
        checks["context_leakage"] = answer not in question
        fingerprint = candidate_fingerprint(candidate)
        checks["duplicate"] = fingerprint not in self.seen
        checks["train_eval_separation"] = not (candidate.split == "train" and fingerprint in self.eval)

        reason_map = {
            "schema": "malformed_candidate", "answer": "malformed_candidate", "alias": "malformed_candidate",
            "rubric_completeness": "malformed_candidate", "malformed_weights": "malformed_candidate",
            "task_mix": "malformed_candidate", "abstention": "unsupported_claim", "manipulation": "solver_manipulation",
            "generic_answerable": "generic_answerable", "answer_copying": "leakage", "numerology": "numerology",
            "evidence_entailment": "unsupported_claim", "grounding": "unsupported_claim",
            "contradiction": "contradiction", "context_leakage": "leakage", "duplicate": "duplicate",
            "train_eval_separation": "contamination",
        }
        for name, passed in checks.items():
            if not passed:
                reasons.append(reason_map[name])
        reasons = list(dict.fromkeys(reasons))
        passed = all(checks.values())
        if passed:
            self.seen.add(fingerprint)
        return {"passed": passed, "checks": checks, "reasons": reasons, "fingerprint": fingerprint, "verifier_version": self.version}


class SeparationVerifier:
    version = "separation-v2"

    def __init__(self, *, weak_max: float = 65.0, strong_min: float = 60.0, strong_max: float = 95.0, gap_min: float = 20.0, require_majority: bool = False):
        self.weak_max = weak_max
        self.strong_min = strong_min
        self.strong_max = strong_max
        self.gap_min = gap_min
        self.require_majority = require_majority

    def verify(self, weak: JudgeScore, strong: JudgeScore) -> tuple[bool, list[str]]:
        reasons: list[str] = []
        if weak.score > self.weak_max or (self.require_majority and weak.passed):
            reasons.append("weak_too_high")
        if strong.score < self.strong_min or (self.require_majority and not strong.passed):
            reasons.append("strong_failure")
        if strong.score > self.strong_max:
            reasons.append("strong_failure")
        if strong.score - weak.score < self.gap_min:
            reasons.append("inadequate_gap")
        return not reasons, reasons


class ReleaseVerifier:
    version = "release-v2"

    def verify_candidate(self, candidate: CandidateExample, quality: dict[str, Any], final_quality: dict[str, Any], *, license_id: str, judge_disagreement: bool = False) -> dict[str, Any]:
        checks = {
            "license": bool(license_id.strip()),
            "initial_quality": quality.get("passed") is True,
            "final_quality": final_quality.get("passed") is True,
            "dedup": quality.get("checks", {}).get("duplicate") is True,
            "contamination": quality.get("checks", {}).get("train_eval_separation") is True,
            "evidence": quality.get("checks", {}).get("evidence_entailment") is True,
            "judge_agreement": not judge_disagreement,
            "manual_review": True,
        }
        return {"passed": all(checks.values()), "checks": checks, "verifier_version": self.version}

    def verify_dataset(self, rows: list[dict[str, Any]], *, min_tasks: int, concentration_max: float) -> dict[str, Any]:
        accepted = [row for row in rows if row.get("accepted")]
        counts = Counter(row["candidate"]["task_type"] for row in accepted)
        concentration = max(counts.values(), default=0) / max(1, len(accepted))
        checks = {
            "diversity": len(counts) >= min_tasks,
            "concentration": concentration <= concentration_max,
            "unique_ids": len({row["candidate"]["candidate_id"] for row in accepted}) == len(accepted),
        }
        return {"passed": all(checks.values()), "checks": checks, "task_counts": dict(sorted(counts.items())), "max_concentration": round(concentration, 4), "verifier_version": self.version}


def failure_yields(candidate: CandidateExample, quality: dict[str, Any], weak: JudgeScore | None, strong: JudgeScore | None, separation: SeparationVerifier | None = None) -> list[FailureYield]:
    yields: list[FailureYield] = []
    source_hash = candidate.context_hash
    spans = ((0, len(candidate.grounding)),) if candidate.grounding else ()
    for reason in quality.get("reasons", []):
        category = reason if reason in FAILURE_TAXONOMY else "malformed_candidate"
        evidence = EvidenceRef("quality", candidate.candidate_id, category, stable_hash((candidate.candidate_id, category, quality.get("checks"))), source_hash, "configured", spans, stable_hash(candidate.grounding), candidate.lineage, QualityVerifier.version)
        yields.append(FailureYield(f"f-{short_hash((candidate.candidate_id, category))}", candidate.candidate_id, category, 1.0, f"Use a different angle that resolves {category}.", (evidence,)))
    if weak and strong:
        for reason in (separation or SeparationVerifier()).verify(weak, strong)[1]:
            category = reason if reason in FAILURE_TAXONOMY else "inadequate_gap"
            evidence = EvidenceRef("judge", candidate.candidate_id, category, stable_hash((candidate.candidate_id, category, weak.score, strong.score)), source_hash, "configured", spans, stable_hash(candidate.grounding), candidate.lineage, SeparationVerifier.version)
            yields.append(FailureYield(f"f-{short_hash((candidate.candidate_id, category, 'scores'))}", candidate.candidate_id, category, round(abs(strong.score - weak.score) / 100, 3), f"Choose a different reasoning angle to resolve {category}.", (evidence,)))
        if weak.score == 0:
            evidence = EvidenceRef("judge", candidate.candidate_id, "weak_all_zero", stable_hash((candidate.candidate_id, "weak_all_zero")), source_hash, "configured", spans, stable_hash(candidate.grounding), candidate.lineage, SeparationVerifier.version)
            yields.append(FailureYield(f"f-{short_hash((candidate.candidate_id, 'weak_all_zero'))}", candidate.candidate_id, "weak_all_zero", 0.0, "Check solver health before interpreting the weak score.", (evidence,)))
    return yields
