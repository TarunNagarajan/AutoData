"""Dataset export, compact failure reporting, and tamper-evident verification."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .hashing import redact, sha256_bytes, sha256_text, stable_hash


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def export_dataset(run_dir: str | Path, destination: str | Path, *, split: str | None = None) -> dict[str, Any]:
    root = Path(run_dir)
    verification = verify_manifest(root)
    if verification["status"] != "ok":
        return {"status": "failed", "reason": "run_integrity_failed", "verification": verification}
    if not _load_json(root / "summary.json").get("release", {}).get("passed"):
        return {"status": "failed", "reason": "dataset_release_gates_failed"}
    rows: list[dict[str, Any]] = []
    for path in sorted(root.glob("round-*.candidates.json")):
        for row in _load_json(path):
            if row.get("accepted") and row.get("release", {}).get("passed") and (split is None or row.get("candidate", {}).get("split") == split):
                candidate = row["candidate"]
                rows.append(redact({
                    "schema_version": 2,
                    "candidate_id": candidate["candidate_id"],
                    "task_type": candidate["task_type"],
                    "split": candidate["split"],
                    "context": candidate["grounding"],
                    "question": candidate["question"],
                    "reference_answer": candidate["reference_answer"],
                    "aliases": candidate["aliases"],
                    "rubric": candidate["rubric"],
                    "source_refs": candidate["source_refs"],
                    "claims_to_evidence": candidate["claims_to_evidence"],
                    "lineage": candidate["lineage"],
                    "gate_hashes": row["gate_hashes"],
                }, private_keys=False))
    rows.sort(key=lambda item: str(item["candidate_id"]))
    out = Path(destination)
    out.parent.mkdir(parents=True, exist_ok=True)
    data = "\n".join(json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=True) for row in rows) + ("\n" if rows else "")
    out.write_text(data, encoding="utf-8", newline="\n")
    return {"status": "ok", "rows": len(rows), "sha256": sha256_text(data), "destination": str(out)}


def summarize_failures(run_dir: str | Path) -> dict[str, Any]:
    root = Path(run_dir)
    counts: dict[str, int] = {}
    evidence: dict[str, int] = {}
    for path in sorted(root.glob("round-*.failures.json")):
        for row in _load_json(path):
            category = str(row.get("category", "unknown"))
            counts[category] = counts.get(category, 0) + 1
            evidence[category] = evidence.get(category, 0) + len(row.get("evidence", []))
    return {"status": "ok", "categories": dict(sorted(counts.items())), "evidence_refs": dict(sorted(evidence.items()))}


def verify_manifest(run_dir: str | Path) -> dict[str, Any]:
    root = Path(run_dir)
    manifest_path = root / "manifest.json"
    integrity_path = root / "integrity.json"
    if not manifest_path.exists() or not integrity_path.exists():
        return {"status": "failed", "reason": "manifest_or_integrity_missing"}
    try:
        manifest = _load_json(manifest_path)
        integrity = _load_json(integrity_path)
    except (json.JSONDecodeError, OSError):
        return {"status": "failed", "reason": "manifest_invalid"}
    errors: list[str] = []
    if sha256_bytes(manifest_path.read_bytes()) != integrity.get("manifest_sha256"):
        errors.append("manifest_hash_mismatch")
    inventory = manifest.get("artifact_inventory")
    if not isinstance(inventory, dict) or stable_hash(inventory) != manifest.get("artifact_root_sha256") or manifest.get("artifact_root_sha256") != integrity.get("artifact_root_sha256"):
        errors.append("artifact_root_mismatch")
        inventory = inventory if isinstance(inventory, dict) else {}
    for name, expected in sorted(inventory.items()):
        path = root / str(name)
        if not path.exists():
            errors.append(f"artifact_missing:{name}")
        elif sha256_bytes(path.read_bytes()) != expected:
            errors.append(f"artifact_hash_mismatch:{name}")
    actual = {
        path.relative_to(root).as_posix() for path in root.rglob("*")
        if path.is_file() and path.name not in {"manifest.json", "integrity.json"}
        and ".tmp-" not in path.name and ".corrupt-" not in path.name
    }
    extras = sorted(actual - set(inventory))
    errors.extend(f"artifact_unlisted:{name}" for name in extras)
    try:
        summary = _load_json(root / "summary.json")
        rows = [row for path in sorted(root.glob("round-*.candidates.json")) for row in _load_json(path)]
        reports = [_load_json(path) for path in sorted(root.glob("round-*.report.json"))]
        if summary.get("generated") != len(rows):
            errors.append("summary_generated_mismatch")
        if summary.get("accepted") != sum(bool(row.get("accepted")) for row in rows):
            errors.append("summary_accepted_mismatch")
        if summary.get("rounds") != len(reports):
            errors.append("summary_rounds_mismatch")
        for row in rows:
            if row.get("accepted"):
                required = {"challenge", "quality_initial", "weak_eval", "strong_eval", "judge", "quality_final", "evidence", "release"}
                if set(row.get("gate_hashes", {})) != required or not row.get("release", {}).get("passed"):
                    errors.append(f"accepted_gate_incomplete:{row.get('candidate', {}).get('candidate_id', 'unknown')}")
                for name, gate in row.get("gates", {}).items():
                    if gate.get("artifact_hash") != stable_hash(gate.get("payload")) or row.get("gate_hashes", {}).get(name) != gate.get("artifact_hash"):
                        errors.append(f"gate_hash_mismatch:{row.get('candidate', {}).get('candidate_id', 'unknown')}:{name}")
    except (OSError, json.JSONDecodeError, TypeError):
        errors.append("release_projection_invalid")
    return {
        "status": "ok" if not errors else "failed",
        "run_id": manifest.get("run_id"),
        "artifact_root_sha256": manifest.get("artifact_root_sha256"),
        "artifacts": len(inventory),
        "errors": errors,
    }
