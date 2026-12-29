# SuperChart AGI v3.2.0 — Walk-Forward Backtest Evidence Report

Base commit: `dc848c2c40d0af837b0c88c9aa46f89dc37f0506` (v3.1.0)
Branch: `superchart-x10-live`
Harness: [`trading_web/tools/backtest_quant.py`](../../trading_web/tools/backtest_quant.py) (strictly read-only toward MT5)

## 1. Dataset & Execution Assumptions

| Field | Value |
| --- | --- |
| Symbol | `XAUUSDc` |
| Timeframe | `M5` |
| Bars | `100,000` (paged `copy_rates_from_pos`, 50,000-bar chunks) |
| Period (UTC) | `2025-07-31T19:00:00+00:00` → `2026-12-29T21:40:00+00:00` |
| Spread modeled | `200.0` pts (`$0.200`) |
| Symbol spec (MT5) | `digits=3`, `point=0.001`, `tick_size=0.001`, `tick_value=0.1`, `contract_size=1.0`, `lot_min=0.01`, `lot_step=0.01`, `lot_max=200.0`, `stops_level=0`, `vpp=100.0` USC/unit/lot |
| Start equity | `600.0` USC |
| ATR14 distribution | median=`$4.649`, mean=`$5.441`, p10=`$2.572`, p90=`$8.651` (`$0.20` spread = `4.30%` of median ATR / 1R) |
| 0-spread baseline diagnostic | `n=6399`, WR=`41.13%`, exp=`+0.0217R`, PF=`1.036`, MaxDD=`61.43R` (spread turns gross `+0.0217R` into net `-0.0269R`) |
| Runtime | `128.41s` |

### Methodology & Honest Caveats

- **Real code paths reused**: every signal calls `trading_web.quant_gold.evaluate_quant_gold` directly, every trailing SL step calls `trading_web.live_auto.compute_trailing_sl`, and every live-rule lot calculation calls `trading_web.live_auto.size_live_volume`. O(N) feature precomputation is unit-tested against `indicators.compute_features` to `1e-9` parity on both `bar_close` and `forming` bars.
- **Causal fills & ties**: entries fill at bar `j` open (`ask` for BUY, `bid` for SELL). SL/TP are checked against bar `j` high/low BEFORE calling `compute_trailing_sl` at bar `j` close (so trailing updates apply starting at bar `j+1`). When both SL and TP sit inside the same bar, **SL wins**. Gap opens fill at bar open beyond SL/TP.
- **`bar_close` vs `forming`**: `forming` models the first tick of bar `j` (`o=h=l=c=bar[j].o, v=1.0`, zero lookahead) appended to `bars[:j]`. Note that live `TradingWebApp.build_council_snapshot` already strips `bars[-1]` when `forming_last=True`, so `bar_close` matches the closed-bar feed currently used in production.
- **Fixed-fraction vs Live-rule sizing & the capped-3.0-lot path artifact**:
  - Fixed-fraction (`FF`) compounds strictly as `eq *= (1 + risk_pct/100 * pnl_r)` with no lot cap. At `12%` risk on any variant with negative or near-zero expectancy and 34-244R drawdown, volatility drag forces FF to `0.0 USC` (`100%` DD).
  - Live-rule (`Live`) applies `min_target_lot=0.15`, `max_volume=3.0`, `hard_max_risk_pct=32.0`, and `min_account_equity_usc=100.0`. Because `max_volume=3.0` caps position size once equity rises past ~`15,000 USC`, **effective risk % drops below 1%** into linear fixed-3.0-lot dollar trading. That causes extreme path dependency: e.g., `B_ema_dist_1.0` (`-0.0442R`) ends at `292,821.9 USC` and `E_adx_28` (`-0.0127R`) ends at `824,530.1 USC` solely because an early run survived to reach the 3.0-lot cap during a higher-dollar-ATR period, whereas `B_ema_dist_1.5` (`+0.0036R`) still ruins at `88.6 USC` on a different early sequence. **Always judge edge by R-expectancy, profit factor, and walk-forward MaxDD(R), never by capped-lot ending USC.**

## 2. Full Variant Comparison Table (A–G)

