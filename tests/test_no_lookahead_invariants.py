"""No-lookahead / prefix-invariance invariant tests for event_models.py."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from gold_trading_system.event_models import (
    EventModelResult,
    prefix_signature,
    run_event_models,
)


def _synth_bars(n: int = 240, seed: int = 7) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    base = 2000.0
    closes = base + np.cumsum(rng.normal(0.0, 1.5, n))
    highs = closes + rng.uniform(0.2, 2.0, n)
    lows = closes - rng.uniform(0.2, 2.0, n)
    opens = np.concatenate([[base], closes[:-1]])
    t0 = datetime(2026, 1, 5, tzinfo=timezone.utc)
    times = [t0 + timedelta(minutes=15 * i) for i in range(n)]
    return pd.DataFrame(
        {"time": times, "open": opens, "high": highs, "low": lows, "close": closes}
    )


def _prefix_invariant(df: pd.DataFrame, k: int) -> None:
    full = run_event_models(df)
    prefix = run_event_models(df.iloc[:k])
    full_sig = prefix_signature(full, k)
    prefix_sig = prefix_signature(prefix, k)
    assert full_sig == prefix_sig


def test_prefix_run_reproduces_full_run_exactly() -> None:
    df = _synth_bars(240, seed=7)
    k = int(len(df) * 0.6)
    _prefix_invariant(df, k)


def test_prefix_invariance_holds_across_seeds_and_prefixes() -> None:
    for seed in (1, 2, 3, 11):
        df = _synth_bars(180, seed=seed)
        for frac in (0.4, 0.55, 0.75):
            _prefix_invariant(df, int(len(df) * frac))


def test_swing_confirmation_offset_is_exact() -> None:
    from gold_trading_system.event_models import SwingDetector

    left, right = 3, 3
    times = list(range(200))
    highs = [100 + (i * 7 % 13) for i in range(200)]
    lows = [90 - (i * 5 % 11) for i in range(200)]
    det = SwingDetector(left=left, right=right)
    for i in range(200):
        det.update(i, times, highs, lows)
    assert det.swings
    for s in det.swings:
        assert s.confirm_idx == s.pivot_idx + right
        assert s.confirm_idx > s.pivot_idx


def test_fvg_and_lifecycle_timestamps_are_monotone() -> None:
    df = _synth_bars(240, seed=5)
    res = run_event_models(df)
    assert res.fvgs, "synthetic data should produce at least one FVG"
    for f in res.fvgs:
        if f.first_touch_idx is not None:
            assert f.first_touch_idx >= f.formed_idx
        if f.filled_idx is not None:
            assert f.filled_idx >= f.formed_idx
    for t in res.log.entries:
        assert t.idx >= 0
    idxs = [t.idx for t in res.log.entries]
    assert idxs == sorted(idxs)


def test_setup_trigger_never_precedes_start() -> None:
    df = _synth_bars(300, seed=13)
    res = run_event_models(df)
    for s in res.setups:
        assert s.start_idx >= 0
        if s.trigger_idx is not None:
            assert s.trigger_idx >= s.start_idx


def test_event_gate_is_causal_on_truncation() -> None:
    from gold_trading_system.event_models import evaluate_event_gate

    df = _synth_bars(200, seed=3)
    full_gate = evaluate_event_gate(df, "BUY", lookback_bars=50)
    truncated_gate = evaluate_event_gate(df.iloc[:-5], "BUY", lookback_bars=50)
    assert set(full_gate) == set(truncated_gate)
    assert isinstance(full_gate["event_gate_ok"], bool)
    assert full_gate["event_gate_ok"] is False or full_gate["event_setups"] >= 1
