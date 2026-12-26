"""quant-audit-learning: audit-memory core for quantitative research trials.

It records trials in fingerprint-bucketed ledgers and diagnoses trial counts
N, empirical V[SR], and diagnostic DSR. It is not a strategy engine: no
parameter tuning, no config changes, no release gates, no investment advice.
"""

from __future__ import annotations

from .diagnostics import (
    DISCLAIMER,
    DISCLAIMER_EN,
    deflated_sharpe_ratio,
    diagnose,
    empirical_sr_variance,
)
from .fingerprint import bucket_of, config_hash_of, data_hash_of
from .ledger import LEDGER_FILENAME, LedgerCorruptError, TrialLedger, normalize_trial

__version__ = "0.1.1"

__all__ = [
    "__version__",
    "DISCLAIMER",
    "DISCLAIMER_EN",
    "LEDGER_FILENAME",
    "LedgerCorruptError",
    "TrialLedger",
    "bucket_of",
    "config_hash_of",
    "data_hash_of",
    "deflated_sharpe_ratio",
    "diagnose",
    "empirical_sr_variance",
    "normalize_trial",
]
