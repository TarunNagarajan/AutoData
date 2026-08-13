"""Portable operator CLI: lifecycle, recovery, audit, export, and benchmark commands."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import config_from_env
from .dataset import export_dataset, summarize_failures, verify_manifest
from .hashing import redact, sha256_bytes, stable_hash
from .models import RunConfig
from .persistence import SQLiteRegistry
from .pipeline import AutoDataEngine, compact_report
from .registry import RunRegistry


def _common(command: argparse.ArgumentParser) -> None:
    command.add_argument("--mode", choices=("deterministic", "local", "live"), default=None)
    command.add_argument("--seed", type=int, default=None)
    command.add_argument("--rounds", type=int, default=None)
    command.add_argument("--candidates", type=int, default=None)
    command.add_argument("--workers", type=int, default=None)
    command.add_argument("--output-dir", default=None)
    command.add_argument("--grounding", default=None)
    command.add_argument("--target-checkpoint", default=None)
    command.add_argument("--policy", default=None)
    command.add_argument("--run-id", default=None)
    command.add_argument("--votes", type=int, default=None)
    command.add_argument("--retries", type=int, default=None)
    command.add_argument("--budget", type=float, default=None)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="autodata-engine", description="Agentic synthetic-data and evaluation engine")
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create an operator config template")
    init.add_argument("--output-dir", default="outputs/runs")
    for name in ("preflight", "selftest", "run", "resume"):
        command = sub.add_parser(name)
        _common(command)
    doctor = sub.add_parser("doctor")
    doctor.add_argument("--output-dir", default="outputs/runs")
    validate = sub.add_parser("validate")
    validate.add_argument("run_dir")
    report = sub.add_parser("report")
    report.add_argument("run_dir")
    status = sub.add_parser("status")
    status.add_argument("run_dir", nargs="?")
    cancel = sub.add_parser("cancel")
    cancel.add_argument("run_dir")
    inspect = sub.add_parser("inspect")
    inspect.add_argument("run_dir")
    failures = sub.add_parser("failures")
    failures.add_argument("action", choices=("summarize",))
    failures.add_argument("run_dir")
    export = sub.add_parser("export")
    export.add_argument("run_dir")
    export.add_argument("destination")
    export.add_argument("--split", choices=("train", "eval"), default=None)
    benchmark = sub.add_parser("benchmark")
    benchmark.add_argument("--output-dir", default="outputs/benchmarks")
    benchmark.add_argument("--fresh", action="store_true", help="fail unless the benchmark directory is empty")
    registry = sub.add_parser("registry")
    registry.add_argument("--output-dir", default="outputs/runs")
    registry.add_argument("--leaderboard", action="store_true")
    registry.add_argument("--health", action="store_true")
    manifest = sub.add_parser("manifest")
    manifest.add_argument("action", choices=("verify",))
    manifest.add_argument("run_dir")
    return parser


def _engine(args: argparse.Namespace) -> AutoDataEngine:
    config = config_from_env(mode=getattr(args, "mode", None), seed=getattr(args, "seed", None), rounds=getattr(args, "rounds", None), candidates_per_round=getattr(args, "candidates", None), max_workers=getattr(args, "workers", None), output_dir=getattr(args, "output_dir", None), grounding_text=getattr(args, "grounding", None), target_checkpoint=getattr(args, "target_checkpoint", None), policy_name=getattr(args, "policy", None), run_id=getattr(args, "run_id", None), solver_votes=getattr(args, "votes", None), max_retries=getattr(args, "retries", None), budget_units=getattr(args, "budget", None))
    return AutoDataEngine(config)


def _validate_run(path: str) -> dict[str, object]:
    root = Path(path)
    required = ["manifest.json", "integrity.json", "run-plan.json", "preflight.json", "selftest.json", "summary.json", "telemetry.json", "audit.jsonl"]
    present = {name: (root / name).exists() for name in required}
    try:
        summary_ok = isinstance(json.loads((root / "summary.json").read_text(encoding="utf-8")), dict) if (root / "summary.json").exists() else False
    except json.JSONDecodeError:
        summary_ok = False
    result = {"status": "ok" if all(present.values()) and summary_ok and verify_manifest(root)["status"] == "ok" else "failed", "run_dir": str(root), "required": present, "summary_schema": summary_ok, "manifest": verify_manifest(root)}
    print(json.dumps(redact(result), indent=2, sort_keys=True))
    return result


def _init(output_dir: str) -> dict[str, object]:
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    config_path = root.parent / "autodata.env.example"
    if not config_path.exists():
        config_path.write_text("AUTODATA_MODE=deterministic\nAUTODATA_OUTPUT_DIR=" + output_dir + "\nAUTODATA_POLICY=local_replay_v1\n", encoding="utf-8", newline="\n")
    plan_path = root.parent / "run-plan.example.json"
    if not plan_path.exists():
        plan_path.write_text(json.dumps({"mode": "deterministic", "seed": 17, "rounds": 3, "candidates_per_round": 6, "policy": "local_replay_v1", "credentials": []}, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    return {"status": "ok", "output_dir": str(root), "config_template": str(config_path), "run_plan": str(plan_path)}


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    command = args.command
    if command == "init":
        result = _init(args.output_dir)
    elif command == "doctor":
        result = {"status": "ok", "sqlite": SQLiteRegistry(Path(args.output_dir).parent).status(), "python": sys.version.split()[0], "network": "not required for deterministic mode"}
    elif command == "validate":
        return 0 if _validate_run(args.run_dir)["status"] == "ok" else 1
    elif command == "report" or command == "inspect":
        result = compact_report(args.run_dir)
    elif command == "status":
        result = compact_report(args.run_dir) if args.run_dir else SQLiteRegistry("outputs").status()
    elif command == "cancel":
        marker = Path(args.run_dir) / "cancelled.json"
        marker.write_text(json.dumps({"status": "cancelled", "run_dir": str(Path(args.run_dir))}, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        result = {"status": "ok", "cancelled": True}
    elif command == "failures":
        result = summarize_failures(args.run_dir)
    elif command == "export":
        result = export_dataset(args.run_dir, args.destination, split=args.split)
    elif command == "registry":
        registry = RunRegistry(Path(args.output_dir).parent)
        result = registry.health() if args.health else (registry.leaderboard() if args.leaderboard else registry.load())
    elif command == "manifest":
        result = verify_manifest(args.run_dir)
    elif command == "benchmark":
        benchmark_root = Path(args.output_dir)
        if args.fresh and benchmark_root.exists() and any(benchmark_root.iterdir()):
            result = {"status": "failed", "reason": "fresh_benchmark_directory_not_empty", "output_dir": str(benchmark_root)}
            print(json.dumps(result, indent=2, sort_keys=True))
            return 1
        config = RunConfig(mode="deterministic", seed=101, rounds=4, candidates_per_round=8, solver_votes=3, max_workers=4, max_retries=2, output_dir=str(benchmark_root / "runs"), policy_name="local_replay_v1")
        summary = AutoDataEngine(config).run()
        benchmark_path = benchmark_root / "benchmark.json"
        benchmark_path.parent.mkdir(parents=True, exist_ok=True)
        run_dir = benchmark_root / "runs" / summary["run_id"]
        verification = verify_manifest(run_dir)
        artifact = redact({"schema_version": 2, "benchmark": "deterministic-replay-v2", "classification": "local deterministic smoke/correctness; not live-model throughput", "command": "autodata-engine benchmark --fresh --output-dir <path>", "runtime": {"python": sys.version.split()[0]}, "fixture_hash": stable_hash(config.grounding_text), "software_fingerprint": summary["software_fingerprint"], "run_manifest_root": verification.get("artifact_root_sha256"), "summary": summary})
        data = json.dumps(artifact, indent=2, sort_keys=True) + "\n"
        benchmark_path.write_text(data, encoding="utf-8", newline="\n")
        integrity_path = benchmark_root / "benchmark.integrity.json"
        integrity_path.write_text(json.dumps({"schema_version": 2, "benchmark_sha256": sha256_bytes(benchmark_path.read_bytes()), "run_manifest_status": verification["status"]}, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        result = {"status": "ok" if verification["status"] == "ok" else "failed", "artifact": str(benchmark_path), "integrity": str(integrity_path), "summary": summary}
    else:
        engine = _engine(args)
        if command == "preflight":
            result = engine.preflight()
        elif command == "selftest":
            result = engine.selftest()
        else:
            result = engine.run()
    print(json.dumps(redact(result), indent=2, sort_keys=True))
    status = result.get("status") if isinstance(result, dict) else "ok"
    return 0 if status in {"ok", "complete"} else 1


if __name__ == "__main__":
    sys.exit(main())