| Variant | Trades | Win% | Avg/Exp (R) | Total R | PF | MaxDD (R) | DD% FF | DD% Live | LoseStrk | Eq FF (USC) | Eq Live (USC) | Live N/Skip | OOS Pass |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `A_baseline` | 6483 | 39.15 | -0.0269 | -174.46 | 0.956 | 201.04 | 100.0 | 96.4 | 13 | 0.0 | 89.1 (RUIN) | 111/11 | BASE |
| `A_pyramid_be` | 8253 | 39.36 | -0.0201 | -165.93 | 0.967 | 209.54 | 100.0 | 98.0 | 13 | 0.0 | 79.5 (RUIN) | 120/14 | NO |
| `B_rsi_22` | 6450 | 39.21 | -0.0261 | -168.62 | 0.957 | 195.20 | 100.0 | 96.0 | 13 | 0.0 | 99.0 (RUIN) | 103/14 | PASS |
| `B_rsi_25` | 6301 | 39.26 | -0.0259 | -163.49 | 0.958 | 190.76 | 100.0 | 96.5 | 12 | 0.0 | 99.8 (RUIN) | 96/6 | NO |
| `B_rsi_28` | 5954 | 39.84 | -0.0189 | -112.28 | 0.969 | 137.47 | 100.0 | 96.2 | 12 | 0.0 | 94.5 (RUIN) | 100/8 | PASS |
| `B_rsi_30` | 5582 | 39.97 | -0.0176 | -98.00 | 0.971 | 124.92 | 100.0 | 96.2 | 16 | 0.0 | 81.9 (RUIN) | 65/15 | PASS |
| `B_ema_dist_1.0` | 2912 | 40.21 | -0.0442 | -128.74 | 0.927 | 157.84 | 100.0 | 97.2 | 13 | 0.0 | 292,821.9 | 2549/0 | NO |
| `B_ema_dist_1.5` | 4341 | 40.91 | +0.0036 | +15.78 | 1.006 | 71.61 | 100.0 | 94.5 | 18 | 0.0 | 88.6 (RUIN) | 79/2 | PASS |
| `B_ema_dist_2.0` | 5368 | 40.46 | -0.0060 | -32.07 | 0.990 | 73.64 | 100.0 | 97.3 | 15 | 0.0 | 83.9 (RUIN) | 69/13 | PASS |
| `C_forming` | 6656 | 39.12 | -0.0184 | -122.20 | 0.970 | 146.42 | 100.0 | 92.6 | 14 | 0.0 | 93.1 (RUIN) | 80/0 | PASS |
| `D_be_0.8` | 6835 | 43.07 | -0.0233 | -159.38 | 0.959 | 187.83 | 100.0 | 96.5 | 13 | 0.0 | 95.8 (RUIN) | 106/2 | PASS |
| `D_be_1.2` | 6248 | 36.33 | -0.0257 | -160.39 | 0.960 | 192.43 | 100.0 | 97.6 | 13 | 0.0 | 76.8 (RUIN) | 113/5 | NO |
| `D_start_1.5` | 6711 | 38.97 | -0.0315 | -211.56 | 0.949 | 244.22 | 100.0 | 97.9 | 13 | 0.0 | 85.3 (RUIN) | 116/2 | NO |
| `D_start_2.2` | 6381 | 39.13 | -0.0245 | -156.02 | 0.960 | 180.91 | 100.0 | 96.0 | 13 | 0.0 | 89.5 (RUIN) | 111/11 | PASS |
| `D_mult_0.8` | 6500 | 39.23 | -0.0283 | -184.21 | 0.954 | 210.64 | 100.0 | 96.2 | 13 | 0.0 | 97.0 (RUIN) | 99/8 | NO |
| `D_mult_1.5` | 6463 | 39.21 | -0.0266 | -171.98 | 0.957 | 199.99 | 100.0 | 97.0 | 13 | 0.0 | 74.5 (RUIN) | 111/13 | PASS |
| `E_adx_18` | 8192 | 38.92 | -0.0263 | -215.11 | 0.957 | 239.56 | 100.0 | 95.3 | 20 | 0.0 | 77.1 (RUIN) | 140/6 | NO |
| `E_adx_28` | 4419 | 39.40 | -0.0127 | -56.09 | 0.979 | 79.65 | 100.0 | 79.5 | 14 | 0.0 | 824,530.1 | 3714/0 | PASS |
| `E_pullback_off` | 5979 | 38.87 | -0.0296 | -176.75 | 0.952 | 209.12 | 100.0 | 96.1 | 15 | 0.0 | 94.5 (RUIN) | 90/18 | NO |
| `E_adx_28_pullback_off` | 3780 | 39.21 | -0.0128 | -48.46 | 0.979 | 89.26 | 100.0 | 98.2 | 12 | 0.0 | 91.9 (RUIN) | 338/35 | PASS |
| `F_risk_6` | 6483 | 39.15 | -0.0269 | -174.46 | 0.956 | 201.04 | 100.0 | 95.2 | 13 | 0.0 | 65.5 (RUIN) | 115/18 | NO |
| `F_risk_9` | 6483 | 39.15 | -0.0269 | -174.46 | 0.956 | 201.04 | 100.0 | 95.8 | 13 | 0.0 | 80.4 (RUIN) | 113/9 | NO |
| `F_risk_12` | 6483 | 39.15 | -0.0269 | -174.46 | 0.956 | 201.04 | 100.0 | 96.4 | 13 | 0.0 | 89.1 (RUIN) | 111/11 | NO |
| `G_v320_adx28_ema2.0` | 3610 | 41.00 | +0.0044 | +15.83 | 1.007 | 58.95 | 100.0 | 81.9 | 14 | 0.0 | 696,657.5 | 3128/0 | PASS |
| `G_v320_risk_6` | 3610 | 41.00 | +0.0044 | +15.83 | 1.007 | 58.95 | 100.0 | 65.0 | 14 | 0.0 | 630,825.7 | 3128/0 | PASS |
| `G_v320_risk_9` | 3610 | 41.00 | +0.0044 | +15.83 | 1.007 | 58.95 | 100.0 | 71.7 | 14 | 0.0 | 689,256.3 | 3128/0 | PASS |
| `G_v330_adx28_ema1.5_st2.2` | 2869 | 41.44 | +0.0246 | +70.69 | 1.042 | 34.43 | 100.0 | 73.7 | 13 | 0.0 | 690,121.3 | 2502/0 | PASS |

