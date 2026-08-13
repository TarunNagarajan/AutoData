"""SQLite-backed run registry and comparison-safe leaderboard views."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .hashing import redact
from .persistence import SQLiteRegistry


class RunRegistry:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ledger = SQLiteRegistry(self.root)

    def load(self) -> list[dict[str, Any]]:
        return [redact(item) for item in self.ledger.list_runs()]

    def register(self, summary: dict[str, Any]) -> None:
        # The orchestrator already commits the canonical summary to the same registry.
        if not any(item.get("run_id") == summary.get("run_id") for item in self.ledger.list_runs()):
            from .hashing import canonical_json
            self.ledger.register_run(str(summary["run_id"]), str(summary.get("status", "complete")), canonical_json(summary))

    def leaderboard(self) -> dict[str, Any]:
        records = self.load()
        groups: dict[str, list[dict[str, Any]]] = {}
        for item in records:
            key = f"{item.get('policy','unknown')}:{item.get('config_hash','unknown')}"
            groups.setdefault(key, []).append(item)
        for values in groups.values():
            values.sort(key=lambda item: (-float(item.get("acceptance_rate", 0)), str(item.get("run_id", ""))))
        return {"status": "ok", "warning": "rankings are only comparable within identical policy and config hashes", "groups": dict(sorted(groups.items()))}

    def health(self) -> dict[str, Any]:
        status = self.ledger.status()
        records = self.load()
        return {**status, "runs": len(records), "latest_run_id": records[-1].get("run_id") if records else None}
