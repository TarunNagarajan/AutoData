"""Authoritative orchestrator for generation, gates, recovery, and release."""

from __future__ import annotations

import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config import with_run_id
from .contracts import ChallengerContract, DeterministicChallenger, DeterministicJudge, DeterministicStrongSolver, DeterministicWeakSolver, JudgeContract, SolverContract, attempt_solver
from .hashing import redact, sha256_bytes, stable_hash
from .models import CandidateExample, CandidateResult, EvidenceRef, FailureYield, JudgeScore, RoundReport, RubricCriterion, RunConfig
from .policies import get_policy
from .providers import LiveChallenger, LiveJudge, OpenRouterProvider
from .registry import RunRegistry
from .state_machine import LifecycleState
from .storage import ArtifactStore, LockedDedupQueue
from .verifier import QualityVerifier, ReleaseVerifier, SeparationVerifier, candidate_fingerprint, failure_yields


ENGINE_VERSION = "0.2.0"


class AutoDataEngine:
    """Deterministic code owns the state machine; model components cannot bypass gates."""

    def __init__(self, config: RunConfig, *, challenger: ChallengerContract | None = None, weak_solver: SolverContract | None = None, strong_solver: SolverContract | None = None, judge: JudgeContract | None = None):
        config.validate()
        self.config = config
        self.run_id = config.run_id or self.deterministic_run_id(config)
        self.config = with_run_id(config, self.run_id)
        self.run_path = Path(config.output_dir) / self.run_id
        self.store = ArtifactStore(self.run_path)
        if config.mode in {"local", "live"} and not any((challenger, weak_solver, strong_solver, judge)):
            if not config.challenger_model or not config.weak_model or not config.judge_model:
                raise ValueError("local/live mode requires challenger, weak, and judge models")
            provider = OpenRouterProvider.for_mode(
                config.mode, base_url=config.base_url, timeout=config.timeout_seconds,
                models={"challenger": config.challenger_model, "judge": config.judge_model, "target": config.target_checkpoint},
                intent_recorder=self._record_provider_intent,
            )
            challenger = LiveChallenger(provider, config.challenger_model)
            weak_solver = provider.target_solver(config.weak_model, role_name="weak")
            strong_solver = provider.target_solver(config.target_checkpoint or "", role_name="strong")
            judge = LiveJudge(provider, config.judge_model, reference_visible=config.policy_name not in {"cs_gap_v3", "cs_meta_v3"})
        self.challenger = challenger or DeterministicChallenger()
        self.weak_solver = weak_solver or DeterministicWeakSolver()
        self.strong_solver = strong_solver or DeterministicStrongSolver()
        self.judge = judge or DeterministicJudge()
        self.policy = get_policy(config.policy_name)
        self.separation = SeparationVerifier(
            weak_max=self.policy.weak_max, strong_min=self.policy.strong_min,
            strong_max=self.policy.strong_max, gap_min=self.policy.gap_min,
            require_majority=config.policy_name == "verifiable_majority",
        )
        self.release_verifier = ReleaseVerifier()
        self.quality = QualityVerifier()
        self.eval_fingerprints: set[str] = set()
        self.transition_hook = None
        self._owner: str | None = None
        self._fence: int | None = None
        self._provider_attempts = 0
        self.store.ledger.configure_budget(self.run_id, config.budget_units)

    def _record_provider_intent(self, intent_key: str, role: str, request_hash: str, status: str) -> None:
        created = self.store.ledger.persist_intent(intent_key, self.run_id, role=role, request_hash=request_hash, status=status)
        if not created:
            self.store.ledger.update_intent_status(intent_key, status)

    @staticmethod
    def software_fingerprint() -> str:
        package = Path(__file__).resolve().parent
        files = {path.name: sha256_bytes(path.read_bytes()) for path in sorted(package.glob("*.py"))}
        return stable_hash({"engine": ENGINE_VERSION, "files": files})

    @classmethod
    def deterministic_run_id(cls, config: RunConfig) -> str:
        payload = config.as_dict().copy()
        payload.pop("run_id", None)
        payload.pop("output_dir", None)
        payload["grounding_text"] = stable_hash(payload["grounding_text"])
        payload["software_fingerprint"] = cls.software_fingerprint()
        return "ad-" + stable_hash(payload)[:16]

    def _stable_config(self) -> dict[str, Any]:
        value = self.config.as_dict().copy()
        value["output_dir"] = "<runtime-output>"
        value["grounding_text"] = "<omitted; see source_hashes>"
        return value

    def preflight(self) -> dict[str, Any]:
        self.run_path.parent.mkdir(parents=True, exist_ok=True)
        checks = {
            "mode_valid": self.config.mode in {"deterministic", "local", "live"},
            "output_directory": self.run_path.parent.exists(),
            "task_mix": bool(self.config.task_mix),
            "safety_config_boundary": "OPENROUTER_API_KEY" not in json.dumps(self.config.as_dict()),
            "solver_contracts": all(hasattr(item, "solve") for item in (self.weak_solver, self.strong_solver)),
            "policy": self.policy.name == self.config.policy_name,
            "sqlite_wal": self.store.ledger.status().get("journal_mode") == "WAL",
            "deterministic_no_network": self.config.mode != "deterministic" or type(self.challenger) is DeterministicChallenger,
        }
        result = {"status": "ok" if all(checks.values()) else "failed", "run_id": self.run_id, "checks": checks}
        self.store.write_json("preflight.json", result, safe=True)
        self.store.append_event({"event": "preflight", **result})
        return result

    def selftest(self) -> dict[str, Any]:
        tests = [self.weak_solver.selftest(), self.strong_solver.selftest()]
        candidate = self._generate_candidate(0, 0, "grounded_qa", [])
        quality = QualityVerifier().verify(candidate, self.config.task_mix)
        tests.append({"name": "quality-verifier", "passed": quality["passed"], "checks": quality["checks"]})
        result = {"status": "ok" if all(item.get("passed") for item in tests) else "failed", "run_id": self.run_id, "tests": tests}
        self.store.write_json("selftest.json", result, safe=True)
        self.store.append_event({"event": "selftest", **result})
        return result

    def run(self) -> dict[str, Any]:
        prior = self.store.read_json("summary.json")
        if prior and prior.get("status") == "complete":
            from .dataset import verify_manifest
            if verify_manifest(self.run_path)["status"] == "ok":
                return prior
        owner = f"worker:{os.getpid()}:{threading.get_ident()}"
        fence = self.store.ledger.acquire_lease(f"run:{self.run_id}", owner, ttl_seconds=120)
        if fence is None:
            raise RuntimeError("run_lease_unavailable")
        self._owner, self._fence = owner, fence
        reports: list[RoundReport] = []
        all_rows: list[dict[str, Any]] = []
        feedback: list[str] = []
        try:
            preflight = self.preflight()
            selftest = self.selftest()
            if preflight["status"] != "ok" or selftest["status"] != "ok":
                raise RuntimeError("preflight_or_selftest_failed")
            self.store.write_json("run-plan.json", self._run_plan(), safe=True)
            self.store.ledger.register_run(self.run_id, "running", stable_hash(self._stable_config()))
            self.store.append_event({"event": "run_started", "run_id": self.run_id, "config_hash": stable_hash(self._stable_config())})
            for round_index in range(self.config.rounds):
                if self.store.path("cancelled.json").exists():
                    raise RuntimeError("run_cancelled")
                if not self.store.ledger.renew_lease(f"run:{self.run_id}", owner, fence, 120):
                    raise RuntimeError("run_lease_lost")
                cached = self._load_completed_round(round_index)
                if cached:
                    report, feedback, rows = cached
                    self._rehydrate(rows, round_index)
                else:
                    self.store.ledger.reset_round(self.run_id, round_index)
                    self._clear_round_files(round_index)
                    try:
                        report, feedback, rows = self._run_round(round_index, feedback)
                    except Exception:
                        self.store.ledger.reset_round(self.run_id, round_index)
                        self._clear_round_files(round_index)
                        raise
                reports.append(report)
                all_rows.extend(rows)
            dataset_release = self.release_verifier.verify_dataset(
                all_rows, min_tasks=self.config.diversity_min_tasks, concentration_max=self.config.concentration_max
            )
            summary = self._summary(reports, dataset_release)
            self.store.write_json("summary.json", summary, safe=True)
            self.store.write_json("telemetry.json", {
                "schema_version": 2, "run_id": self.run_id, "rounds": len(reports),
                "generated": summary["generated"], "evaluated": summary["evaluated"],
                "accepted": summary["accepted"], "provider_attempts": self._provider_attempts,
                "budget": self.store.ledger.budget_status(self.run_id),
                "failure_categories": summary["failure_categories"], "raw_requests": "omitted",
            }, safe=True)
            self.store.append_event({"event": "run_completed", "run_id": self.run_id, "summary_hash": stable_hash(summary)})
            manifest = self.store.finalize_manifest(self._manifest_base())
            summary["artifact_root_sha256"] = manifest["artifact_root_sha256"]
            # Summary participates in the root; expose the digest through manifest/report, not by rewriting it.
            self.store.ledger.register_run(self.run_id, "complete", json.dumps(summary, sort_keys=True))
            RunRegistry(Path(self.config.output_dir).parent).register(summary)
            return self.store.read_json("summary.json")
        except Exception:
            self.store.ledger.register_run(self.run_id, "failed", stable_hash(self._stable_config()))
            raise
        finally:
            self.store.ledger.release_lease(f"run:{self.run_id}", owner, fence)
            self._owner = self._fence = None

    def _run_plan(self) -> dict[str, Any]:
        return {
            "schema_version": 2, "run_id": self.run_id, "config_hash": stable_hash(self._stable_config()),
            "software_fingerprint": self.software_fingerprint(), "source_hash": stable_hash(self.config.grounding_text),
            "source_revision": self.config.source_revision, "policy": self.policy.name,
            "classification": {"orchestrator_loop": "PF", "recovery_and_integrity": "EE"},
        }

    def _manifest_base(self) -> dict[str, Any]:
        return {
            "schema_version": 2, "run_id": self.run_id, "engine_version": ENGINE_VERSION,
            "software_fingerprint": self.software_fingerprint(),
            "policy": {"name": self.policy.name, "paper_faithful": self.policy.paper_faithful, "version": "policy-v2"},
            "config": self._stable_config(), "config_hash": stable_hash(self._stable_config()),
            "source_hashes": {"grounding": stable_hash(self.config.grounding_text), "revision": self.config.source_revision},
            "provider_resolution": {"mode": self.config.mode, "weak": self.weak_solver.name, "strong": self.strong_solver.name, "judge": type(self.judge).__name__},
            "params": {"seed": self.config.seed, "rounds": self.config.rounds, "votes": self.config.solver_votes, "workers": self.config.max_workers, "retry_limit": self.config.max_retries},
            "classification": {"data_scientist_loop": "PF", "challenger_solver_judge": "PF", "leases_budgets_integrity": "EE"},
            "omissions": ["raw prompts", "secrets", "private provider payloads", "hidden chain-of-thought"],
        }

    def _generate_candidate(self, round_index: int, index: int, task_type: str, feedback: list[str]) -> CandidateExample:
        return self.challenger.generate(seed=self.config.seed, round_index=round_index, index=index, task_type=task_type, grounding=self.config.grounding_text, feedback=feedback)

    def _load_completed_round(self, round_index: int) -> tuple[RoundReport, list[str], list[dict[str, Any]]] | None:
        checkpoint = self.store.read_json(f"round-{round_index:03d}.json")
        rows = self.store.read_json(f"round-{round_index:03d}.candidates.json")
        if not isinstance(checkpoint, dict) or not isinstance(rows, list) or checkpoint.get("status") != "complete":
            return None
        check = dict(checkpoint)
        recorded = check.pop("checkpoint_hash", None)
        if recorded != stable_hash(check) or checkpoint.get("candidates_hash") != stable_hash(rows):
            return None
        try:
            report = RoundReport(**checkpoint["report"])
        except (KeyError, TypeError):
            return None
        return report, list(checkpoint.get("learnings", [])), rows

    def _rehydrate(self, rows: list[dict[str, Any]], round_index: int) -> None:
        assert self._owner is not None and self._fence is not None
        transitions = self.store.read_json(f"round-{round_index:03d}.transitions.json") or []
        transitions_by_candidate: dict[str, list[dict[str, Any]]] = {}
        for transition in transitions:
            transitions_by_candidate.setdefault(str(transition["candidate_id"]), []).append(transition)
        for row in rows:
            quality = row.get("quality", {})
            fingerprint = quality.get("fingerprint")
            candidate = row.get("candidate", {})
            if quality.get("passed") and fingerprint:
                self.quality.seen.add(fingerprint)
                if candidate.get("split") == "eval":
                    self.eval_fingerprints.add(fingerprint)
                self.store.ledger.claim_fingerprint(self.run_id, fingerprint, candidate.get("split", "train"), candidate.get("source_id", ""), candidate.get("candidate_id", ""))
            candidate_id = str(candidate.get("candidate_id", ""))
            if candidate_id and self.store.ledger.candidate_state(self.run_id, candidate_id) is None:
                self.store.ledger.initialize_candidate(self.run_id, candidate_id, round_index, self._owner, self._fence)
                for name, gate in row.get("gates", {}).items():
                    self.store.ledger.record_gate(run_id=self.run_id, candidate_id=candidate_id, gate_name=name, payload=gate["payload"], artifact_hash=gate["artifact_hash"], owner=self._owner, fence=self._fence)
                for transition in transitions_by_candidate.get(candidate_id, []):
                    gate = row.get("gates", {}).get(transition.get("gate_name"))
                    self.store.ledger.advance_candidate(
                        run_id=self.run_id, candidate_id=candidate_id, round_index=round_index,
                        source=LifecycleState(transition["source"]), destination=LifecycleState(transition["destination"]),
                        owner=self._owner, fence=self._fence, gate_name=transition.get("gate_name"),
                        gate_payload=gate["payload"] if gate else None,
                        artifact_hash=gate["artifact_hash"] if gate else transition["artifact_hash"],
                    )
            if row.get("attempts"):
                reservation_id = f"candidate:{candidate_id}"
                self.store.ledger.reserve_budget(self.run_id, 1.0, reservation_id)
                self.store.ledger.consume_budget(self.run_id, 1.0, reservation_id)
            self._provider_attempts += int(row.get("provider_attempts", 0))

    def _clear_round_files(self, round_index: int) -> None:
        prefix = f"round-{round_index:03d}"
        for suffix in (".json", ".report.json", ".candidates.json", ".failures.json", ".transitions.json"):
            path = self.store.path(prefix + suffix)
            if path.exists():
                if suffix == ".json":
                    try:
                        json.loads(path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        continue
                path.unlink()

    def _run_round(self, round_index: int, feedback: list[str]) -> tuple[RoundReport, list[str], list[dict[str, Any]]]:
        input_hash = stable_hash({"run_id": self.run_id, "round": round_index, "feedback": feedback, "task_mix": self.config.task_mix})
        queue = LockedDedupQueue()
        for index in range(self.config.candidates_per_round):
            task_type = self.config.task_mix[(round_index * self.config.candidates_per_round + index) % len(self.config.task_mix)]
            queue.put(f"{round_index}:{index}:{task_type}", (index, task_type))
        candidates: list[CandidateExample] = []
        with ThreadPoolExecutor(max_workers=self.config.max_workers) as pool:
            futures = [pool.submit(self._generate_candidate, round_index, index, task_type, feedback) for _, (index, task_type) in self._drain_queue(queue)]
            for future in as_completed(futures):
                candidates.append(future.result())
        candidates.sort(key=lambda item: item.candidate_id)
        verifier = QualityVerifier(seen_fingerprints=self.quality.seen, eval_fingerprints=self.eval_fingerprints)
        quality_results: list[tuple[CandidateExample, dict[str, Any]]] = []
        rejected: list[CandidateResult] = []
        accepted_quality: list[tuple[CandidateExample, dict[str, Any]]] = []
        for candidate in candidates:
            self._initialize(candidate, round_index)
            self._advance(candidate, round_index, LifecycleState.READY, LifecycleState.CHALLENGE, "challenge", {"passed": True, "angle": candidate.angle})
            self._advance(candidate, round_index, LifecycleState.CHALLENGE, LifecycleState.VERIFY)
            quality = verifier.verify(candidate, self.config.task_mix)
            if quality["passed"]:
                claimed, existing_split = self.store.ledger.claim_fingerprint(self.run_id, quality["fingerprint"], candidate.split, candidate.source_id, candidate.candidate_id)
                if not claimed:
                    quality["passed"] = False
                    quality["checks"]["duplicate"] = False
                    quality["reasons"] = list(dict.fromkeys(quality["reasons"] + (["contamination"] if existing_split != candidate.split else ["duplicate"])))
            quality_results.append((candidate, quality))
            if quality["passed"]:
                self.quality.seen.add(quality["fingerprint"])
                if candidate.split == "eval":
                    self.eval_fingerprints.add(quality["fingerprint"])
                self._advance(candidate, round_index, LifecycleState.VERIFY, LifecycleState.WEAK_EVAL, "quality_initial", quality)
                accepted_quality.append((candidate, quality))
            else:
                self._advance(candidate, round_index, LifecycleState.VERIFY, LifecycleState.REFINE, "quality_initial", quality)
                self._advance(candidate, round_index, LifecycleState.REFINE, LifecycleState.EXHAUSTED)
                rejected.append(CandidateResult(candidate=candidate, quality=quality, failures=failure_yields(candidate, quality, None, None, self.separation)))
        evaluated: list[CandidateResult] = []
        with ThreadPoolExecutor(max_workers=self.config.max_workers) as pool:
            future_map = {pool.submit(self._evaluate_candidate, candidate, quality, round_index): candidate for candidate, quality in accepted_quality}
            for future in as_completed(future_map):
                evaluated.append(future.result())
        results = sorted(rejected + evaluated, key=lambda item: item.candidate.candidate_id)
        rows = [self._result_projection(result) for result in results]
        failures = [failure for result in results for failure in result.failures]
        categories: dict[str, int] = {}
        for failure in failures:
            categories[failure.category] = categories.get(failure.category, 0) + 1
        learnings = tuple(sorted({failure.feedback for failure in failures if failure.category != "infrastructure_failure"}))
        report = RoundReport(round_index, input_hash, "complete", len(candidates), len(accepted_quality), len(evaluated), sum(item.accepted for item in results), len(candidates) - sum(item.accepted for item in results), dict(sorted(categories.items())), learnings, stable_hash(rows))
        self.store.write_json(f"round-{round_index:03d}.candidates.json", rows)
        self.store.write_json(f"round-{round_index:03d}.failures.json", [asdict(item) for item in failures], safe=True)
        self.store.write_json(f"round-{round_index:03d}.transitions.json", [row for row in self.store.ledger.transition_rows(self.run_id) if row["round_index"] == round_index], safe=True)
        self.store.write_json(f"round-{round_index:03d}.report.json", asdict(report), safe=True)
        checkpoint = {"status": "complete", "input_hash": input_hash, "candidates_hash": stable_hash(rows), "report": asdict(report), "learnings": list(learnings)}
        checkpoint["checkpoint_hash"] = stable_hash(checkpoint)
        self.store.write_json(f"round-{round_index:03d}.json", checkpoint, safe=True)
        self.store.append_event({"event": "round_completed", "run_id": self.run_id, "round_index": round_index, "artifact_hash": report.artifact_hash})
        return report, list(learnings), rows

    def _initialize(self, candidate: CandidateExample, round_index: int) -> None:
        assert self._owner is not None and self._fence is not None
        self.store.ledger.initialize_candidate(self.run_id, candidate.candidate_id, round_index, self._owner, self._fence)

    def _advance(self, candidate: CandidateExample, round_index: int, source: LifecycleState, destination: LifecycleState, gate_name: str | None = None, gate_payload: dict[str, Any] | None = None) -> None:
        assert self._owner is not None and self._fence is not None
        artifact_hash = stable_hash(gate_payload) if gate_name else stable_hash((candidate.candidate_id, destination.value))
        recorded = self.store.ledger.advance_candidate(
            run_id=self.run_id, candidate_id=candidate.candidate_id, round_index=round_index,
            source=source, destination=destination, owner=self._owner, fence=self._fence,
            gate_name=gate_name, gate_payload=gate_payload, artifact_hash=artifact_hash,
        )
        if recorded and self.transition_hook:
            self.transition_hook(candidate.candidate_id, source, destination)

    def _gate(self, candidate: CandidateExample, name: str, payload: dict[str, Any]) -> str:
        assert self._owner is not None and self._fence is not None
        artifact_hash = stable_hash(payload)
        self.store.ledger.record_gate(run_id=self.run_id, candidate_id=candidate.candidate_id, gate_name=name, payload=payload, artifact_hash=artifact_hash, owner=self._owner, fence=self._fence)
        return artifact_hash

    def _evaluate_candidate(self, candidate: CandidateExample, quality: dict[str, Any], round_index: int) -> CandidateResult:
        result = CandidateResult(candidate=candidate, quality=quality)
        reservation_id = f"candidate:{candidate.candidate_id}"
        if not self.store.ledger.reserve_budget(self.run_id, 1.0, reservation_id):
            result.failures.append(self._infra_failure(candidate, "budget_unavailable"))
            self._advance(candidate, round_index, LifecycleState.WEAK_EVAL, LifecycleState.REJECTED)
            return result
        try:
            result.weak_attempts = self._solver_votes(self.weak_solver, candidate)
            self._provider_attempts += len(result.weak_attempts)
            weak = [item for item in result.weak_attempts if item.status == "ok"]
            if len(weak) < self.config.solver_votes:
                result.failures.append(self._infra_failure(candidate, "weak_solver_incomplete"))
                self._advance(candidate, round_index, LifecycleState.WEAK_EVAL, LifecycleState.REJECTED, "weak_eval", {"passed": False, "attempts": len(result.weak_attempts)})
                self.store.ledger.refund_budget(self.run_id, reservation_id)
                return result
            weak_scores = [self.judge.score(candidate, item.response, self.weak_solver.name) for item in weak]
            result.weak_score = self._aggregate_scores(weak_scores, self.weak_solver.name, candidate.candidate_id)
            self._advance(candidate, round_index, LifecycleState.WEAK_EVAL, LifecycleState.STRONG_EVAL, "weak_eval", {"passed": True, "votes": len(weak), "score": result.weak_score.score, "majority_passed": result.weak_score.passed})
            result.strong_attempts = self._solver_votes(self.strong_solver, candidate)
            self._provider_attempts += len(result.strong_attempts)
            strong = [item for item in result.strong_attempts if item.status == "ok"]
            if len(strong) < self.config.solver_votes:
                result.failures.append(self._infra_failure(candidate, "strong_solver_incomplete"))
                self._advance(candidate, round_index, LifecycleState.STRONG_EVAL, LifecycleState.REJECTED, "strong_eval", {"passed": False, "attempts": len(result.strong_attempts)})
                self.store.ledger.refund_budget(self.run_id, reservation_id)
                return result
            strong_scores = [self.judge.score(candidate, item.response, self.strong_solver.name) for item in strong]
            result.strong_score = self._aggregate_scores(strong_scores, self.strong_solver.name, candidate.candidate_id)
            self._advance(candidate, round_index, LifecycleState.STRONG_EVAL, LifecycleState.JUDGE, "strong_eval", {"passed": True, "votes": len(strong), "score": result.strong_score.score, "majority_passed": result.strong_score.passed})
            separated, separation_reasons = self.separation.verify(result.weak_score, result.strong_score)
            disagreement = len({item.passed for item in weak_scores + strong_scores}) > 1 and min(item.confidence for item in weak_scores + strong_scores) < 0.5
            judge_gate = {"passed": separated, "weak": result.weak_score.score, "strong": result.strong_score.score, "reasons": separation_reasons, "disagreement": disagreement, "judge_version": result.strong_score.judge_version}
            self._gate(candidate, "judge", judge_gate)
            final_quality = QualityVerifier().verify(candidate, self.config.task_mix)
            self._gate(candidate, "quality_final", final_quality)
            evidence_gate = {"passed": quality["checks"].get("evidence_entailment") is True, "source_hash": candidate.context_hash, "claims": len(candidate.claims_to_evidence)}
            self._gate(candidate, "evidence", evidence_gate)
            release = self.release_verifier.verify_candidate(candidate, quality, final_quality, license_id=self.config.license_id, judge_disagreement=disagreement)
            release["passed"] = bool(release["passed"] and separated)
            result.accepted = release["passed"]
            if result.accepted:
                self._advance(candidate, round_index, LifecycleState.JUDGE, LifecycleState.ACCEPTED, "release", release)
            else:
                self._advance(candidate, round_index, LifecycleState.JUDGE, LifecycleState.REFINE, "release", release)
                self._advance(candidate, round_index, LifecycleState.REFINE, LifecycleState.EXHAUSTED)
            result.failures.extend(failure_yields(candidate, quality, result.weak_score, result.strong_score, self.separation))
            self.store.ledger.consume_budget(self.run_id, 1.0, reservation_id)
            return result
        except Exception:
            self.store.ledger.refund_budget(self.run_id, reservation_id)
            raise

    def _solver_votes(self, solver: SolverContract, candidate: CandidateExample) -> list[Any]:
        attempts = []
        for vote in range(self.config.solver_votes):
            for retry in range(self.config.max_retries + 1):
                number = vote * (self.config.max_retries + 1) + retry + 1
                item = attempt_solver(solver, candidate, number)
                attempts.append(item)
                if item.status == "ok":
                    break
        return attempts

    @staticmethod
    def _infra_failure(candidate: CandidateExample, code: str) -> FailureYield:
        evidence = EvidenceRef("infrastructure", candidate.candidate_id, code, stable_hash((candidate.candidate_id, code)), candidate.context_hash, "configured", (), "", candidate.lineage, "infra-v2")
        return FailureYield(f"f-{stable_hash((candidate.candidate_id, code))[:12]}", candidate.candidate_id, "infrastructure_failure", 0.0, "Retry infrastructure without spending a refinement round.", (evidence,))

    @staticmethod
    def _aggregate_scores(scores: list[JudgeScore], solver: str, candidate_id: str) -> JudgeScore:
        score = round(sum(item.score for item in scores) / len(scores), 2)
        criteria_passed = round(sum(item.criteria_passed for item in scores) / len(scores))
        passed = sum(item.passed for item in scores) > len(scores) / 2
        reasons = tuple(sorted({reason for item in scores for reason in item.reasons}))
        confidence = round(sum(item.confidence for item in scores) / len(scores), 3)
        criterion_ids = sorted({name for item in scores for name, _ in item.criterion_scores})
        criteria = tuple((name, round(sum(dict(item.criterion_scores).get(name, 0.0) for item in scores) / len(scores), 2)) for name in criterion_ids)
        rationale = "majority passed" if passed else "; ".join(reasons)[:240]
        return JudgeScore(solver, candidate_id, score, passed, criteria_passed, scores[0].criteria_total, reasons, confidence, criteria, rationale)

    def _result_projection(self, result: CandidateResult) -> dict[str, Any]:
        gates = self.store.ledger.gate_records(self.run_id, result.candidate.candidate_id)
        gate_hashes = {name: gate["artifact_hash"] for name, gate in sorted(gates.items())}
        attempts = result.weak_attempts + result.strong_attempts
        release_passed = result.accepted and "release" in gates
        return {
            "schema_version": 2,
            "candidate": asdict(result.candidate),
            "quality": result.quality,
            "accepted": result.accepted,
            "state": (self.store.ledger.candidate_state(self.run_id, result.candidate.candidate_id) or LifecycleState.READY).value,
            "weak_score": asdict(result.weak_score) if result.weak_score else None,
            "strong_score": asdict(result.strong_score) if result.strong_score else None,
            "attempts": [{key: value for key, value in asdict(item).items() if key != "response"} for item in attempts],
            "provider_attempts": len(attempts),
            "failures": [asdict(item) for item in result.failures],
            "gate_hashes": gate_hashes,
            "gates": gates,
            "release": {"passed": release_passed, "license": self.config.license_id, "dedup": result.quality.get("checks", {}).get("duplicate"), "contamination": result.quality.get("checks", {}).get("train_eval_separation")},
        }

    @staticmethod
    def _drain_queue(queue: LockedDedupQueue) -> list[tuple[str, Any]]:
        from queue import Empty
        items: list[tuple[str, Any]] = []
        while True:
            try:
                item = queue.get(timeout=0.01)
            except Empty:
                break
            items.append(item)
            queue.task_done()
        return items

    def _summary(self, reports: list[RoundReport], dataset_release: dict[str, Any]) -> dict[str, Any]:
        generated = sum(item.generated for item in reports)
        accepted = sum(item.accepted for item in reports)
        quality_passed = sum(item.quality_passed for item in reports)
        return {
            "status": "complete", "run_id": self.run_id, "mode": self.config.mode,
            "config_hash": stable_hash(self._stable_config()), "software_fingerprint": self.software_fingerprint(),
            "policy": self.policy.name, "rounds": len(reports), "generated": generated,
            "quality_passed": quality_passed, "evaluated": sum(item.evaluated for item in reports),
            "accepted": accepted, "acceptance_rate": round(accepted / max(1, generated), 4),
            "quality_pass_rate": round(quality_passed / max(1, generated), 4),
            "failure_categories": self._merge_categories(reports), "release": dataset_release,
            "redaction": "raw prompts, keys, private provider payloads, and hidden chain-of-thought are omitted",
        }

    @staticmethod
    def _merge_categories(reports: list[RoundReport]) -> dict[str, int]:
        merged: dict[str, int] = {}
        for report in reports:
            for key, value in report.failure_categories.items():
                merged[key] = merged.get(key, 0) + value
        return dict(sorted(merged.items()))


def compact_report(run_dir: str | Path) -> dict[str, Any]:
    path = Path(run_dir) / "summary.json"
    if not path.exists():
        raise FileNotFoundError(path)
    from .dataset import verify_manifest
    return redact({"summary": json.loads(path.read_text(encoding="utf-8")), "integrity": verify_manifest(path.parent)})