Note: `A_baseline` is pinned to v3.1.0 parameters (`quant_adx_floor=22.0, quant_pullback_enabled=True, quant_rsi_no_chase_floor=20.0, quant_max_dist_ema20_atr=3.0`) so baseline comparisons stay reproducible after upgrading the profile. `G_v320_*` rows reflect the v3.2.0 profile settings; `G_v330_adx28_ema1.5_st2.2` is a research reference only (not enabled in v3.2.0).

### Trailing 3×3×3 Grid Summary (Pinned v3.1.0 Baseline Signals)

Full grid `{0.8, 1.0, 1.2} × {1.5, 1.8, 2.2} × {0.8, 1.0, 1.5}` sorted by `(OOS pass, OOS expectancy_R)`:

| BE (R) | Trail Start (R) | ATR Mult | All N | All Exp (R) | PF | MaxDD (R) | F1 Exp | F2 Exp | F3 Exp | F4 Exp | OOS Exp (R) | OOS DD (R) | OOS Pass |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1.2 | 2.2 | 1.5 | 6134 | -0.0219 | 0.966 | 167.02 | -0.0526 | -0.0038 | +0.0118 | -0.0440 | -0.0118 | 133.69 | PASS |
| 0.8 | 2.2 | 1.5 | 6725 | -0.0219 | 0.962 | 174.18 | -0.0518 | -0.0049 | +0.0069 | -0.0388 | -0.0120 | 136.62 | PASS |
| 1.2 | 2.2 | 1.0 | 6140 | -0.0223 | 0.965 | 168.37 | -0.0517 | -0.0039 | +0.0108 | -0.0452 | -0.0126 | 135.82 | PASS |
| 0.8 | 2.2 | 1.0 | 6729 | -0.0218 | 0.962 | 174.11 | -0.0498 | -0.0057 | +0.0066 | -0.0396 | -0.0127 | 138.31 | PASS |
| 1.2 | 2.2 | 0.8 | 6143 | -0.0227 | 0.965 | 171.14 | -0.0515 | -0.0043 | +0.0110 | -0.0468 | -0.0132 | 138.01 | PASS |
| 0.8 | 2.2 | 0.8 | 6736 | -0.0222 | 0.961 | 177.00 | -0.0492 | -0.0059 | +0.0066 | -0.0415 | -0.0134 | 142.27 | PASS |
| 1.0 | 2.2 | 1.5 | 6376 | -0.0246 | 0.960 | 182.54 | -0.0555 | -0.0034 | +0.0013 | -0.0417 | -0.0144 | 136.85 | PASS |
| 1.0 | 2.2 | 1.0 | 6381 | -0.0245 | 0.960 | 180.91 | -0.0534 | -0.0035 | +0.0010 | -0.0429 | -0.0150 | 138.00 | PASS |
| 1.0 | 2.2 | 0.8 | 6384 | -0.0246 | 0.960 | 182.39 | -0.0533 | -0.0033 | +0.0010 | -0.0439 | -0.0152 | 139.49 | PASS |
| 0.8 | 1.8 | 1.5 | 6818 | -0.0238 | 0.959 | 190.47 | -0.0479 | -0.0096 | +0.0026 | -0.0413 | -0.0159 | 151.72 | PASS |
| 1.2 | 1.5 | 1.0 | 6480 | -0.0326 | 0.950 | 244.52 | -0.0574 | -0.0176 | -0.0039 | -0.0523 | -0.0244 | 192.16 | NO |
| 1.2 | 1.5 | 0.8 | 6501 | -0.0332 | 0.949 | 249.15 | -0.0537 | -0.0216 | -0.0015 | -0.0570 | -0.0265 | 202.84 | NO |
| 1.0 | 1.5 | 0.8 | 6732 | -0.0328 | 0.947 | 253.48 | -0.0513 | -0.0210 | -0.0068 | -0.0529 | -0.0268 | 203.07 | NO |

