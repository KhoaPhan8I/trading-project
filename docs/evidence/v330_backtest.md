> **BACKTEST RESEARCH ONLY — NOT LIVE RESULTS.** All figures below come from offline historical simulation on cached MT5 M5 bars using `trading_web/tools/backtest_quant.py` and do not represent live trading performance.

# SuperChart AGI v3.3.0 — Backtest Evidence Report

Branch: `superchart-x10-live`
Parent release: v3.2.1 (`845aa5e`)
Baseline evidence: [`docs/evidence/v320_backtest.md`](./v320_backtest.md)
Harness: [`trading_web/tools/backtest_quant.py`](../../trading_web/tools/backtest_quant.py) (strictly read-only, offline CSV mode)

## 1. Profile Changes (v3.2.1 -> v3.3.0)

Only two `XAUUSDc` x10 profile parameters changed (`trading_web/profiles/xauusd_x10_live.json`); `quant_adx_floor=28.0`, `risk.max_risk_pct=12.0`, `live.max_risk_pct=12.0`, `trailing_be_r=1.0`, and `trailing_atr_mult=1.0` stay unchanged:

| Key | v3.2.1 (`G_v320`) | v3.3.0 (`G_v330`) |
| --- | ---: | ---: |
| `risk.quant_max_dist_ema20_atr` | `2.0` | `1.5` |
| `live.trailing_start_r` | `1.8` | `2.2` |

## 2. Dataset & Commands

Dataset matches `v320_backtest.md` exactly:
- Symbol / Timeframe: `XAUUSDc` `M5`
- Cached CSV: `.scratch/xauusdc_m5_bars.csv` (paired with `.scratch/xauusdc_m5_bars_symbol_info.json`)
- Bars: `100,000` (`2025-07-31T19:00:00+00:00` -> `2026-12-29T21:40:00+00:00`)
- Spread modeled: `200.0` pts (`$0.200`)
- Start equity: `600.0` USC
- Spec: `digits=3`, `point=0.001`, `tick_size=0.001`, `tick_value=0.1`, `contract_size=1.0`, `lot_min=0.01`, `lot_step=0.01`, `lot_max=200.0`, `stops_level=0`
- Elapsed runtime (targeted 5-row comparison): `45.93s`

Standard CLI command (same harness and dataset as `v320_backtest.md`):

```powershell
python -m trading_web.tools.backtest_quant --csv .scratch/xauusdc_m5_bars.csv --target-bars 100000 --spread-points 200 --start-equity 600 --no-grid
```

Exact targeted re-run command used to produce the table below (reuses `backtest_quant` functions directly and adds active evolution genome overrides `min_confidence=0.62`, `min_rr=1.8`, `default_sl_atr=1.2`):

```powershell
python -c "
import json, os, sys, time
sys.path.insert(0, '.')
from trading_web.app import load_config
from trading_web.tools import backtest_quant as bt
bars, sym_info = bt.load_or_fetch_data('.scratch/xauusdc_m5_bars.csv', symbol='XAUUSDc', target_bars=100000, refresh=False)
cfg = load_config(profile='xauusd_x10_live')
base_rcfg = bt._v310_baseline_rcfg(cfg['risk'])
closed_feats, atr_closed, _ = bt.precompute_features_series(bars, point=float(sym_info.get('point') or 0.001), digits=int(sym_info.get('digits') or 3), include_forming=False)
genome_ov = {'min_confidence': 0.62, 'min_rr': 1.8, 'default_sl_atr': 1.2}
specs = [
    ('A_baseline', {}, 1.8),
    ('G_v320_adx28_ema2.0', {'quant_adx_floor': 28.0, 'quant_max_dist_ema20_atr': 2.0}, 1.8),
    ('G_v330_adx28_ema1.5_st2.2', {'quant_adx_floor': 28.0, 'quant_max_dist_ema20_atr': 1.5}, 2.2),
    ('G_v320_genome_ov', {'quant_adx_floor': 28.0, 'quant_max_dist_ema20_atr': 2.0, **genome_ov}, 1.8),
    ('G_v330_genome_ov', {'quant_adx_floor': 28.0, 'quant_max_dist_ema20_atr': 1.5, **genome_ov}, 2.2),
]
# generate_signals -> simulate_trades -> summarize_trades -> split_walk_forward -> check_oos_pass -> evaluate_equity_curves(1/3/6/12%)
"
```

## 3. Summary Comparison (`G_v320` Deployed vs `G_v330` Shipped + Evolution Genome Overrides)

| Variant | ADX / EMA / TrailStart | `min_conf` / `min_rr` / `sl_atr` | Trades | Win% | PF | Exp (R) | Total R | MaxDD (R) | OOS Exp (R) | OOS DD (R) | OOS Pass | Eq FF (12%) | Eq Live (USC, 12%) | Live N/Skip |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: |
| `A_baseline` (v3.1.0) | 22.0 / 3.0 / 1.8 | 0.58 / 2.0 / 1.0 | 6483 | 39.15 | 0.956 | -0.0269 | -174.46 | 201.04 | -0.0203 | 165.27 | BASE | 0.0 (100.0% DD) | 89.09 (RUIN) | 111/11 |
| `G_v320_adx28_ema2.0` (deployed) | 28.0 / 2.0 / 1.8 | 0.58 / 2.0 / 1.0 | 3610 | 41.00 | 1.007 | +0.0044 | +15.83 | 58.95 | +0.0190 | 58.95 | PASS (2/3) | 0.0 (100.0% DD) | 696,657.50 | 3128/0 |
| `G_v330_adx28_ema1.5_st2.2` (shipped) | 28.0 / 1.5 / 2.2 | 0.58 / 2.0 / 1.0 | 2869 | 41.44 | 1.042 | +0.0246 | +70.69 | 34.43 | +0.0337 | 34.43 | PASS (3/3) | 0.0 (100.0% DD) | 690,121.33 | 2502/0 |
| `G_v320_genome_ov` | 28.0 / 2.0 / 1.8 | 0.62 / 1.8 / 1.2 | 2994 | 42.65 | 1.026 | +0.0149 | +44.62 | 55.41 | +0.0206 | 55.41 | PASS (3/3) | 0.0 (100.0% DD) | 98.51 (RUIN) | 67/2 |
| `G_v330_genome_ov` | 28.0 / 1.5 / 2.2 | 0.62 / 1.8 / 1.2 | 2412 | 42.70 | 1.026 | +0.0152 | +36.69 | 33.47 | +0.0181 | 33.47 | PASS (3/3) | 0.0 (100.0% DD) | 98.09 (RUIN) | 51/3 |

