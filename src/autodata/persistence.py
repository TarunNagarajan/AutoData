"""Authoritative SQLite-WAL lifecycle, artifact, lease, intent, and budget store."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .hashing import canonical_json, stable_hash
from .state_machine import ACCEPTANCE_GATES, CandidateStateMachine, InvalidTransition, LifecycleState


_BUDGET_SCALE = 1000


class StaleFenceError(RuntimeError):
    pass


class IncompleteGateError(InvalidTransition):
    pass


class SQLiteRegistry:
    """All methods open and close their own connection for deterministic Windows cleanup."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "registry.sqlite3"
        self._lock = threading.RLock()
        self._init()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA busy_timeout=30000")
            yield connection
        finally:
            connection.close()

    def _init(self) -> None:
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY, status TEXT NOT NULL,
                    summary_json TEXT NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL, name TEXT NOT NULL, sha256 TEXT NOT NULL,
                    PRIMARY KEY(run_id, name)
                );
                CREATE TABLE IF NOT EXISTS candidate_states (
                    run_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                    round_index INTEGER NOT NULL, state TEXT NOT NULL,
                    fence INTEGER NOT NULL, updated_at REAL NOT NULL,
                    PRIMARY KEY(run_id, candidate_id)
                );
                CREATE TABLE IF NOT EXISTS lifecycle_transitions (
                    event_key TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL, round_index INTEGER NOT NULL,
                    source TEXT NOT NULL, destination TEXT NOT NULL,
                    gate_name TEXT, artifact_hash TEXT NOT NULL, fence INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS gates (
                    run_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                    gate_name TEXT NOT NULL, payload_json TEXT NOT NULL,
                    artifact_hash TEXT NOT NULL,
                    PRIMARY KEY(run_id, candidate_id, gate_name)
                );
                CREATE TABLE IF NOT EXISTS intents (
                    intent_key TEXT PRIMARY KEY, run_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'artifact', status TEXT NOT NULL DEFAULT 'committed',
                    request_hash TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS leases (
                    resource TEXT PRIMARY KEY, owner TEXT NOT NULL,
                    fence INTEGER NOT NULL, expires_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS budgets_v2 (
                    budget_key TEXT PRIMARY KEY, limit_milli INTEGER NOT NULL,
                    reserved_milli INTEGER NOT NULL DEFAULT 0,
                    consumed_milli INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS budget_reservations (
                    budget_key TEXT NOT NULL, reservation_id TEXT NOT NULL,
                    amount_milli INTEGER NOT NULL, status TEXT NOT NULL,
                    PRIMARY KEY(budget_key, reservation_id)
                );
                CREATE TABLE IF NOT EXISTS fingerprints (
                    run_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    split TEXT NOT NULL, source_id TEXT NOT NULL, candidate_id TEXT NOT NULL,
                    PRIMARY KEY(run_id, fingerprint)
                );
            """)
            existing = {str(row["name"]) for row in db.execute("PRAGMA table_info(intents)").fetchall()}
            for name, declaration in (
                ("role", "TEXT NOT NULL DEFAULT 'artifact'"),
                ("status", "TEXT NOT NULL DEFAULT 'committed'"),
                ("request_hash", "TEXT NOT NULL DEFAULT ''"),
            ):
                if name not in existing:
                    db.execute(f"ALTER TABLE intents ADD COLUMN {name} {declaration}")

    @staticmethod
    def _milli(amount: float) -> int:
        value = round(float(amount) * _BUDGET_SCALE)
        if value <= 0:
            raise ValueError("budget amount must be positive")
        return value

    @staticmethod
    def _require_fence(db: sqlite3.Connection, resource: str, owner: str, fence: int) -> None:
        row = db.execute(
            "SELECT owner,fence,expires_at FROM leases WHERE resource=?", (resource,)
        ).fetchone()
        if not row or row["owner"] != owner or int(row["fence"]) != fence or float(row["expires_at"]) <= time.time():
            raise StaleFenceError(f"stale fence for {resource}")

    def register_run(self, run_id: str, status: str, summary_json: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO runs(run_id,status,summary_json,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(run_id) DO UPDATE SET status=excluded.status,summary_json=excluded.summary_json,updated_at=excluded.updated_at",
                (run_id, status, summary_json, time.time()),
            )

    def record_artifact(self, run_id: str, name: str, sha256: str) -> None:
        with self._connect() as db:
            db.execute(
                "INSERT INTO artifacts(run_id,name,sha256) VALUES(?,?,?) "
                "ON CONFLICT(run_id,name) DO UPDATE SET sha256=excluded.sha256",
                (run_id, name, sha256),
            )

    def artifact_inventory(self, run_id: str) -> dict[str, str]:
        with self._connect() as db:
            rows = db.execute("SELECT name,sha256 FROM artifacts WHERE run_id=? ORDER BY name", (run_id,)).fetchall()
        return {str(row["name"]): str(row["sha256"]) for row in rows}

    def initialize_candidate(self, run_id: str, candidate_id: str, round_index: int, owner: str, fence: int) -> LifecycleState:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_fence(db, f"run:{run_id}", owner, fence)
            db.execute(
                "INSERT OR IGNORE INTO candidate_states(run_id,candidate_id,round_index,state,fence,updated_at) VALUES(?,?,?,?,?,?)",
                (run_id, candidate_id, round_index, LifecycleState.READY.value, fence, time.time()),
            )
            row = db.execute(
                "SELECT state FROM candidate_states WHERE run_id=? AND candidate_id=?", (run_id, candidate_id)
            ).fetchone()
            db.commit()
        return LifecycleState(str(row["state"]))

    def candidate_state(self, run_id: str, candidate_id: str) -> LifecycleState | None:
        with self._connect() as db:
            row = db.execute(
                "SELECT state FROM candidate_states WHERE run_id=? AND candidate_id=?", (run_id, candidate_id)
            ).fetchone()
        return LifecycleState(str(row["state"])) if row else None

    def advance_candidate(
        self,
        *,
        run_id: str,
        candidate_id: str,
        round_index: int,
        source: LifecycleState,
        destination: LifecycleState,
        owner: str,
        fence: int,
        gate_name: str | None = None,
        gate_payload: dict[str, Any] | None = None,
        artifact_hash: str = "",
    ) -> bool:
        """Validate and commit gate plus transition atomically; this is the only lifecycle write API."""
        CandidateStateMachine(candidate_id, state=source).transition(destination)
        payload = gate_payload or {}
        event_key = stable_hash((run_id, candidate_id, source.value, destination.value, gate_name, artifact_hash))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_fence(db, f"run:{run_id}", owner, fence)
            row = db.execute(
                "SELECT state FROM candidate_states WHERE run_id=? AND candidate_id=?", (run_id, candidate_id)
            ).fetchone()
            if not row:
                db.rollback()
                raise InvalidTransition("candidate must be initialized before transition")
            current = LifecycleState(str(row["state"]))
            if current == destination:
                db.rollback()
                return False
            if current != source:
                db.rollback()
                raise InvalidTransition(f"persisted state is {current.value}, not {source.value}")
            if gate_name:
                if not artifact_hash or not isinstance(payload.get("passed"), bool):
                    db.rollback()
                    raise IncompleteGateError(f"gate {gate_name} requires a hash and bounded pass decision")
                db.execute(
                    "INSERT INTO gates(run_id,candidate_id,gate_name,payload_json,artifact_hash) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(run_id,candidate_id,gate_name) DO UPDATE SET payload_json=excluded.payload_json,artifact_hash=excluded.artifact_hash",
                    (run_id, candidate_id, gate_name, canonical_json(payload), artifact_hash),
                )
            if destination == LifecycleState.ACCEPTED:
                gates = db.execute(
                    "SELECT gate_name,payload_json,artifact_hash FROM gates WHERE run_id=? AND candidate_id=?",
                    (run_id, candidate_id),
                ).fetchall()
                complete = {
                    str(item["gate_name"])
                    for item in gates
                    if item["artifact_hash"] and json.loads(str(item["payload_json"])).get("passed") is True
                }
                missing = sorted(ACCEPTANCE_GATES - complete)
                if missing:
                    db.rollback()
                    raise IncompleteGateError("acceptance gates missing or failed: " + ",".join(missing))
            db.execute(
                "INSERT INTO lifecycle_transitions(event_key,run_id,candidate_id,round_index,source,destination,gate_name,artifact_hash,fence) VALUES(?,?,?,?,?,?,?,?,?)",
                (event_key, run_id, candidate_id, round_index, source.value, destination.value, gate_name, artifact_hash, fence),
            )
            db.execute(
                "UPDATE candidate_states SET state=?,fence=?,updated_at=? WHERE run_id=? AND candidate_id=?",
                (destination.value, fence, time.time(), run_id, candidate_id),
            )
            db.commit()
        return True

    def record_transition(self, *args: Any, **kwargs: Any) -> bool:
        raise InvalidTransition("direct transition writes are forbidden; use advance_candidate")

    def gate_names(self, run_id: str, candidate_id: str) -> set[str]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT gate_name FROM gates WHERE run_id=? AND candidate_id=?", (run_id, candidate_id)
            ).fetchall()
        return {str(row["gate_name"]) for row in rows}

    def gate_records(self, run_id: str, candidate_id: str) -> dict[str, dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT gate_name,payload_json,artifact_hash FROM gates WHERE run_id=? AND candidate_id=? ORDER BY gate_name",
                (run_id, candidate_id),
            ).fetchall()
        return {
            str(row["gate_name"]): {"payload": json.loads(str(row["payload_json"])), "artifact_hash": str(row["artifact_hash"])}
            for row in rows
        }

    def record_gate(self, *, run_id: str, candidate_id: str, gate_name: str, payload: dict[str, Any], artifact_hash: str, owner: str, fence: int) -> None:
        if not artifact_hash or not isinstance(payload.get("passed"), bool):
            raise IncompleteGateError(f"gate {gate_name} requires a hash and bounded pass decision")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._require_fence(db, f"run:{run_id}", owner, fence)
            if not db.execute("SELECT 1 FROM candidate_states WHERE run_id=? AND candidate_id=?", (run_id, candidate_id)).fetchone():
                db.rollback()
                raise InvalidTransition("candidate must be initialized before gate")
            db.execute(
                "INSERT INTO gates(run_id,candidate_id,gate_name,payload_json,artifact_hash) VALUES(?,?,?,?,?) "
                "ON CONFLICT(run_id,candidate_id,gate_name) DO UPDATE SET payload_json=excluded.payload_json,artifact_hash=excluded.artifact_hash",
                (run_id, candidate_id, gate_name, canonical_json(payload), artifact_hash),
            )
            db.commit()

    def transition_rows(self, run_id: str) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT candidate_id,round_index,source,destination,gate_name,artifact_hash FROM lifecycle_transitions WHERE run_id=? ORDER BY round_index,candidate_id,rowid",
                (run_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def reset_round(self, run_id: str, round_index: int) -> None:
        """Rollback an incomplete deterministic round to its last durable round boundary."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            ids = [str(row[0]) for row in db.execute(
                "SELECT candidate_id FROM candidate_states WHERE run_id=? AND round_index=?", (run_id, round_index)
            ).fetchall()]
            for candidate_id in ids:
                reservation_id = f"candidate:{candidate_id}"
                row = db.execute(
                    "SELECT amount_milli,status FROM budget_reservations WHERE budget_key=? AND reservation_id=?",
                    (run_id, reservation_id),
                ).fetchone()
                if row and row["status"] == "reserved":
                    db.execute("UPDATE budgets_v2 SET reserved_milli=reserved_milli-? WHERE budget_key=?", (row["amount_milli"], run_id))
                elif row and row["status"] == "consumed":
                    db.execute("UPDATE budgets_v2 SET consumed_milli=consumed_milli-? WHERE budget_key=?", (row["amount_milli"], run_id))
                db.execute("DELETE FROM budget_reservations WHERE budget_key=? AND reservation_id=?", (run_id, reservation_id))
            db.execute("DELETE FROM gates WHERE run_id=? AND candidate_id IN (SELECT candidate_id FROM candidate_states WHERE run_id=? AND round_index=?)", (run_id, run_id, round_index))
            db.execute("DELETE FROM lifecycle_transitions WHERE run_id=? AND round_index=?", (run_id, round_index))
            db.execute("DELETE FROM candidate_states WHERE run_id=? AND round_index=?", (run_id, round_index))
            db.execute("DELETE FROM fingerprints WHERE run_id=? AND candidate_id IN (%s)" % (",".join("?" for _ in ids) or "''"), (run_id, *ids))
            db.commit()

    def claim_fingerprint(self, run_id: str, fingerprint: str, split: str, source_id: str, candidate_id: str) -> tuple[bool, str | None]:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT split,source_id,candidate_id FROM fingerprints WHERE run_id=? AND fingerprint=?",
                (run_id, fingerprint),
            ).fetchone()
            if row:
                db.rollback()
                return False, str(row["split"])
            source_split = db.execute(
                "SELECT split FROM fingerprints WHERE run_id=? AND source_id=? LIMIT 1", (run_id, source_id)
            ).fetchone()
            if source_split and str(source_split["split"]) != split:
                db.rollback()
                return False, str(source_split["split"])
            db.execute(
                "INSERT INTO fingerprints(run_id,fingerprint,split,source_id,candidate_id) VALUES(?,?,?,?,?)",
                (run_id, fingerprint, split, source_id, candidate_id),
            )
            db.commit()
        return True, None

    def persist_intent(self, intent_key: str, run_id: str, *, role: str = "artifact", request_hash: str = "", status: str = "committed") -> bool:
        with self._connect() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO intents(intent_key,run_id,role,status,request_hash,created_at) VALUES(?,?,?,?,?,?)",
                (intent_key, run_id, role, status, request_hash, time.time()),
            )
            return cursor.rowcount == 1

    def update_intent_status(self, intent_key: str, status: str) -> None:
        if status not in {"pending", "committed", "failed", "ambiguous"}:
            raise ValueError("invalid intent status")
        with self._connect() as db:
            db.execute("UPDATE intents SET status=? WHERE intent_key=?", (status, intent_key))

    def acquire_lease(self, resource: str, owner: str, ttl_seconds: float = 30.0) -> int | None:
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT owner,fence,expires_at FROM leases WHERE resource=?", (resource,)).fetchone()
            if row and float(row["expires_at"]) > now:
                db.rollback()
                return None
            fence = int(row["fence"]) + 1 if row else 1
            db.execute(
                "INSERT INTO leases(resource,owner,fence,expires_at) VALUES(?,?,?,?) "
                "ON CONFLICT(resource) DO UPDATE SET owner=excluded.owner,fence=excluded.fence,expires_at=excluded.expires_at",
                (resource, owner, fence, now + ttl_seconds),
            )
            db.commit()
            return fence

    def renew_lease(self, resource: str, owner: str, fence: int, ttl_seconds: float = 30.0) -> bool:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE leases SET expires_at=? WHERE resource=? AND owner=? AND fence=? AND expires_at>?",
                (time.time() + ttl_seconds, resource, owner, fence, time.time()),
            )
            return cursor.rowcount == 1

    def assert_fence(self, resource: str, owner: str, fence: int) -> None:
        with self._connect() as db:
            self._require_fence(db, resource, owner, fence)

    def release_lease(self, resource: str, owner: str, fence: int) -> bool:
        with self._connect() as db:
            cursor = db.execute(
                "UPDATE leases SET expires_at=0 WHERE resource=? AND owner=? AND fence=?", (resource, owner, fence)
            )
            return cursor.rowcount == 1

    def configure_budget(self, key: str, limit_value: float) -> None:
        limit_milli = self._milli(limit_value)
        with self._connect() as db:
            db.execute(
                "INSERT INTO budgets_v2(budget_key,limit_milli) VALUES(?,?) "
                "ON CONFLICT(budget_key) DO UPDATE SET limit_milli=excluded.limit_milli",
                (key, limit_milli),
            )

    def reserve_budget(self, key: str, amount: float, reservation_id: str | None = None) -> bool:
        amount_milli = self._milli(amount)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if reservation_id:
                prior = db.execute(
                    "SELECT amount_milli,status FROM budget_reservations WHERE budget_key=? AND reservation_id=?",
                    (key, reservation_id),
                ).fetchone()
                if prior:
                    db.rollback()
                    return prior["status"] in {"reserved", "consumed"} and int(prior["amount_milli"]) == amount_milli
            row = db.execute(
                "SELECT limit_milli,reserved_milli,consumed_milli FROM budgets_v2 WHERE budget_key=?", (key,)
            ).fetchone()
            if not row or int(row["reserved_milli"]) + int(row["consumed_milli"]) + amount_milli > int(row["limit_milli"]):
                db.rollback()
                return False
            db.execute("UPDATE budgets_v2 SET reserved_milli=reserved_milli+? WHERE budget_key=?", (amount_milli, key))
            if reservation_id:
                db.execute(
                    "INSERT INTO budget_reservations(budget_key,reservation_id,amount_milli,status) VALUES(?,?,?,'reserved')",
                    (key, reservation_id, amount_milli),
                )
            db.commit()
            return True

    def consume_budget(self, key: str, amount: float, reservation_id: str | None = None) -> bool:
        amount_milli = self._milli(amount)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if reservation_id:
                row = db.execute(
                    "SELECT amount_milli,status FROM budget_reservations WHERE budget_key=? AND reservation_id=?",
                    (key, reservation_id),
                ).fetchone()
                if not row or row["status"] != "reserved" or int(row["amount_milli"]) != amount_milli:
                    db.rollback()
                    return bool(row and row["status"] == "consumed")
            row = db.execute("SELECT reserved_milli FROM budgets_v2 WHERE budget_key=?", (key,)).fetchone()
            if not row or int(row["reserved_milli"]) < amount_milli:
                db.rollback()
                return False
            db.execute(
                "UPDATE budgets_v2 SET reserved_milli=reserved_milli-?,consumed_milli=consumed_milli+? WHERE budget_key=?",
                (amount_milli, amount_milli, key),
            )
            if reservation_id:
                db.execute(
                    "UPDATE budget_reservations SET status='consumed' WHERE budget_key=? AND reservation_id=?",
                    (key, reservation_id),
                )
            db.commit()
            return True

    def refund_budget(self, key: str, reservation_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT amount_milli,status FROM budget_reservations WHERE budget_key=? AND reservation_id=?",
                (key, reservation_id),
            ).fetchone()
            if not row or row["status"] != "reserved":
                db.rollback()
                return False
            db.execute("UPDATE budgets_v2 SET reserved_milli=reserved_milli-? WHERE budget_key=?", (row["amount_milli"], key))
            db.execute(
                "UPDATE budget_reservations SET status='refunded' WHERE budget_key=? AND reservation_id=?",
                (key, reservation_id),
            )
            db.commit()
            return True

    def budget_status(self, key: str) -> dict[str, float]:
        with self._connect() as db:
            row = db.execute(
                "SELECT limit_milli,reserved_milli,consumed_milli FROM budgets_v2 WHERE budget_key=?", (key,)
            ).fetchone()
        if not row:
            return {"limit": 0.0, "reserved": 0.0, "consumed": 0.0}
        return {name: int(row[column]) / _BUDGET_SCALE for name, column in (("limit", "limit_milli"), ("reserved", "reserved_milli"), ("consumed", "consumed_milli"))}

    def status(self) -> dict[str, Any]:
        with self._connect() as db:
            runs = db.execute("SELECT COUNT(*) AS n FROM runs").fetchone()["n"]
            artifacts = db.execute("SELECT COUNT(*) AS n FROM artifacts").fetchone()["n"]
            transitions = db.execute("SELECT COUNT(*) AS n FROM lifecycle_transitions").fetchone()["n"]
            leases = db.execute("SELECT COUNT(*) AS n FROM leases WHERE expires_at>?", (time.time(),)).fetchone()["n"]
            db.execute("PRAGMA wal_checkpoint(PASSIVE)")
        return {"status": "ok", "journal_mode": "WAL", "runs": runs, "artifacts": artifacts, "transitions": transitions, "active_leases": leases, "path": str(self.path)}

    def list_runs(self) -> list[dict[str, Any]]:
        with self._connect() as db:
            rows = db.execute("SELECT run_id,status,summary_json FROM runs ORDER BY run_id").fetchall()
        records: list[dict[str, Any]] = []
        for row in rows:
            try:
                summary = json.loads(str(row["summary_json"]))
            except json.JSONDecodeError:
                summary = {"summary_hash": str(row["summary_json"])}
            records.append({"run_id": str(row["run_id"]), "status": str(row["status"]), **summary})
        return records