Every single combination in the 27-point trailing grid on baseline signals still has negative full-sample expectancy (`-0.0218R` to `-0.0332R`). Trailing tuning alone does not create positive edge without filtering overextended / weak-ADX entries.

## 3. 4-Fold Chronological Walk-Forward Analysis

Fold boundaries (all folds contain **677–2,134 trades**, far above the 30-trade significance floor):

- **F1**: `2025-08-01T00:10:00+00:00` → `2025-12-08T00:00:00+00:00`
- **F2**: `2025-12-08T00:05:00+00:00` → `2026-04-16T22:00:00+00:00`
- **F3**: `2026-04-16T22:05:00+00:00` → `2026-08-21T20:45:00+00:00`
- **F4**: `2026-08-21T20:50:00+00:00` → `2026-12-29T21:40:00+00:00`

Strict OOS pass rule across `F2, F3, F4`: every OOS fold `n >= 30`, aggregate OOS `exp_R > A_baseline (-0.0203R)`, beats `A_baseline` in `>= 2/3` OOS folds, `OOS MaxDD(R) <= 165.274R`, and `Full MaxDD(R) <= 201.037R`.

| Variant | F1 (N / Exp / DD) | F2 (N / Exp / DD) | F3 (N / Exp / DD) | F4 (N / Exp / DD) | OOS Exp | OOS DD | Beat | Verdict / Reason |
| --- | --- | --- | --- | --- | ---: | ---: | ---: | --- |
| `A_baseline` | 1598 / -0.0472 / 91.9 | 1597 / -0.0088 / 64.6 | 1665 / -0.0062 / 78.4 | 1623 / -0.0459 / 119.7 | -0.0203 | 165.27 | - | BASE |
| `A_pyramid_be` | 2015 / -0.0338 / 103.1 | 2002 / -0.0111 / 70.3 | 2134 / +0.0125 / 78.2 | 2102 / -0.0487 / 164.0 | -0.0157 | 173.71 | 1/3 | NO: folds_beating_base=1/3; oos_dd_r(173.705)>base(165.274); full_dd_r(209.539)>base(201.037) |
| `B_rsi_22` | 1589 / -0.0462 / 85.5 | 1583 / -0.0116 / 65.1 | 1661 / -0.0037 / 72.9 | 1617 / -0.0437 / 117.2 | -0.0196 | 161.64 | 2/3 | PASS |
| `B_rsi_25` | 1538 / -0.0430 / 84.1 | 1557 / -0.0181 / 76.8 | 1625 / -0.0118 / 81.4 | 1581 / -0.0316 / 100.3 | -0.0204 | 160.00 | 1/3 | NO: oos_exp(-0.0204)<=base(-0.0203); folds_beating_base=1/3 |
| `B_rsi_28` | 1455 / -0.0330 / 66.1 | 1481 / -0.0039 / 75.2 | 1535 / -0.0056 / 67.8 | 1483 / -0.0336 / 90.6 | -0.0143 | 134.53 | 3/3 | PASS |
| `B_rsi_30` | 1361 / -0.0339 / 66.5 | 1395 / +0.0018 / 60.3 | 1431 / -0.0059 / 72.0 | 1395 / -0.0330 / 86.8 | -0.0123 | 106.26 | 3/3 | PASS |
| `B_ema_dist_1.0` | 700 / -0.0373 / 59.6 | 719 / -0.0019 / 27.2 | 757 / -0.0773 / 83.8 | 736 / -0.0581 / 65.2 | -0.0464 | 130.68 | 1/3 | NO: oos_exp(-0.0464)<=base(-0.0203); folds_beating_base=1/3 |
| `B_ema_dist_1.5` | 1064 / -0.0106 / 43.3 | 1071 / +0.0244 / 51.7 | 1122 / +0.0005 / 55.1 | 1084 / +0.0003 / 44.2 | +0.0082 | 71.61 | 3/3 | PASS |
| `B_ema_dist_2.0` | 1312 / -0.0271 / 56.1 | 1323 / +0.0091 / 67.9 | 1390 / +0.0035 / 59.5 | 1343 / -0.0100 / 60.6 | +0.0008 | 73.64 | 3/3 | PASS |
| `C_forming` | 1650 / -0.0622 / 122.6 | 1621 / +0.0403 / 50.1 | 1722 / +0.0094 / 47.5 | 1663 / -0.0608 / 137.0 | -0.0039 | 142.01 | 2/3 | PASS |
| `D_be_0.8` | 1689 / -0.0440 / 94.5 | 1677 / -0.0104 / 65.6 | 1763 / +0.0009 / 65.5 | 1706 / -0.0405 / 112.5 | -0.0165 | 153.24 | 2/3 | PASS |
| `D_be_1.2` | 1543 / -0.0442 / 86.6 | 1535 / -0.0087 / 65.7 | 1604 / -0.0012 / 76.1 | 1566 / -0.0491 / 121.8 | -0.0196 | 167.64 | 2/3 | NO: oos_dd_r(167.636)>base(165.274) |
| `D_start_1.5` | 1652 / -0.0540 / 113.1 | 1648 / -0.0151 / 68.7 | 1729 / -0.0087 / 88.3 | 1682 / -0.0490 / 129.0 | -0.0242 | 187.55 | 0/3 | NO: oos_exp(-0.0242)<=base(-0.0203); folds_beating_base=0/3; oos_dd_r(187.554)>base(165.274); full_dd_r(244.223)>base(201.037) |
| `D_start_2.2` | 1573 / -0.0534 / 98.2 | 1575 / -0.0035 / 59.7 | 1644 / +0.0010 / 74.1 | 1589 / -0.0429 / 111.6 | -0.0150 | 138.00 | 3/3 | PASS |
| `D_mult_0.8` | 1605 / -0.0444 / 90.1 | 1598 / -0.0136 / 66.7 | 1667 / -0.0053 / 75.9 | 1630 / -0.0505 / 126.1 | -0.0231 | 178.13 | 1/3 | NO: oos_exp(-0.0231)<=base(-0.0203); folds_beating_base=1/3; oos_dd_r(178.126)>base(165.274); full_dd_r(210.640)>base(201.037) |
| `D_mult_1.5` | 1596 / -0.0503 / 96.7 | 1591 / -0.0087 / 62.1 | 1662 / -0.0044 / 76.2 | 1614 / -0.0436 / 116.9 | -0.0188 | 158.43 | 3/3 | PASS |
| `E_adx_18` | 2064 / -0.0698 / 161.5 | 2037 / +0.0038 / 52.4 | 2059 / -0.0057 / 88.5 | 2032 / -0.0330 / 113.4 | -0.0116 | 147.93 | 3/3 | NO: full_dd_r(239.561)>base(201.037) |
| `E_adx_28` | 1122 / -0.0554 / 70.9 | 1101 / +0.0147 / 42.6 | 1146 / +0.0125 / 38.7 | 1050 / -0.0233 / 57.1 | +0.0018 | 79.65 | 3/3 | PASS |
| `E_pullback_off` | 1486 / -0.0520 / 96.9 | 1465 / +0.0073 / 50.5 | 1546 / -0.0248 / 95.5 | 1482 / -0.0484 / 112.8 | -0.0221 | 185.58 | 1/3 | NO: oos_exp(-0.0221)<=base(-0.0203); folds_beating_base=1/3; oos_dd_r(185.581)>base(165.274); full_dd_r(209.119)>base(201.037) |
| `E_adx_28_pullback_off` | 979 / -0.0770 / 89.3 | 933 / +0.0378 / 33.1 | 990 / -0.0062 / 62.5 | 878 / -0.0026 / 37.1 | +0.0096 | 86.62 | 2/3 | PASS |
| `F_risk_6` | 1598 / -0.0472 / 91.9 | 1597 / -0.0088 / 64.6 | 1665 / -0.0062 / 78.4 | 1623 / -0.0459 / 119.7 | -0.0203 | 165.27 | 0/3 | NO: oos_exp(-0.0203)<=base(-0.0203); folds_beating_base=0/3 |
| `F_risk_9` | 1598 / -0.0472 / 91.9 | 1597 / -0.0088 / 64.6 | 1665 / -0.0062 / 78.4 | 1623 / -0.0459 / 119.7 | -0.0203 | 165.27 | 0/3 | NO: oos_exp(-0.0203)<=base(-0.0203); folds_beating_base=0/3 |
| `F_risk_12` | 1598 / -0.0472 / 91.9 | 1597 / -0.0088 / 64.6 | 1665 / -0.0062 / 78.4 | 1623 / -0.0459 / 119.7 | -0.0203 | 165.27 | 0/3 | NO: oos_exp(-0.0203)<=base(-0.0203); folds_beating_base=0/3 |
| `G_v320_adx28_ema2.0` | 903 / -0.0394 / 52.5 | 903 / +0.0353 / 37.4 | 949 / -0.0080 / 44.7 | 855 / +0.0318 / 35.5 | +0.0190 | 58.95 | 2/3 | PASS |
| `G_v320_risk_6` | 903 / -0.0394 / 52.5 | 903 / +0.0353 / 37.4 | 949 / -0.0080 / 44.7 | 855 / +0.0318 / 35.5 | +0.0190 | 58.95 | 2/3 | PASS |
| `G_v320_risk_9` | 903 / -0.0394 / 52.5 | 903 / +0.0353 / 37.4 | 949 / -0.0080 / 44.7 | 855 / +0.0318 / 35.5 | +0.0190 | 58.95 | 2/3 | PASS |
| `G_v330_adx28_ema1.5_st2.2` | 711 / -0.0027 / 32.4 | 730 / +0.0469 / 33.2 | 751 / +0.0213 / 22.4 | 677 / +0.0330 / 34.4 | +0.0337 | 34.43 | 3/3 | PASS |

