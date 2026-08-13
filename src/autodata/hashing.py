"""Stable hashing and secret-safe normalization helpers."""

from __future__ import annotations

import hashlib
import json
import re
import os
from typing import Any


SECRET_KEY_RE = re.compile(r"(api[_-]?key|authorization|token|secret|password|credential)", re.I)
PRIVATE_KEY_RE = re.compile(r"(prompt|private|raw[_-]?text|system[_-]?message|user[_-]?message)", re.I)


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def stable_hash(value: Any) -> str:
    return sha256_text(canonical_json(value))


def short_hash(value: Any, length: int = 12) -> str:
    return stable_hash(value)[:length]


def normalize_text(value: str) -> str:
    value = value.casefold().strip()
    value = re.sub(r"\s+", " ", value)
    value = re.sub(r"[^\w\s.]", "", value, flags=re.UNICODE)
    return value


def redact(value: Any, *, private_keys: bool = True) -> Any:
    """Return a JSON-safe audit/report view without secrets or prompt bodies."""
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key)
            if SECRET_KEY_RE.search(key_text):
                result[key_text] = "[REDACTED]"
            elif private_keys and PRIVATE_KEY_RE.search(key_text):
                text = str(item)
                result[key_text] = {"sha256": sha256_text(text), "chars": len(text)}
            else:
                result[key_text] = redact(item, private_keys=private_keys)
        return result
    if isinstance(value, list):
        return [redact(item, private_keys=private_keys) for item in value]
    if isinstance(value, tuple):
        return [redact(item, private_keys=private_keys) for item in value]
    if isinstance(value, str):
        text = value
        sensitive = {
            item for key, item in os.environ.items()
            if item and len(item) >= 8 and SECRET_KEY_RE.search(key)
        }
        for secret in sensitive:
            text = text.replace(secret, "[REDACTED]")
        text = re.sub(r"(?i)Bearer\s+[A-Za-z0-9._~+/-]{8,}", "Bearer [REDACTED]", text)
        text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}\b", "[REDACTED]", text)
        return text
    return value
