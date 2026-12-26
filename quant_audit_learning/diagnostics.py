"""Audit diagnostics: N, empirical V[SR], diagnostic DSR, and purge separation.

Everything here is *audit memory*, not strategy evolution. Outputs never
approve a strategy, never tune parameters, and never modify configuration.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

from .fingerprint import bucket_of
from .ledger import TrialLedger

__all__ = [
    "DISCLAIMER",
    "DISCLAIMER_EN",
    "EULER_GAMMA",
    "empirical_sr_variance",
    "deflated_sharpe_ratio",
    "diagnose",
]

DISCLAIMER = "历史回测不代表未来表现，本内容仅为研究方法学讨论，不构成投资建议。"
DISCLAIMER_EN = (
    "Past backtest performance does not represent future results. "
    "This is research methodology diagnostics only and is not investment advice."
)
EULER_GAMMA = 0.5772156649015329
ANNUALIZATION = 252
MIN_VAR_SAMPLES = 3


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    f = float(value)
    return f if math.isfinite(f) else None


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def empirical_sr_variance(
    sharpes: Sequence[float],
    min_samples: int = MIN_VAR_SAMPLES,
    annualization: int = ANNUALIZATION,
) -> Optional[float]:
    """Annualized Sharpe sample variance divided by 252 (daily V[SR]).

    Returns ``None`` when fewer than ``min_samples`` finite observations exist;
    never guesses or substitutes a conservative placeholder.
    """
    vals = [v for v in (_finite(x) for x in sharpes) if v is not None]
    # Never silently drop non-finite observations: the diagnostic is unusable.
    if len(vals) != len(sharpes) or len(vals) < min_samples or annualization <= 0:
        return None
    mean = sum(vals) / len(vals)
    sample_var = sum((x - mean) ** 2 for x in vals) / (len(vals) - 1)
    return sample_var / annualization


def deflated_sharpe_ratio(
    annualized_sr: float,
    sr_var_daily: float,
    n_trials: int,
    risk_free_rate: float = 0.02,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> Optional[float]:
    """Bailey & Lopez de Prado Deflated Sharpe Ratio (diagnostic only).

    ``annualized_sr`` is the raw annualized Sharpe; ``risk_free_rate`` is
    deducted at daily frequency (pass 0 when the input is already excess
    return). ``sr_var_daily`` is the daily V[SR] of the same bucket.
    Returns ``None`` when inputs cannot support a deflation (N < 2 or
    non-positive variance).
    """
    sr = _finite(annualized_sr)
    var = _finite(sr_var_daily)
    rf = _finite(risk_free_rate)
    skew = _finite(skewness)
    kurt = _finite(kurtosis)
    if sr is None or var is None or rf is None or skew is None or kurt is None:
        raise ValueError("DSR inputs must be finite numbers")
    if rf < 0:
        raise ValueError("risk_free_rate must be non-negative")
    if not _is_int(n_trials):
        raise ValueError("n_trials must be an integer")
    if n_trials > 10_000_000:
        raise ValueError("n_trials exceeds audit limit (10000000)")
    if n_trials < 2 or var <= 0:
        return None
    sr_hat = (sr - rf) / math.sqrt(ANNUALIZATION)
    sigma = math.sqrt(var)
    # Higher moments are accepted for API completeness; the Gaussian
    # expectation of max SR is used here (skewness/kurtosis reserved).
    _ = (skew, kurt)
    harmonic = sum(1.0 / math.sqrt(i) for i in range(1, n_trials + 1))
    expected_max = (
        (1.0 - EULER_GAMMA) / math.sqrt(2.0 * math.pi) * sigma * harmonic
        + EULER_GAMMA * sigma
    )
    z = (sr_hat - expected_max) / sigma
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _extract_sharpes(records: Sequence[Dict[str, Any]]) -> List[float]:
    out: List[float] = []
    for rec in records:
        metric = rec.get("is_metric")
        raw = metric.get("sharpe") if isinstance(metric, dict) else rec.get("sharpe")
        val = _finite(raw)
        if val is not None:
            out.append(val)
    return out


def diagnose(
    ledger: Optional[TrialLedger],
    config_hash: str,
    data_hash: str,
    *,
    annualized_sr: Optional[float] = None,
    risk_free_rate: float = 0.02,
    n_trials: Optional[int] = None,
    allow_corrupt_ledger: bool = False,
    pbo_unpurged: Optional[float] = None,
    pbo_purged: Optional[float] = None,
    purge_applied: Optional[bool] = None,
    operator: Optional[str] = None,
) -> Dict[str, Any]:
    """Produce an audit-memory diagnostic for one ``(config_hash, data_hash)``."""
    if not isinstance(config_hash, str) or not config_hash.strip():
        raise ValueError("config_hash must be a non-empty string")
    if not isinstance(data_hash, str) or not data_hash.strip():
        raise ValueError("data_hash must be a non-empty string")
    if _finite(risk_free_rate) is None or float(risk_free_rate) < 0:
        raise ValueError("risk_free_rate must be a finite non-negative number")
    if n_trials is not None and (not _is_int(n_trials) or n_trials < 0):
        raise ValueError("n_trials must be a non-negative integer or None")
    if annualized_sr is not None and _finite(annualized_sr) is None:
        raise ValueError("annualized_sr must be a finite number or None")

    warnings: List[str] = list(ledger.warnings) if ledger is not None else []
    notes: List[str] = [
        "audit memory only; no auto tuning, no config change, no strategy release; "
        "L3 closed loop not implemented",
        "dsr_empirical is diagnostic only and must not be used as a release gate",
    ]
    corrupt = bool(ledger and ledger.corrupt)
    same_bucket = ledger.bucket(config_hash, data_hash) if ledger is not None else []
    bucket_count = len(same_bucket)

    blocked = corrupt and not allow_corrupt_ledger
    if blocked:
        warnings.append(
            "[BLOCKED] corrupted ledger; dsr=null and N unavailable; "
            "explicit authorization is required to continue"
        )
        n_value: Optional[int] = None
        n_source: Optional[str] = None
        clean_state = "corrupt_blocked"
    elif n_trials is not None:
        n_value = int(n_trials)
        n_source = "explicit"
        clean_state = "explicit_authorized" if corrupt else "ok"
        if corrupt:
            warnings.append(
                "corrupt ledger explicitly authorized by operator %r; "
                "N came from --n-trials, not from the ledger" % operator
            )
            notes.append(
                "corruption authorization trail: operator=%s, backup=%s, n_after_reset=%d"
                % (operator, ledger.corrupt_backup if ledger else None, bucket_count)
            )
    elif ledger is not None:
        n_value = bucket_count
        n_source = "ledger"
        clean_state = "ok"
    else:
        n_value = None
        n_source = None
        clean_state = "no_ledger"
        warnings.append(
            "trial ledger unavailable; dsr=null and high risk; "
            "never substitute N=1 PSR for DSR"
        )

    if n_value is not None and n_value <= 1:
        warnings.append("N<=1 cannot support DSR; do not report PSR as DSR")
        clean_state = "high_risk" if clean_state == "ok" else clean_state

    sharpes = _extract_sharpes(same_bucket)
    sr_var = empirical_sr_variance(sharpes)
    sr_var_source = (
        "same_bucket_is_metric_sharpe_sample_var_over_252" if sr_var is not None else None
    )
    if sr_var is None:
        warnings.append(
            "empirical V[SR] unavailable (need >= %d finite same-bucket sharpe "
            "samples); returns null, no guess" % MIN_VAR_SAMPLES
        )

    dsr_empirical: Optional[float] = None
    if (
        not blocked
        and n_value is not None
        and n_value >= 2
        and sr_var is not None
        and annualized_sr is not None
    ):
        sr_in = _finite(annualized_sr)
        if sr_in is None:
            raise ValueError("annualized_sr must be a finite number or None")
        dsr_empirical = deflated_sharpe_ratio(
            sr_in, sr_var, n_value, risk_free_rate=risk_free_rate
        )

    if purge_applied is False or (pbo_purged is None and pbo_unpurged is not None):
        warnings.append(
            "purge not applied; pbo_purged must be null and pbo_unpurged is not "
            "purge-validated"
        )
        notes.append(
            "closed-loop suggestion only: adjust purge/embargo manually; "
            "the audit does not modify configuration"
        )

    if blocked or n_value is None or n_value <= 1 or purge_applied is False:
        risk_level = "block" if blocked else "high"
    else:
        risk_level = "diagnostic"

    return {
        "schema_version": "1.0",
        "disclaimer": DISCLAIMER,
        "disclaimer_en": DISCLAIMER_EN,
        "audit_memory_only": True,
        "strategy_evolution": False,
        "auto_tuning": False,
        "config_modified": False,
        "l3_closed_loop": False,
        "release_gate": "not_evaluated",
        "bucket": bucket_of(config_hash, data_hash),
        "config_hash": config_hash,
        "data_hash": data_hash,
        "N": n_value,
        "n_source": n_source,
        "n_trials_same_bucket": bucket_count,
        "risk_free_rate": risk_free_rate,
        "sr_var_empirical": sr_var,
        "sr_var_empirical_source": sr_var_source,
        "sr_var_samples": len(sharpes),
        "dsr_empirical": dsr_empirical,
        "dsr_empirical_diagnostic_only": True,
        "pbo_unpurged": pbo_unpurged,
        "pbo_purged": pbo_purged if purge_applied else None,
        "purge_applied": purge_applied,
        "ledger_corrupt": corrupt,
        "corrupt_backup": ledger.corrupt_backup if ledger else None,
        "blocked": blocked,
        "clean_state": clean_state,
        "risk_level": risk_level,
        "warnings": warnings,
        "notes": notes,
    }