## 4. Risk % Trade-Off (Speed vs Ruin)

Comparing `F_risk_{6,9,12}` (v3.1.0 baseline, `-0.0269R`) vs `G_v320_risk_{6,9}` / `G_v320_adx28_ema2.0` (`+0.0044R`) from `600.0 USC`:

| Variant | Risk% | Exp (R) | MaxDD (R) | DD% FF | Eq FF | DD% Live | Eq Live (USC) | Ruined |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `F_risk_6` | 6% | -0.0269 | 201.04 | 100.0 | 0.0 | 95.2 | 65.5 | YES |
| `F_risk_9` | 9% | -0.0269 | 201.04 | 100.0 | 0.0 | 95.8 | 80.4 | YES |
| `F_risk_12` | 12% | -0.0269 | 201.04 | 100.0 | 0.0 | 96.4 | 89.1 | YES |
| `G_v320_risk_6` | 6% | +0.0044 | 58.95 | 100.0 | 0.0 | 65.0 | 630,825.7 | NO |
| `G_v320_risk_9` | 9% | +0.0044 | 58.95 | 100.0 | 0.0 | 71.7 | 689,256.3 | NO |
| `G_v320_adx28_ema2.0` | 12% | +0.0044 | 58.95 | 100.0 | 0.0 | 81.9 | 696,657.5 | NO |

