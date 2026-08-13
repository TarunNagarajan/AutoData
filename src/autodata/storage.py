"""Durable run artifacts, hash closure, append-only audit, and locked queues."""

from __future__ import annotations

import json
import os
import shutil
import threading
from pathlib import Path
from typing import Any

from .hashing import canonical_json, redact, sha256_bytes, sha256_text, stable_hash
from .persistence import SQLiteRegistry


class ArtifactStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        registry_root = self.root.parent.parent if self.root.parent.parent != self.root.parent else self.root.parent
        self.ledger = SQLiteRegistry(registry_root)

    def path(self, name: str) -> Path:
        candidate = (self.root / name).resolve()
        if self.root.resolve() not in candidate.parents and candidate != self.root.resolve():
            raise ValueError("artifact path escapes run directory")
        return candidate

    @staticmethod
    def _durable_replace(destination: Path, data: bytes) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temp = destination.with_name(destination.name + f".tmp-{os.getpid()}-{threading.get_ident()}")
        with temp.open("wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, destination)

    def write_json(self, name: str, value: Any, *, safe: bool = False) -> str:
        payload = redact(value) if safe else value
        data = (canonical_json(payload) + "\n").encode("utf-8")
        destination = self.path(name)
        with self._lock:
            if destination.exists() and destination.suffix == ".json":
                try:
                    json.loads(destination.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    old = destination.read_bytes()
                    backup = destination.with_name(destination.name + ".corrupt-" + sha256_bytes(old)[:12])
                    if not backup.exists():
                        shutil.copy2(destination, backup)
            self._durable_replace(destination, data)
            digest = sha256_bytes(data)
            self.ledger.record_artifact(self.root.name, name, digest)
        return digest

    def read_json(self, name: str) -> Any | None:
        destination = self.path(name)
        if not destination.exists():
            return None
        try:
            return json.loads(destination.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def append_event(self, event: dict[str, Any]) -> None:
        line = canonical_json(redact(event)) + "\n"
        event_key = "event:" + sha256_text(line)
        with self._lock:
            path = self.path("audit.jsonl")
            existing = path.read_text(encoding="utf-8") if path.exists() else ""
            lines = set(existing.splitlines())
            if line.rstrip("\n") not in lines:
                self._durable_replace(path, (existing + line).encode("utf-8"))
            self.ledger.persist_intent(event_key, self.root.name, role="audit", request_hash=sha256_text(line))
            self.ledger.record_artifact(self.root.name, "audit.jsonl", sha256_bytes(path.read_bytes()))

    def append_jsonl(self, name: str, value: Any, *, safe: bool = False) -> None:
        payload = redact(value) if safe else value
        with self._lock:
            path = self.path(name)
            existing = path.read_bytes() if path.exists() else b""
            data = existing + (canonical_json(payload) + "\n").encode("utf-8")
            self._durable_replace(path, data)
            self.ledger.record_artifact(self.root.name, name, sha256_bytes(data))

    def inventory(self, *, exclude: set[str] | None = None) -> dict[str, str]:
        ignored = {"manifest.json", "integrity.json"} | (exclude or set())
        result: dict[str, str] = {}
        for path in sorted(self.root.rglob("*")):
            if not path.is_file() or path.name in ignored or ".tmp-" in path.name or ".corrupt-" in path.name:
                continue
            name = path.relative_to(self.root).as_posix()
            result[name] = sha256_bytes(path.read_bytes())
        return result

    def finalize_manifest(self, base: dict[str, Any]) -> dict[str, Any]:
        inventory = self.inventory()
        manifest = {**base, "artifact_inventory": inventory, "artifact_root_sha256": stable_hash(inventory)}
        manifest_hash = self.write_json("manifest.json", manifest, safe=True)
        integrity = {
            "schema_version": 2,
            "run_id": self.root.name,
            "manifest_sha256": manifest_hash,
            "artifact_root_sha256": manifest["artifact_root_sha256"],
        }
        self.write_json("integrity.json", integrity, safe=True)
        return manifest

    def corrupt_backup_count(self) -> int:
        return len(list(self.root.glob("*.corrupt-*")))


class LockedDedupQueue:
    """Thread-safe queue that enqueues each logical key once."""

    def __init__(self):
        from queue import Queue
        self._queue = Queue()
        self._lock = threading.Lock()
        self._keys: set[str] = set()
        self._duplicates = 0

    def put(self, key: str, value: Any) -> bool:
        with self._lock:
            if key in self._keys:
                self._duplicates += 1
                return False
            self._keys.add(key)
            self._queue.put((key, value))
            return True

    def get(self, timeout: float | None = None) -> tuple[str, Any]:
        return self._queue.get(timeout=timeout)

    def task_done(self) -> None:
        self._queue.task_done()

    def join(self) -> None:
        self._queue.join()

    @property
    def duplicates(self) -> int:
        with self._lock:
            return self._duplicates

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"enqueued": len(self._keys), "duplicates": self._duplicates}
