"""Unit and CLI boundary tests for quant-audit-learning (pure stdlib)."""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from quant_audit_learning import (  # noqa: E402
    DISCLAIMER,
    LedgerCorruptError,
    TrialLedger,
    bucket_of,
    config_hash_of,
    data_hash_of,
    deflated_sharpe_ratio,
    diagnose,
    empirical_sr_variance,
)
from quant_audit_learning.cli import EXIT_BLOCKED, EXIT_INPUT, EXIT_OK, main  # noqa: E402

COLUMNS = ["date", "open", "high", "low", "close", "volume", "open_bfq", "close_bfq"]


class TestFingerprint(unittest.TestCase):
    def test_config_hash_stable_and_strategy_source_changes_bucket(self):
        cfg = {"strategy": {"name": "demo"}, "window": 20}
        h1, w1 = config_hash_of(cfg, strategy_source="print('v1')")
        h2, w2 = config_hash_of(cfg, strategy_source="print('v1')")
        h3, w3 = config_hash_of(cfg, strategy_source="print('v2')")
        self.assertIsNone(w1)
        self.assertIsNone(w2)
        self.assertIsNone(w3)
        self.assertEqual(h1, h2)
        self.assertNotEqual(h1, h3)
        self.assertNotEqual(bucket_of(h1, "d"), bucket_of(h3, "d"))

    def test_data_hash_order_insensitive_but_basis_sensitive(self):
        d1 = data_hash_of(COLUMNS, adjustment_basis="proportional_qfq")
        d2 = data_hash_of(list(reversed(COLUMNS)), adjustment_basis="proportional_qfq")
        d3 = data_hash_of(COLUMNS, adjustment_basis="additive_qfq")
        d4 = data_hash_of(COLUMNS[:-1], adjustment_basis="proportional_qfq")
        self.assertEqual(d1, d2)
        self.assertNotEqual(d1, d3)
        self.assertNotEqual(d1, d4)

    def test_invalid_inputs(self):
        with self.assertRaises(TypeError):
            config_hash_of(["not", "a", "dict"])  # type: ignore
        with self.assertRaises(ValueError):
            data_hash_of([])
        with self.assertRaises(ValueError):
            data_hash_of(["date", "  "])
        with self.assertRaises(ValueError):
            data_hash_of(COLUMNS, extra={"nan": float("nan")})


class TestLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "_trials.json")
        self.cfg, _ = config_hash_of({"strategy": {"name": "demo"}})
        self.dat = data_hash_of(COLUMNS, adjustment_basis="proportional_qfq")

    def tearDown(self):
        self.tmp.cleanup()

    def trial(self, window=10, sharpe=0.3, **kwargs):
        rec = {
            "config_hash": self.cfg,
            "data_hash": self.dat,
            "kind": "backtest",
            "params": {"window": window},
            "is_metric": {"sharpe": sharpe},
        }
        rec.update(kwargs)
        return rec

    def test_idempotency_and_bucket_isolation(self):
        ledger = TrialLedger(self.path)
        self.assertTrue(ledger.record(self.trial())[0])
        self.assertFalse(ledger.record(self.trial())[0])
        self.assertEqual(ledger.count(self.cfg, self.dat), 1)
        other_cfg, _ = config_hash_of({"strategy": {"name": "other"}})
        self.assertTrue(ledger.record(self.trial(config_hash=other_cfg))[0])
        self.assertEqual(ledger.count(self.cfg, self.dat), 1)
        self.assertEqual(ledger.count(other_cfg, self.dat), 1)
        self.assertEqual(len(TrialLedger(self.path).records), 2)

    def test_corrupt_ledger_backup_and_fail_closed(self):
        with open(self.path, "w", encoding="utf-8") as fh:
            fh.write("{not valid json")
        ledger = TrialLedger(self.path)
        self.assertTrue(ledger.corrupt)
        self.assertIsNotNone(ledger.corrupt_backup)
        self.assertTrue(os.path.exists(ledger.corrupt_backup))  # type: ignore
        with self.assertRaises(LedgerCorruptError):
            ledger.record(self.trial())
        report = diagnose(ledger, self.cfg, self.dat)
        self.assertTrue(report["blocked"])
        self.assertIsNone(report["dsr_empirical"])
        self.assertEqual(report["risk_level"], "block")
        permitted = diagnose(
            ledger,
            self.cfg,
            self.dat,
            n_trials=4,
            allow_corrupt_ledger=True,
            operator="tester",
        )
        self.assertFalse(permitted["blocked"])
        self.assertEqual(permitted["n_source"], "explicit")
        self.assertEqual(permitted["N"], 4)

    def test_corrupt_root_type_and_non_object_rows(self):
        for bad in ('{"trials": "oops"}', '{"trials": [1, 2]}'):
            with open(self.path, "w", encoding="utf-8") as fh:
                fh.write(bad)
            ledger = TrialLedger(self.path)
            self.assertTrue(ledger.corrupt)
            self.assertIsNotNone(ledger.corrupt_backup)

    def test_stale_instance_reloads_under_lock(self):
        a = TrialLedger(self.path)
        b = TrialLedger(self.path)
        self.assertTrue(a.record(self.trial(window=1))[0])
        self.assertTrue(b.record(self.trial(window=2))[0])
        self.assertEqual(TrialLedger(self.path).count(self.cfg, self.dat), 2)

    def test_non_finite_params_rejected(self):
        with self.assertRaises(ValueError):
            TrialLedger(self.path).record(self.trial(params={"x": float("nan")}))