Diagnostic Kelly-scale reference from the combination sweep (`ema1.5+adx28`, `+0.0205R`, `39.11R DD`): FF ending equity from 600 USC is `797` at `1%`, `227` at `3%`, `0` at `6%`, `0` at `12%`. Even with positive `+0.0044R` to `+0.0246R` expectancy, `12%` risk per trade sits far above the Kelly fraction; `max_risk_pct=12.0` is retained in v3.2.0 only to preserve the owner x10 profile contract and should be reconsidered before scaling capital.

## 5. Monthly Breakdown

### 5.1 `A_baseline` (v3.1.0, 12% risk)

| Month | Trades | Win% | Exp (R) | Total R | PF | MaxDD (R) | LoseStrk | Seq FF Start→End |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 2025-08 | 333 | 33.3 | -0.1356 | -45.14 | 0.799 | 58.99 | 12 | 600.00 → 0.03 |
| 2025-09 | 417 | 41.0 | -0.0040 | -1.65 | 0.993 | 23.70 | 8 | 0.03 → 0.00 |
| 2025-10 | 438 | 39.3 | +0.0040 | +1.76 | 1.007 | 38.49 | 12 | 0.00 → 0.00 |
| 2025-11 | 315 | 38.1 | -0.0931 | -29.34 | 0.850 | 41.73 | 11 | 0.00 → 0.00 |
| 2025-12 | 384 | 40.9 | +0.0250 | +9.60 | 1.042 | 27.08 | 9 | 0.00 → 0.00 |
| 2026-01 | 356 | 43.0 | +0.0886 | +31.56 | 1.155 | 23.46 | 9 | 0.00 → 0.00 |
| 2026-02 | 336 | 32.4 | -0.1356 | -45.56 | 0.799 | 52.73 | 10 | 0.00 → 0.00 |
| 2026-03 | 421 | 39.9 | +0.0546 | +23.00 | 1.090 | 33.16 | 11 | 0.00 → 0.00 |
| 2026-04 | 375 | 37.1 | -0.0451 | -16.92 | 0.928 | 43.74 | 8 | 0.00 → 0.00 |
| 2026-05 | 380 | 39.5 | -0.0724 | -27.52 | 0.887 | 59.07 | 9 | 0.00 → 0.00 |
| 2026-06 | 401 | 38.1 | -0.0401 | -16.09 | 0.935 | 27.09 | 8 | 0.00 → 0.00 |
| 2026-07 | 403 | 39.5 | +0.0120 | +4.85 | 1.019 | 29.02 | 9 | 0.00 → 0.00 |
| 2026-08 | 402 | 42.8 | +0.0714 | +28.72 | 1.124 | 18.19 | 10 | 0.00 → 0.00 |
| 2026-09 | 410 | 39.5 | -0.0829 | -33.97 | 0.863 | 52.95 | 13 | 0.00 → 0.00 |
| 2026-10 | 388 | 38.9 | -0.0695 | -26.96 | 0.886 | 43.79 | 10 | 0.00 → 0.00 |
| 2026-11 | 357 | 39.8 | -0.0431 | -15.39 | 0.929 | 34.44 | 10 | 0.00 → 0.00 |
| 2026-12 | 367 | 40.6 | -0.0419 | -15.38 | 0.929 | 40.14 | 12 | 0.00 → 0.00 |

