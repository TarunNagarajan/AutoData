"""Environment-safe configuration loading."""

from __future__ import annotations

import os
from dataclasses import replace
from typing import Any

from .models import RunConfig


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    return default if value is None else int(value)


def config_from_env(**overrides: Any) -> RunConfig:
    task_text = os.getenv("AUTODATA_TASK_MIX", "grounded_qa,structured_reasoning,abstention")
    mode = os.getenv("AUTODATA_MODE", "deterministic")
    default_base = "http://127.0.0.1:8000/v1" if mode == "local" else "https://openrouter.ai/api/v1"
    values: dict[str, Any] = {
        "mode": mode,
        "seed": _int_env("AUTODATA_SEED", 17),
        "rounds": _int_env("AUTODATA_ROUNDS", 3),
        "candidates_per_round": _int_env("AUTODATA_CANDIDATES_PER_ROUND", 6),
        "solver_votes": _int_env("AUTODATA_SOLVER_VOTES", 3),
        "max_workers": _int_env("AUTODATA_MAX_WORKERS", 4),
        "max_retries": _int_env("AUTODATA_MAX_RETRIES", 2),
        "task_mix": tuple(x.strip() for x in task_text.split(",") if x.strip()),
        "output_dir": os.getenv("AUTODATA_OUTPUT_DIR", "outputs/runs"),
        "weak_model": os.getenv("AUTODATA_WEAK_MODEL"),
        "strong_model": os.getenv("AUTODATA_STRONG_MODEL"),
        "challenger_model": os.getenv("AUTODATA_CHALLENGER_MODEL"),
        "judge_model": os.getenv("AUTODATA_JUDGE_MODEL"),
        "base_url": os.getenv("AUTODATA_BASE_URL", os.getenv("OPENROUTER_BASE_URL", default_base)),
        "target_checkpoint": os.getenv("AUTODATA_TARGET_CHECKPOINT"),
        "timeout_seconds": float(os.getenv("AUTODATA_TIMEOUT_SECONDS", "45")),
        "policy_name": os.getenv("AUTODATA_POLICY", "local_replay_v1"),
        "budget_units": float(os.getenv("AUTODATA_BUDGET_UNITS", "100000")),
        "source_revision": os.getenv("AUTODATA_SOURCE_REVISION", "fixture-v1"),
        "license_id": os.getenv("AUTODATA_LICENSE", "MIT"),
        "diversity_min_tasks": _int_env("AUTODATA_DIVERSITY_MIN_TASKS", 1),
        "concentration_max": float(os.getenv("AUTODATA_CONCENTRATION_MAX", "1")),
    }
    values.update({k: v for k, v in overrides.items() if v is not None})
    config = RunConfig(**values)
    config.validate()
    return config


def with_run_id(config: RunConfig, run_id: str) -> RunConfig:
    return replace(config, run_id=run_id)
