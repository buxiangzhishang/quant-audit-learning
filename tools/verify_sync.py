"""Verify a generated single-file copy against the audit-learning core.

Usage:
    python tools/verify_sync.py --file <path/to/audit_learning.py>

Checks source sha256 stamps, MIT/ upstream notice, importability, and three
core invariants (bucketing, idempotency, fail-closed corruption handling).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import os
import re
import sys
import tempfile

REPO_URL = "https://github.com/buxiangzhishang/quant-audit-learning"
MODULES = ["fingerprint", "ledger", "diagnostics"]
STAMP_RE = re.compile(r"^# source_sha256 ([a-z_]+)=([0-9a-f]{64})$", re.M)


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _load_generated(path: str):
    spec = importlib.util.spec_from_file_location("audit_learning_embedded", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load generated module")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def verify(path: str, pkg_dir: str) -> List[str]:
    errors: List[str] = []
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    if REPO_URL not in text:
        errors.append("missing upstream repository URL")
    if "MIT License" not in text:
        errors.append("missing MIT notice")
    stamps = dict(STAMP_RE.findall(text))
    for name in MODULES:
        want = _sha256(os.path.join(pkg_dir, name + ".py"))
        got = stamps.get(name)
        if got != want:
            errors.append("%s sha256 drift: stamp=%s current=%s" % (name, got, want))
    if errors:
        return errors
    try:
        compile(text, path, "exec")
        mod = _load_generated(path)
    except Exception as exc:  # noqa: BLE001 - report any load failure
        return ["generated module failed to load: %s" % exc]
    try:
        cfg, _ = mod.config_hash_of({"strategy": {"name": "sync_check"}})
        dat = mod.data_hash_of(["date", "open", "close", "volume"], "proportional_qfq")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = mod.TrialLedger(os.path.join(tmp, "_trials.json"))
            t1 = {"config_hash": cfg, "data_hash": dat, "params": {"w": 3}, "is_metric": {"sharpe": 0.4}}
            assert ledger.record(t1)[0] is True
            assert ledger.record(t1)[0] is False
            assert ledger.count(cfg, dat) == 1
            other, _ = mod.config_hash_of({"strategy": {"name": "other"}})
            assert ledger.count(other, dat) == 0
            rep = mod.diagnose(ledger, cfg, dat)
            assert rep["N"] == 1 and rep["dsr_empirical"] is None
            assert rep["audit_memory_only"] is True and rep["l3_closed_loop"] is False
            assert rep["disclaimer"]
        with tempfile.TemporaryDirectory() as tmp:
            corrupt = os.path.join(tmp, "_trials.json")
            with open(corrupt, "w", encoding="utf-8") as fh:
                fh.write("{broken")
            bad = mod.TrialLedger(corrupt)
            assert bad.corrupt is True and bad.corrupt_backup
            assert mod.diagnose(bad, cfg, dat)["blocked"] is True
    except Exception as exc:  # noqa: BLE001
        errors.append("core invariant check failed: %s" % exc)
    return errors


def main(argv=None) -> int:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", required=True, help="generated single-file module")
    args = parser.parse_args(argv)
    errors = verify(args.file, os.path.join(root, "quant_audit_learning"))
    if errors:
        for e in errors:
            print("[FAIL] " + e, file=sys.stderr)
        return 1
    print("SYNC VERIFY: OK (%s)" % args.file)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