### 5.2 `G_v320_adx28_ema2.0` (v3.2.0 adopted filters, 12% risk)

| Month | Trades | Win% | Exp (R) | Total R | PF | MaxDD (R) | LoseStrk | Seq FF Start→End |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 2025-08 | 174 | 39.1 | +0.0121 | +2.11 | 1.020 | 25.71 | 8 | 600.00 → 68.70 |
| 2025-09 | 252 | 40.9 | -0.0561 | -14.13 | 0.906 | 27.90 | 9 | 68.70 → 0.58 |
| 2025-10 | 240 | 40.4 | +0.0129 | +3.09 | 1.022 | 20.37 | 8 | 0.58 → 0.04 |
| 2025-11 | 189 | 35.5 | -0.1472 | -27.82 | 0.773 | 31.23 | 9 | 0.04 → 0.00 |
| 2025-12 | 213 | 42.2 | +0.0974 | +20.74 | 1.168 | 14.50 | 7 | 0.00 → 0.00 |
| 2026-01 | 213 | 43.7 | +0.0846 | +18.01 | 1.150 | 18.86 | 11 | 0.00 → 0.00 |
| 2026-02 | 180 | 33.9 | -0.1302 | -23.43 | 0.803 | 32.36 | 7 | 0.00 → 0.00 |
| 2026-03 | 232 | 42.2 | +0.0914 | +21.21 | 1.158 | 22.81 | 14 | 0.00 → 0.00 |
| 2026-04 | 214 | 40.2 | +0.0231 | +4.94 | 1.039 | 29.99 | 10 | 0.00 → 0.00 |
| 2026-05 | 208 | 41.8 | -0.0198 | -4.13 | 0.966 | 31.62 | 9 | 0.00 → 0.00 |
| 2026-06 | 234 | 40.2 | -0.0262 | -6.13 | 0.956 | 18.15 | 7 | 0.00 → 0.00 |
| 2026-07 | 231 | 39.8 | -0.0390 | -9.00 | 0.940 | 27.49 | 8 | 0.00 → 0.00 |
| 2026-08 | 227 | 43.2 | +0.0021 | +0.48 | 1.004 | 12.75 | 6 | 0.00 → 0.00 |
| 2026-09 | 203 | 41.9 | +0.0106 | +2.15 | 1.018 | 35.52 | 8 | 0.00 → 0.00 |
| 2026-10 | 216 | 42.1 | +0.0140 | +3.02 | 1.024 | 26.46 | 8 | 0.00 → 0.00 |
| 2026-11 | 184 | 44.0 | +0.0297 | +5.46 | 1.052 | 19.09 | 14 | 0.00 → 0.00 |
| 2026-12 | 200 | 44.5 | +0.0964 | +19.28 | 1.174 | 19.04 | 10 | 0.00 → 0.00 |

