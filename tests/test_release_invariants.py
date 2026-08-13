from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from threading import Barrier, Thread

import sys

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from autodata.contracts import DeterministicChallenger, DeterministicJudge, SolverContract
from autodata.dataset import export_dataset, verify_manifest
from autodata.hashing import redact
from autodata.models import RunConfig
from autodata.persistence import IncompleteGateError, SQLiteRegistry, StaleFenceError
from autodata.pipeline import AutoDataEngine
from autodata.providers import OpenRouterProvider
from autodata.state_machine import CandidateStateMachine, InvalidTransition, LifecycleState, TRANSITIONS


class ReleaseInvariantTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="autodata-release-"))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=False)

    def config(self, output: Path, **values):
        base = dict(mode="deterministic", seed=41, rounds=1, candidates_per_round=4, solver_votes=3, max_workers=4, output_dir=str(output), policy_name="local_replay_v1")
        base.update(values)
        return RunConfig(**base)

    def test_every_legal_and_illegal_in_memory_transition(self):
        for source, legal in TRANSITIONS.items():
            for destination in LifecycleState:
                machine = CandidateStateMachine("c", state=source)
                if destination in legal:
                    machine.transition(destination)
                    self.assertEqual(machine.state, destination)
                else:
                    with self.assertRaises(InvalidTransition, msg=f"{source}->{destination}"):
                        machine.transition(destination)

    def test_storage_forbids_direct_and_incomplete_acceptance(self):
        ledger = SQLiteRegistry(self.root)
        owner = "worker-a"
        fence = ledger.acquire_lease("run:r", owner, 30)
        self.assertEqual(fence, 1)
        ledger.initialize_candidate("r", "c", 0, owner, fence)
        with self.assertRaises(InvalidTransition):
            ledger.record_transition("x", "r", "c", "READY", "ACCEPTED")
        steps = [
            (LifecycleState.READY, LifecycleState.CHALLENGE, "challenge"),
            (LifecycleState.CHALLENGE, LifecycleState.VERIFY, None),
            (LifecycleState.VERIFY, LifecycleState.WEAK_EVAL, "quality_initial"),
            (LifecycleState.WEAK_EVAL, LifecycleState.STRONG_EVAL, "weak_eval"),
            (LifecycleState.STRONG_EVAL, LifecycleState.JUDGE, "strong_eval"),
        ]
        for source, destination, gate in steps:
            payload = {"passed": True}
            ledger.advance_candidate(run_id="r", candidate_id="c", round_index=0, source=source, destination=destination, owner=owner, fence=fence, gate_name=gate, gate_payload=payload if gate else None, artifact_hash="hash")
        with self.assertRaises(IncompleteGateError):
            ledger.advance_candidate(run_id="r", candidate_id="c", round_index=0, source=LifecycleState.JUDGE, destination=LifecycleState.ACCEPTED, owner=owner, fence=fence, gate_name="release", gate_payload={"passed": True}, artifact_hash="hash")

    def test_crash_resume_each_reachable_transition_is_byte_identical(self):
        clean_root = self.root / "clean" / "runs"
        clean_summary = AutoDataEngine(self.config(clean_root)).run()
        clean_dir = clean_root / clean_summary["run_id"]
        expected = {path.name: path.read_bytes() for path in clean_dir.iterdir() if path.is_file() and ".corrupt-" not in path.name}
        targets = {LifecycleState.CHALLENGE, LifecycleState.VERIFY, LifecycleState.WEAK_EVAL, LifecycleState.STRONG_EVAL, LifecycleState.JUDGE, LifecycleState.ACCEPTED, LifecycleState.REFINE, LifecycleState.EXHAUSTED}
        for target in targets:
            output = self.root / target.value.casefold() / "runs"
            engine = AutoDataEngine(self.config(output))
            tripped = {"value": False}
            def crash(candidate_id, source, destination, *, wanted=target):
                if destination == wanted and not tripped["value"]:
                    tripped["value"] = True
                    raise RuntimeError("fault injection")
            engine.transition_hook = crash
            with self.assertRaises(RuntimeError, msg=target.value):
                engine.run()
            resumed = AutoDataEngine(self.config(output)).run()
            self.assertEqual(resumed["run_id"], clean_summary["run_id"])
            actual_dir = output / resumed["run_id"]
            actual = {path.name: path.read_bytes() for path in actual_dir.iterdir() if path.is_file() and ".corrupt-" not in path.name}
            differing = sorted(name for name in set(expected) | set(actual) if expected.get(name) != actual.get(name))
            self.assertFalse(differing, f"{target.value}: {differing}")
            self.assertEqual(AutoDataEngine(self.config(output)).run(), resumed)

    def test_manifest_rejects_summary_candidate_and_gate_tampering(self):
        output = self.root / "runs"
        summary = AutoDataEngine(self.config(output)).run()
        run_dir = output / summary["run_id"]
        self.assertEqual(verify_manifest(run_dir)["status"], "ok")
        summary_path = run_dir / "summary.json"
        original = summary_path.read_bytes()
        data = json.loads(original)
        data["accepted"] = 999
        summary_path.write_text(json.dumps(data, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        self.assertEqual(verify_manifest(run_dir)["status"], "failed")
        summary_path.write_bytes(original)
        candidate_path = run_dir / "round-000.candidates.json"
        rows = json.loads(candidate_path.read_text(encoding="utf-8"))
        accepted = next(row for row in rows if row["accepted"])
        accepted["gates"]["judge"]["payload"]["strong"] = -1
        candidate_path.write_text(json.dumps(rows, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        result = verify_manifest(run_dir)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(any("round-000.candidates.json" in error for error in result["errors"]))

    def test_stale_fence_and_fixed_point_budget_race(self):
        ledger = SQLiteRegistry(self.root)
        first = ledger.acquire_lease("run:r", "one", 30)
        ledger.release_lease("run:r", "one", first)
        second = ledger.acquire_lease("run:r", "two", 30)
        self.assertGreater(second, first)
        with self.assertRaises(StaleFenceError):
            ledger.assert_fence("run:r", "one", first)
        ledger.configure_budget("b", 1.0)
        barrier = Barrier(100)
        outcomes: list[bool] = []
        def reserve(index: int):
            barrier.wait()
            outcomes.append(ledger.reserve_budget("b", 0.01, f"r-{index}"))
        threads = [Thread(target=reserve, args=(index,)) for index in range(100)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(outcomes), 100)
        self.assertEqual(ledger.budget_status("b"), {"limit": 1.0, "reserved": 1.0, "consumed": 0.0})
        self.assertFalse(ledger.reserve_budget("b", 0.01, "overflow"))

    def test_local_provider_never_resolves_openrouter_key(self):
        old_cloud = os.environ.get("OPENROUTER_API_KEY")
        old_local = os.environ.pop("AUTODATA_LOCAL_API_KEY", None)
        os.environ["OPENROUTER_API_KEY"] = "SECRET_SENTINEL_CLOUD"
        try:
            provider = OpenRouterProvider.for_mode("local", base_url="http://127.0.0.1:9000/v1")
            self.assertIsNone(provider.api_key)
            with self.assertRaisesRegex(ValueError, "HTTPS openrouter.ai"):
                OpenRouterProvider.for_mode("live", base_url="http://127.0.0.1:9000/v1")
        finally:
            if old_cloud is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = old_cloud
            if old_local is not None:
                os.environ["AUTODATA_LOCAL_API_KEY"] = old_local

    def test_weighted_judge_abstention_and_exported_payload(self):
        candidate = DeterministicChallenger().generate(seed=1, round_index=0, index=0, task_type="grounded_qa", grounding="validate then publish", feedback=[])
        partial = DeterministicJudge().score(candidate, "validate", "solver")
        self.assertEqual(partial.score, 57.14)
        abstention = DeterministicChallenger().generate(seed=1, round_index=0, index=1, task_type="abstention", grounding="validate then publish", feedback=[])
        self.assertTrue(DeterministicJudge().score(abstention, "INSUFFICIENT_EVIDENCE", "solver").passed)
        output = self.root / "runs"
        summary = AutoDataEngine(self.config(output)).run()
        destination = self.root / "dataset.jsonl"
        exported = export_dataset(output / summary["run_id"], destination)
        self.assertEqual(exported["status"], "ok")
        row = json.loads(destination.read_text(encoding="utf-8").splitlines()[0])
        self.assertIn("question", row)
        self.assertIn("reference_answer", row)
        self.assertIn("claims_to_evidence", row)

    def test_secret_content_redaction_under_innocent_key(self):
        old = os.environ.get("UNRELATED_SECRET")
        os.environ["UNRELATED_SECRET"] = "SECRET_SENTINEL_VALUE"
        try:
            rendered = json.dumps(redact({"ordinary": "prefix SECRET_SENTINEL_VALUE suffix"}))
            self.assertNotIn("SECRET_SENTINEL_VALUE", rendered)
        finally:
            if old is None:
                os.environ.pop("UNRELATED_SECRET", None)
            else:
                os.environ["UNRELATED_SECRET"] = old


class AlwaysFailSolver(SolverContract):
    name = "failing-solver"
    def solve(self, candidate):
        raise RuntimeError("offline")
    def selftest(self):
        return {"name": self.name, "passed": True}


class InfrastructureIsolationTests(unittest.TestCase):
    def test_solver_infrastructure_failure_does_not_enter_refine(self):
        root = Path(tempfile.mkdtemp(prefix="autodata-infra-"))
        try:
            config = RunConfig(mode="deterministic", rounds=1, candidates_per_round=1, solver_votes=1, max_retries=0, output_dir=str(root / "runs"), policy_name="local_replay_v1")
            summary = AutoDataEngine(config, weak_solver=AlwaysFailSolver()).run()
            run_dir = root / "runs" / summary["run_id"]
            rows = json.loads((run_dir / "round-000.candidates.json").read_text(encoding="utf-8"))
            candidate_id = rows[0]["candidate"]["candidate_id"]
            transitions = json.loads((run_dir / "round-000.transitions.json").read_text(encoding="utf-8"))
            destinations = [row["destination"] for row in transitions if row["candidate_id"] == candidate_id]
            self.assertIn("REJECTED", destinations)
            self.assertNotIn("REFINE", destinations)
            self.assertIn("infrastructure_failure", summary["failure_categories"])
        finally:
            shutil.rmtree(root, ignore_errors=False)


if __name__ == "__main__":
    unittest.main()
