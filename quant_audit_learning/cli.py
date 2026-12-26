"""Command-line interface for the audit-learning core.

All commands emit JSON on stdout and never produce investment advice,
target positions, or strategy release decisions.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

from .diagnostics import diagnose
from .fingerprint import bucket_of, config_hash_of, data_hash_of
from .ledger import LEDGER_FILENAME, LedgerCorruptError, TrialLedger

__all__ = ["main"]

EXIT_OK = 0
EXIT_INPUT = 2
EXIT_BLOCKED = 3


def _emit(obj: Dict[str, Any]) -> None:
    print(json.dumps(obj, ensure_ascii=True, indent=2, sort_keys=True))


def _load_json_file(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object in %s" % path)
    return data


def _common_fingerprint(args: argparse.Namespace) -> Dict[str, Any]:
    config = _load_json_file(args.config)
    cfg_hash, source_warning = config_hash_of(
        config,
        strategy_source=args.strategy_code,
        strategy_path=args.strategy_source,
    )
    columns = [c.strip() for c in args.data_columns.split(",") if c.strip()]
    d_hash = data_hash_of(columns, adjustment_basis=args.adjustment)
    out: Dict[str, Any] = {
        "config_hash": cfg_hash,
        "data_hash": d_hash,
        "bucket": bucket_of(cfg_hash, d_hash),
    }
    if source_warning:
        out["warning"] = source_warning
    return out


def _cmd_record(args: argparse.Namespace) -> int:
    try:
        params = json.loads(args.params) if args.params else {}
        if not isinstance(params, dict):
            raise ValueError("--params must be a JSON object")
        fp = _common_fingerprint(args)
        ledger = TrialLedger(args.ledger)
        trial: Dict[str, Any] = {
            "config_hash": fp["config_hash"],
            "data_hash": fp["data_hash"],
            "kind": args.kind,
            "params": params,
        }
        if args.sharpe is not None:
            trial["is_metric"] = {"sharpe": args.sharpe}
        if args.record_id:
            trial["record_id"] = args.record_id
        inserted, stored = ledger.record(
            trial, allow_corrupt_ledger=args.allow_corrupt_ledger
        )
    except (LedgerCorruptError, OSError, ValueError, TypeError) as exc:
        print("[error] %s" % exc, file=sys.stderr)
        return EXIT_BLOCKED if isinstance(exc, LedgerCorruptError) else EXIT_INPUT
    _emit(
        {
            "inserted": inserted,
            "record": stored,
            "bucket": fp["bucket"],
            "n_same_bucket": ledger.count(fp["config_hash"], fp["data_hash"]),
            "ledger_corrupt": ledger.corrupt,
        }
    )
    return EXIT_OK


def _cmd_audit(args: argparse.Namespace) -> int:
    try:
        fp = _common_fingerprint(args)
        ledger = TrialLedger(args.ledger)
        result = diagnose(
            ledger,
            fp["config_hash"],
            fp["data_hash"],
            annualized_sr=args.annualized_sr,
            risk_free_rate=args.risk_free_rate,
            n_trials=args.n_trials,
            allow_corrupt_ledger=args.allow_corrupt_ledger,
            pbo_unpurged=args.pbo_unpurged,
            pbo_purged=args.pbo_purged,
            purge_applied=args.purge_applied,
            operator=args.operator,
        )
        if "warning" in fp:
            result["warnings"].append(fp["warning"])
    except (OSError, ValueError, TypeError) as exc:
        print("[error] %s" % exc, file=sys.stderr)
        return EXIT_INPUT
    _emit(result)
    return EXIT_BLOCKED if result["blocked"] else EXIT_OK


def _cmd_doctor(args: argparse.Namespace) -> int:
    try:
        ledger = TrialLedger(args.ledger)
        grouped: List[Dict[str, Any]] = []
        for (cfg, dat), rows in sorted(ledger.buckets.items()):
            grouped.append(
                {
                    "bucket": bucket_of(cfg, dat),
                    "config_hash": cfg,
                    "data_hash": dat,
                    "N": len(rows),
                }
            )
    except OSError as exc:
        print("[error] %s" % exc, file=sys.stderr)
        return EXIT_INPUT
    _emit(
        {
            "ledger": ledger.path,
            "exists": os.path.exists(ledger.path),
            "corrupt": ledger.corrupt,
            "corrupt_backup": ledger.corrupt_backup,
            "total_trials": len(ledger.records),
            "buckets": grouped,
            "warnings": ledger.warnings,
        }
    )
    return EXIT_BLOCKED if ledger.corrupt and not args.allow_corrupt_ledger else EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="qal",
        description="Audit-learning core: trial ledger, bucket fingerprints, and diagnostics.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_fp(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", required=True, help="JSON config snapshot")
        src = p.add_mutually_exclusive_group()
        src.add_argument("--strategy-source", help="path to strategy source file")
        src.add_argument("--strategy-code", help="strategy source text (mutually exclusive)")
        p.add_argument(
            "--data-columns",
            required=True,
            help="comma-separated key column names of the dataset",
        )
        p.add_argument("--adjustment", help="price adjustment basis, e.g. proportional_qfq")

    def add_ledger(p: argparse.ArgumentParser) -> None:
        p.add_argument("--ledger", default=LEDGER_FILENAME, help="path to _trials.json")
        p.add_argument(
            "--allow-corrupt-ledger",
            action="store_true",
            help="explicitly continue after a corrupted ledger was backed up",
        )

    p_rec = sub.add_parser("record", help="idempotently append one trial")
    add_fp(p_rec)
    add_ledger(p_rec)
    p_rec.add_argument("--kind", default="backtest", help="trial kind")
    p_rec.add_argument("--params", help="JSON object of parameters")
    p_rec.add_argument("--sharpe", type=float, help="annualized in-sample Sharpe")
    p_rec.add_argument("--record-id", help="explicit idempotency key")
    p_rec.set_defaults(func=_cmd_record)

    p_audit = sub.add_parser("audit", help="diagnose N, V[SR], and diagnostic DSR")
    add_fp(p_audit)
    add_ledger(p_audit)
    p_audit.add_argument("--annualized-sr", type=float, help="annualized in-sample Sharpe")
    p_audit.add_argument("--risk-free-rate", type=float, default=0.02)
    p_audit.add_argument("--n-trials", type=int, help="explicit N (overrides ledger count)")
    p_audit.add_argument("--operator", help="operator name for corruption authorization")
    p_audit.add_argument("--pbo-unpurged", type=float)
    p_audit.add_argument("--pbo-purged", type=float)
    p_audit.add_argument(
        "--purge-applied",
        choices=("true", "false"),
        help="whether purge/embargo was actually applicable",
    )
    p_audit.set_defaults(func=_cmd_audit)

    p_doc = sub.add_parser("doctor", help="inspect ledger integrity and buckets")
    add_ledger(p_doc)
    p_doc.set_defaults(func=_cmd_doctor)
    return parser


def _parse_purge(value: Optional[str]) -> Optional[bool]:
    if value is None:
        return None
    return value == "true"


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if hasattr(args, "purge_applied"):
        args.purge_applied = _parse_purge(args.purge_applied)
    try:
        return args.func(args)
    except (OSError, ValueError, TypeError) as exc:
        print("[error] %s" % exc, file=sys.stderr)
        return EXIT_INPUT


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
