"""Deterministic bucket fingerprints for audit-learning trials.

A trial belongs to the bucket ``(config_hash, data_hash)``. Any change in the
strategy configuration, strategy source code, data columns, or adjustment
basis opens a new bucket; buckets are never merged.
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "canonical_json",
    "sha256_text",
    "short_hash",
    "config_hash_of",
    "data_hash_of",
    "bucket_of",
]


def canonical_json(obj: Any) -> str:
    """Serialize an object deterministically (sorted keys, no whitespace)."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def short_hash(digest: str, length: int = 12) -> str:
    return digest[:length]


def _source_digest(
    strategy_source: Optional[str] = None,
    strategy_path: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return (sha256_of_source, warning). Explicit source wins over path."""
    if strategy_source is not None:
        return sha256_text(strategy_source), None
    if strategy_path is None:
        return None, None
    try:
        with open(strategy_path, "rb") as fh:
            raw = fh.read()
    except OSError as exc:
        warning = "strategy source unreadable (%s); preserving previous hash basis" % exc
        print("[warn] " + warning, file=sys.stderr)
        return None, warning
    return hashlib.sha256(raw).hexdigest(), None


def config_hash_of(
    config: Dict[str, Any],
    strategy_source: Optional[str] = None,
    strategy_path: Optional[str] = None,
) -> Tuple[str, Optional[str]]:
    """Compute config_hash from a config snapshot plus optional strategy source.

    The strategy source digest is injected as
    ``effective["strategy"]["__file_sha256"]`` so editing the strategy always
    opens a new bucket. Unreadable source files emit a warning and keep the
    previous behavior instead of fabricating a digest.
    """
    if not isinstance(config, dict):
        raise TypeError("config must be a dict")
    effective = json.loads(canonical_json(config))
    digest, warning = _source_digest(strategy_source, strategy_path)
    if digest is not None:
        strategy = effective.get("strategy")
        if not isinstance(strategy, dict):
            strategy = {}
            effective["strategy"] = strategy
        strategy["__file_sha256"] = short_hash(digest)
    return sha256_text(canonical_json(effective)), warning


def data_hash_of(
    columns: List[str],
    adjustment_basis: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> str:
    """Compute data_hash from key columns and (optionally) adjustment basis.

    Column order is ignored; content and adjustment basis are not. Pass
    ``adjustment_basis`` (e.g. ``proportional_qfq``) so switching the price
    adjustment basis opens a new bucket.
    """
    if not columns or not all(isinstance(c, str) and c.strip() for c in columns):
        raise ValueError("columns must be a non-empty list of non-empty strings")
    payload: Dict[str, Any] = {
        "columns": sorted({c.strip() for c in columns}),
    }
    if adjustment_basis is not None:
        payload["adjustment_basis"] = str(adjustment_basis)
    if extra:
        payload["extra"] = extra
    return sha256_text(canonical_json(payload))


def bucket_of(config_hash: str, data_hash: str) -> str:
    return short_hash(config_hash) + ":" + short_hash(data_hash)
