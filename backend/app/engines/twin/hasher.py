"""Deterministic canonical serialization and cryptographic hashing (Phase 1 §9.13)."""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any


def canonical_json(obj: Any) -> str:
    """Serialize any nested data structure into canonical JSON.

    - Dictionary keys are sorted recursively.
    - Decimals and floats formatted to 4 decimal places for quantities, or standard representation.
    - Dates and datetimes formatted as ISO strings.
    - No unnecessary whitespace.
    """

    def _default(o: Any) -> Any:
        if isinstance(o, (datetime, date)):
            return o.isoformat()
        if isinstance(o, Decimal):
            return f"{o:.4f}"
        if isinstance(o, (set, frozenset)):
            return sorted(list(o))
        if hasattr(o, "__dataclass_fields__"):
            from dataclasses import asdict

            return asdict(o)
        if hasattr(o, "dict"):
            return o.dict()
        if hasattr(o, "model_dump"):
            return o.model_dump()
        raise TypeError(f"Object of type {type(o).__name__} is not JSON serializable")

    return json.dumps(obj, default=_default, sort_keys=True, separators=(",", ":"))


def compute_hash(data: Any, prefix: str = "sha256:") -> str:
    """Compute sha256 hash of canonical JSON."""
    raw = canonical_json(data).encode("utf-8")
    return f"{prefix}{hashlib.sha256(raw).hexdigest()}"


def compute_input_hash(
    content_hash: str,
    scenario_dict: dict[str, Any],
    engine_version: str = "twin-1.0.0",
    seed: int | None = None,
) -> str:
    """input_hash = sha256(content_hash || canonical(definition) || engine_version || seed)."""
    payload = {
        "content_hash": content_hash,
        "definition": scenario_dict,
        "engine_version": engine_version,
        "seed": seed,
    }
    return compute_hash(payload)


def compute_result_hash(result_dict: dict[str, Any]) -> str:
    """result_hash = sha256(canonical(result))."""
    # Exclude dynamic timestamps or run IDs that change between duplicate runs
    scrubbed = {
        k: v
        for k, v in result_dict.items()
        if k not in ("run_id", "created_at", "completed_at", "result_hash")
    }
    return compute_hash(scrubbed)