Note: `G_v320_adx28_ema2.0` and `G_v330_adx28_ema1.5_st2.2` reproduce `docs/evidence/v320_backtest.md` exactly. Inside `quant_gold.evaluate_quant_gold`, `default_sl_atr=1.2` directly widens SL/TP distance; `min_confidence=0.62` is below the engine's internal `0.65` bar and `min_rr=1.8` is below `max(2.2, default_rr=2.5)`.

## 4. Fixed-Fraction Equity Line (Start `600.0` USC, No Lot Cap)

| Variant | 1% Risk (Eq / MaxDD%) | 3% Risk (Eq / MaxDD%) | 6% Risk (Eq / MaxDD%) | 12% Risk (Eq / MaxDD%) |
| --- | ---: | ---: | ---: | ---: |
| `A_baseline` | 53.17 / 93.12% | 0.01 / 100.00% | 0.00 / 100.00% | 0.00 / 100.00% |
| `G_v320_adx28_ema2.0` | 482.61 / 55.46% | 34.59 / 98.52% | 0.00 / 100.00% | 0.00 / 100.00% |
| `G_v330_adx28_ema1.5_st2.2` | 887.46 / 33.25% | 307.26 / 88.05% | 0.62 / 99.99% | 0.00 / 100.00% |
| `G_v320_genome_ov` | 693.78 / 47.93% | 159.46 / 92.44% | 0.24 / 99.99% | 0.00 / 100.00% |
| `G_v330_genome_ov` | 671.35 / 35.18% | 189.98 / 88.15% | 0.76 / 99.96% | 0.00 / 100.00% |

## 5. 4-Fold Chronological Walk-Forward Detail

| Variant | F1 (N / Exp / DD) | F2 (N / Exp / DD) | F3 (N / Exp / DD) | F4 (N / Exp / DD) | OOS Exp (R) | OOS DD (R) | Beats Base |
| --- | --- | --- | --- | --- | ---: | ---: | --- |
| `A_baseline` | 1598 / -0.0472 / 91.94 | 1597 / -0.0088 / 64.60 | 1665 / -0.0062 / 78.40 | 1623 / -0.0459 / 119.68 | -0.0203 | 165.27 | BASE |
| `G_v320_adx28_ema2.0` | 903 / -0.0394 / 52.53 | 903 / +0.0353 / 37.40 | 949 / -0.0080 / 44.72 | 855 / +0.0318 / 35.52 | +0.0190 | 58.95 | 2/3 |
| `G_v330_adx28_ema1.5_st2.2` | 711 / -0.0027 / 32.38 | 730 / +0.0469 / 33.21 | 751 / +0.0213 / 22.45 | 677 / +0.0330 / 34.43 | +0.0337 | 34.43 | 3/3 |
| `G_v320_genome_ov` | 731 / -0.0027 / 32.96 | 749 / +0.0587 / 28.67 | 794 / +0.0005 / 37.09 | 720 / +0.0031 / 38.32 | +0.0206 | 55.41 | 3/3 |
| `G_v330_genome_ov` | 604 / +0.0066 / 26.38 | 598 / +0.0338 / 26.49 | 635 / +0.0298 / 20.88 | 575 / -0.0113 / 29.85 | +0.0181 | 33.47 | 3/3 |

## 6. Key Observations & Risk Caveats

- Without genome overrides (`sl_atr=1.0`), `G_v330` outperforms `G_v320` on every R-metric: `+0.0246R` vs `+0.0044R` expectancy, PF `1.042` vs `1.007`, MaxDD `34.43R` vs `58.95R` (-42%), and OOS expectancy `+0.0337R` vs `+0.0190R` (beating baseline in 3/3 OOS folds vs 2/3).
- With the active evolution genome overrides (`min_confidence=0.62`, `min_rr=1.8`, `default_sl_atr=1.2`), `G_v330` still beats `G_v320` on full-sample expectancy (`+0.0152R` vs `+0.0149R`), win rate (`42.70%` vs `42.65%`), and MaxDD (`33.47R` vs `55.41R`, -40%), while OOS expectancy is slightly lower (`+0.0181R` vs `+0.0206R`). Both profiles hit early live-rule ruin (`98.51` and `98.09 USC`, `< 100 USC` floor) on this specific start sequence when combined with `min_target_lot=0.15` and `12%` risk.
- At `12%` risk per trade, fixed-fraction (`FF`) volatility drag drives every variant to `0.0 USC` (`100%` DD). Even `G_v330` only compounds positively in uncapped FF at `1%` risk (`887.46 USC`, `33.25%` DD). Capped-3.0-lot `Eq Live` numbers (`690k-697k USC`) are highly path-dependent and should not be used to judge edge.