## 6. Implemented Changes vs Rejected Candidates

### Implemented in v3.2.0 (`trading_web/profiles/xauusd_x10_live.json` only; `trading_web/config.json` defaults stay conservative/OFF)

| Profile Key | Value | Evidence / Rationale |
| --- | --- | --- |
| `live.one_entry_per_signal_bar` | `true` (default `false`) | Eliminates double-entry clustering seen in live 2026-12-29 trades (same-bar pairs risking ~24% together). Audit block reason: `one_entry_per_bar`. |
| `live.pyramid_requires_breakeven` | `true` (default `false`) | Second concurrent same-direction own position allowed only after every open own position in that direction has SL at breakeven or better. Audit block reason: `pyramid_needs_breakeven`. |
| `live.sizing_equity_basis` | `"min_balance_equity"` (default `"equity"`) | Sizes lots and evaluates `max_risk_pct` on `min(balance, equity)` so `magic 0` floating profit never inflates lot size while floating loss still shrinks it. Daily loss stop & equity floor keep existing semantics. |
| `risk.quant_adx_floor` | `28.0` (code default `22.0`) | Single-axis `E_adx_28` beats baseline in 3/3 OOS folds (`+0.0018R` vs `-0.0203R`), cuts MaxDD 60% (`201.04R → 79.65R`). |
| `risk.quant_max_dist_ema20_atr` | `2.0` (code default `3.0`) | Single-axis `B_ema_dist_2.0` beats baseline in 4/4 folds (`+0.0008R` vs `-0.0203R`), cuts MaxDD 63% (`201.04R → 73.64R`). Combined with `quant_adx_floor=28.0`: `n=3,610`, `+0.0044R`, OOS `+0.0190R`, MaxDD `58.95R` (-71%), no regression in existing 249 tests. |

### Rejected / Deferred (no change in v3.2.0)

- **`quant_rsi_no_chase_floor` (kept `20.0`)**: redundant once EMA20 distance is capped; combining RSI `28`/`30` with `adx28+ema2.0` lowered OOS expectancy (`+0.0190R → +0.0180R / +0.0100R`) and worsened MaxDD (`58.95R → 60.30R / 65.32R`).
- **`quant_pullback_enabled` (kept `true`)**: turning OFF degraded both baseline (`-0.0296R`, DD `209.12R`) and `ema1.5+adx28` (`-0.0204R`, DD `92.78R`).
- **`C_forming` timing (kept closed-bar feed)**: worse than `bar_close` in F1 (`-0.0622R` vs `-0.0472R`) and F4 (`-0.0608R` vs `-0.0459R`), relies on first-tick approximation, and live `build_council_snapshot` already strips the forming bar when `forming_last=True`.
- **`trailing_be_r=1.0`, `trailing_start_r=1.8`, `trailing_atr_mult=1.0` (kept unchanged)**: `D_be_1.2`, `D_start_1.5`, `D_mult_0.8` failed OOS; `D_be_0.8` and `D_mult_1.5` gave negligible delta; all 27 grid points remained negative on baseline signals.
- **`max_risk_pct=12.0` (kept unchanged)**: retained to preserve the existing x10 contract; documented high variance/ruin risk above.
- **v3.3.0 research candidate (`quant_max_dist_ema20_atr=1.5` + `trailing_start_r=2.2` with `quant_adx_floor=28.0`)**: `G_v330_adx28_ema1.5_st2.2` achieved `n=2,869`, WR `41.44%`, exp `+0.0246R`, PF `1.042`, MaxDD `34.43R`, OOS `+0.0337R`. Deferred because `ema_dist=1.5` and `trailing_start_r=2.2` break untouched v3.1.0 assertions/fixtures in `test_x10_upgrade.py` and warrant forward validation first.

## 7. Pre-existing Reliability Fix

- Fixed a race in `TradingWebApp._run_council_job` (`trading_web/app.py`) where `job["status"]` flipped to `"done"` before `self._save_latest()` and `self.memory.update_decision(...)` finished, causing intermittent `TypeError` in `test_phase2.py::test_auto_close_closes_positions_and_records_outcome`. Verified 3/3 consecutive clean runs (`20/20` each).