class TestDiagnostics(unittest.TestCase):
    def test_empirical_variance_values_and_null(self):
        self.assertIsNone(empirical_sr_variance([0.1, 0.2]))
        self.assertIsNone(empirical_sr_variance([0.1, float("nan"), 0.2, 0.3]))
        got = empirical_sr_variance([1.0, 2.0, 3.0])
        self.assertIsNotNone(got)
        # sample variance of [1,2,3] = 1.0 -> daily = 1/252
        self.assertAlmostEqual(got, 1.0 / 252.0, places=12)

    def test_dsr_guards(self):
        self.assertIsNone(deflated_sharpe_ratio(0.5, 0.01, 1))
        self.assertIsNone(deflated_sharpe_ratio(0.5, 0.0, 5))
        val = deflated_sharpe_ratio(0.8, 0.01, 10)
        self.assertIsNotNone(val)
        self.assertGreaterEqual(val, 0.0)
        self.assertLessEqual(val, 1.0)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.8, 0.01, 10, risk_free_rate=-0.01)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.8, 0.01, 1.5)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.8, 0.01, 10 ** 9)

    def test_strict_n_trials_and_annualized_sr(self):
        with self.assertRaises(ValueError):
            diagnose(None, "c", "d", n_trials=2.5)
        with self.assertRaises(ValueError):
            diagnose(None, "c", "d", n_trials=float("nan"))
        with self.assertRaises(ValueError):
            diagnose(None, "c", "d", annualized_sr="bad")

    def test_no_ledger_and_n_equals_one(self):
        cfg, _ = config_hash_of({"a": 1})
        dat = data_hash_of(COLUMNS)
        r1 = diagnose(None, cfg, dat)
        self.assertIsNone(r1["N"])
        self.assertIsNone(r1["dsr_empirical"])
        self.assertEqual(r1["risk_level"], "high")
        self.assertEqual(r1["disclaimer"], DISCLAIMER)
        self.assertTrue(r1["audit_memory_only"])
        self.assertFalse(r1["strategy_evolution"])
        self.assertFalse(r1["auto_tuning"])
        self.assertFalse(r1["l3_closed_loop"])
        self.assertEqual(r1["release_gate"], "not_evaluated")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = TrialLedger(os.path.join(tmp, "_trials.json"))
            ledger.record({"config_hash": cfg, "data_hash": dat, "params": {"p": 1}})
            r2 = diagnose(ledger, cfg, dat, annualized_sr=0.5)
            self.assertEqual(r2["N"], 1)
            self.assertIsNone(r2["dsr_empirical"])
            self.assertTrue(any("N<=1" in w for w in r2["warnings"]))

    def test_purge_separation_and_diagnostic_dsr(self):
        cfg, _ = config_hash_of({"a": 1})
        dat = data_hash_of(COLUMNS)
        with tempfile.TemporaryDirectory() as tmp:
            ledger = TrialLedger(os.path.join(tmp, "_trials.json"))
            for w, sr in [(1, 0.2), (2, 0.5), (3, -0.1), (4, 0.4)]:
                ledger.record(
                    {
                        "config_hash": cfg,
                        "data_hash": dat,
                        "kind": "backtest",
                        "params": {"w": w},
                        "is_metric": {"sharpe": sr},
                    }
                )
            rep = diagnose(
                ledger,
                cfg,
                dat,
                annualized_sr=0.4,
                pbo_unpurged=0.31,
                pbo_purged=None,
                purge_applied=False,
            )
            self.assertEqual(rep["N"], 4)
            self.assertIsNotNone(rep["sr_var_empirical"])
            self.assertIsNotNone(rep["dsr_empirical"])
            self.assertTrue(rep["dsr_empirical_diagnostic_only"])
            self.assertIsNone(rep["pbo_purged"])
            self.assertEqual(rep["pbo_unpurged"], 0.31)
            self.assertTrue(any("purge not applied" in w for w in rep["warnings"]))
            self.assertEqual(rep["risk_level"], "high")


class TestCLI(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = os.path.join(self.tmp.name, "config.json")
        self.ledger_path = os.path.join(self.tmp.name, "_trials.json")
        with open(self.cfg_path, "w", encoding="utf-8") as fh:
            json.dump({"strategy": {"name": "cli_demo"}}, fh)

    def tearDown(self):
        self.tmp.cleanup()

    def fp_args(self):
        return [
            "--config",
            self.cfg_path,
            "--data-columns",
            ",".join(COLUMNS),
            "--adjustment",
            "proportional_qfq",
            "--ledger",
            self.ledger_path,
        ]

    def test_full_cli_flow(self):
        cmd = ["record"] + self.fp_args() + [
            "--kind",
            "backtest",
            "--params",
            '{"window":20}',
            "--sharpe",
            "0.4",
        ]
        self.assertEqual(main(cmd), EXIT_OK)
        self.assertEqual(main(cmd), EXIT_OK)  # idempotent
        self.assertEqual(main(["doctor", "--ledger", self.ledger_path]), EXIT_OK)
        aud = ["audit"] + self.fp_args() + ["--annualized-sr", "0.4"]
        self.assertEqual(main(aud), EXIT_OK)

    def test_cli_bad_input_and_corrupt_block(self):
        with self.assertRaises(SystemExit) as ctx:
            main(["record", "--config", self.cfg_path])
        self.assertEqual(ctx.exception.code, EXIT_INPUT)
        with self.assertRaises(SystemExit) as ctx2:
            main(["record"] + self.fp_args() + ["--strategy-code", "x=1",
                                                "--strategy-source", "/nonexistent.py"])
        self.assertEqual(ctx2.exception.code, EXIT_INPUT)
        self.assertEqual(
            main(["record"] + self.fp_args() + ["--params", "{bad json"]),
            EXIT_INPUT,
        )
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.write("broken")
        self.assertEqual(main(["doctor", "--ledger", self.ledger_path]), EXIT_BLOCKED)


if __name__ == "__main__":
    unittest.main()
