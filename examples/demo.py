"""End-to-end demo with synthetic data (writes nothing outside a temp dir).

Run: python examples/demo.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from quant_audit_learning import (  # noqa: E402
    TrialLedger,
    bucket_of,
    config_hash_of,
    data_hash_of,
    diagnose,
)

COLUMNS = [
    "date",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "open_bfq",
    "close_bfq",
]


def main() -> int:
    cfg, warning = config_hash_of({"strategy": {"name": "synthetic_demo"}})
    data = data_hash_of(COLUMNS, adjustment_basis="proportional_qfq")
    print("bucket:", bucket_of(cfg, data))
    if warning:
        print("warning:", warning)

    with tempfile.TemporaryDirectory() as tmp:
        ledger = TrialLedger(os.path.join(tmp, "_trials.json"))
        for idx, sharpe in enumerate([0.20, 0.45, -0.10, 0.35]):
            inserted, _ = ledger.record(
                {
                    "config_hash": cfg,
                    "data_hash": data,
                    "kind": "backtest",
                    "params": {"window": 10 + idx},
                    "is_metric": {"sharpe": sharpe},
                }
            )
            print("record %d inserted=%s N=%d" % (idx, inserted, ledger.count(cfg, data)))

        # Idempotency: same params must not increment N.
        inserted, _ = ledger.record(
            {
                "config_hash": cfg,
                "data_hash": data,
                "kind": "backtest",
                "params": {"window": 10},
                "is_metric": {"sharpe": 0.20},
            }
        )
        print("duplicate inserted=%s N=%d" % (inserted, ledger.count(cfg, data)))

        report = diagnose(
            ledger,
            cfg,
            data,
            annualized_sr=0.35,
            pbo_unpurged=0.31,
            pbo_purged=None,
            purge_applied=False,
        )
        print(json.dumps(report, ensure_ascii=True, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
