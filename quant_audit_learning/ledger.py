"""Persistent, idempotent trial ledger with fail-closed corruption handling.

The ledger stores one JSON object per trial under ``trials``. A corrupted
ledger is never silently reset to zero: it is backed up to
``<path>.corrupt-<timestamp>``, reported on stderr, and auditing is blocked
until the caller explicitly authorizes continuing.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import json
import os
import sys
import tempfile
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .fingerprint import canonical_json, sha256_text

__all__ = [
    "LEDGER_FILENAME",
    "SCHEMA_VERSION",
    "LedgerCorruptError",
    "dedup_key_of",
    "normalize_trial",
    "TrialLedger",
]

LEDGER_FILENAME = "_trials.json"
SCHEMA_VERSION = "1.0"
_PROC_LOCK = threading.Lock()

try:
    import fcntl  # type: ignore
except ImportError:  # pragma: no cover - Windows
    fcntl = None  # type: ignore

try:
    import msvcrt  # type: ignore
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None  # type: ignore


class LedgerCorruptError(RuntimeError):
    """Raised when a corrupted ledger blocks an operation."""


def dedup_key_of(trial: Dict[str, Any]) -> str:
    """Return the idempotency key for a trial."""
    explicit = trial.get("record_id")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    basis = {
        "config_hash": trial.get("config_hash"),
        "data_hash": trial.get("data_hash"),
        "kind": trial.get("kind"),
        "params": trial.get("params"),
    }
    return sha256_text(canonical_json(basis))


def normalize_trial(trial: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and copy a trial record, filling ``record_id`` when absent."""
    if not isinstance(trial, dict):
        raise TypeError("trial must be a dict")
    for key in ("config_hash", "data_hash"):
        value = trial.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("trial.%s must be a non-empty string" % key)
    out = dict(trial)
    out["record_id"] = dedup_key_of(trial)
    try:
        canonical_json(out)
    except ValueError as exc:
        raise ValueError("trial must contain only JSON-finite values (no NaN/Infinity)") from exc
    return out


@contextlib.contextmanager
def _file_lock(path: str) -> Iterator[None]:
    """Serialize writes across processes where OS file locking is available."""
    lock_path = path + ".lock"
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(lock_path, "a+b") as lf:
        if msvcrt is not None:
            lf.seek(0)
            msvcrt.locking(lf.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lf.seek(0)
                try:
                    msvcrt.locking(lf.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
        elif fcntl is not None:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
        else:
            yield


class TrialLedger:
    """Bucketed trial ledger. Buckets are keyed by (config_hash, data_hash)."""

    def __init__(self, path: str = LEDGER_FILENAME) -> None:
        self.path = os.fspath(path)
        self.corrupt = False
        self.corrupt_backup: Optional[str] = None
        self.warnings: List[str] = []
        self._records: List[Dict[str, Any]] = self._load()

    @property
    def records(self) -> List[Dict[str, Any]]:
        return list(self._records)

    @property
    def buckets(self) -> Dict[str, List[Dict[str, Any]]]:
        grouped: Dict[str, List[Dict[str, Any]]] = {}
        for rec in self._records:
            key = (rec.get("config_hash"), rec.get("data_hash"))
            grouped.setdefault(key, []).append(rec)
        return grouped

    def bucket(self, config_hash: str, data_hash: str) -> List[Dict[str, Any]]:
        return [
            rec
            for rec in self._records
            if rec.get("config_hash") == config_hash
            and rec.get("data_hash") == data_hash
        ]

    def count(self, config_hash: str, data_hash: str) -> int:
        return len(self.bucket(config_hash, data_hash))

    def _load(self) -> List[Dict[str, Any]]:
        if not os.path.exists(self.path):
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            return self._handle_corrupt("unreadable ledger (%s)" % exc)
        if isinstance(data, list):
            rows = data
        elif isinstance(data, dict) and isinstance(data.get("trials"), list):
            rows = data["trials"]
        else:
            return self._handle_corrupt("unexpected ledger root type")
        if not all(isinstance(r, dict) for r in rows):
            return self._handle_corrupt("non-object trial record")
        for rec in rows:
            if not isinstance(rec.get("config_hash"), str) or not isinstance(
                rec.get("data_hash"), str
            ):
                return self._handle_corrupt("trial missing bucket fingerprints")
        return list(rows)

    def _handle_corrupt(self, reason: str) -> List[Dict[str, Any]]:
        self.corrupt = True
        stamp = _dt.datetime.now().strftime("%Y%m%d%H%M%S%f")
        backup = self.path + ".corrupt-" + stamp
        msg = (
            "[BLOCKED] ledger corrupted: %s; original backed up to %s; "
            "N reset to 0 only for inspection, audit is blocked"
            % (reason, backup)
        )
        try:
            os.replace(self.path, backup)
            self.corrupt_backup = backup
        except OSError as exc:
            msg += "; backup failed (%s)" % exc
            self.corrupt_backup = None
        self.warnings.append(msg)
        print(msg, file=sys.stderr)
        return []

    def _save(self) -> None:
        payload = {
            "schema_version": SCHEMA_VERSION,
            "trials": self._records,
        }
        raw = (canonical_json(payload) + "\n").encode("utf-8")
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=os.path.basename(self.path) + ".",
                dir=parent,
                delete=False,
            ) as fh:
                tmp_path = fh.name
                fh.write(raw)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self.path)
            tmp_path = None
        except OSError:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass
            raise

    def record(
        self,
        trial: Dict[str, Any],
        allow_corrupt_ledger: bool = False,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Append a trial idempotently. Returns (inserted, normalized_trial).

        Raises LedgerCorruptError if the ledger is corrupted and authorization
        to continue was not explicitly given.
        """
        if self.corrupt and not allow_corrupt_ledger:
            raise LedgerCorruptError(
                "corrupted ledger blocks writes; inspect backup %r first"
                % self.corrupt_backup
            )
        rec = normalize_trial(trial)
        with _PROC_LOCK, _file_lock(self.path):
            # Refresh from disk inside the lock: a stale in-memory copy would
            # otherwise overwrite trials appended by another process/instance
            # and silently undercount N.
            if os.path.exists(self.path):
                self._records = self._load()
            if self.corrupt and not allow_corrupt_ledger:
                raise LedgerCorruptError("corrupted ledger blocks writes")
            for existing in self._records:
                if existing.get("record_id") == rec["record_id"]:
                    return False, existing
            self._records.append(rec)
            self._save()
            return True, rec

    def load_corrupt_authorized(self, operator: str) -> Dict[str, Any]:
        """Return an explicit audit trail for continuing on a corrupted ledger."""
        if not self.corrupt:
            return {"authorized": False, "reason": "ledger is not corrupted"}
        return {
            "authorized": True,
            "operator": operator,
            "backup": self.corrupt_backup,
            "n_after_reset": len(self._records),
            "warning": "N was reset; DSR must not be computed without explicit --n-trials",
        }
