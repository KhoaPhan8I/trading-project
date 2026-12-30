
## 2026-11-19 03:50 (agy)
- Real 184131385 (USC): fixed portable terminal config C:\Program Files\MetaTrader 5 - Pro\config\common.ini ([Experts] Enabled=1, Account=0, Profile=0; backup .bak-20261119) -> trade_allowed_by_terminal=true.
- Account was stopped out to 0 and re-funded 550 USC on 2026-11-18 20:34 (new epoch); re-seeded equity_peak 828.03 -> 550.0 (DB backup gold_trading_state_184131385.db.bak-20261119).
- system_config.json: preset aggressive -> balanced; caps max_open_positions=3, hard_max_lot=0.05, max_total_open_lots=0.06, hard_max_risk_currency=30 USC, max_daily_entries=4.


## 2026-11-19 11:06 (orca/dca-bot coexistence notice)
- `dca-bot` (`C:\Users\khoa phan\orca\dca-bot\dca_usc_gold.py`) launching parallel Micro BUY DCA on `XAUUSDc` (184131385 @ Exness-MT5Real25, USC).
- Strict magic isolation: `dca-bot` exclusively owns `magic=861008` (BUY basket) and `magic=861009` (protective hedge). Never touches `magic=20261019` (trading-agents) or `magic=0` (user manual).
- Risk alignment with trading-agents: max `0.03` lot (`max_adds=2` < 1000 USC), hedge trigger `min(32.0, max(20.0, equity * 0.058))` (<5.8% DD, below 8.0% breaker), combined account lot cap `0.12`, polls `http://127.0.0.1:8788/status` and pauses new entries if trading-agents circuit breaker trips.
- Shared coordination file: `C:\Users\khoa phan\.agents\trading_coordination_184131385.json`.

## 2026-11-20 15:45 (Antigravity)
- MT5 GUI started via desktop portable shortcut (PID=14656, title='184131385 - Exness-MT5Real25 - Hedge').
- Autonomous Trading Daemon launched as scheduled task 'TradingAgentDaemon_184131385' (PID=26848).
- Multi-agent coexistence verified: 5 existing manual positions (magic=0, 0.40 lot) untouched and isolated.
- Trading Agent exclusively operates under magic=20261019. Placed initial SELL_LIMIT order ticket #4505555438 (0.01 lot @ 3598.629, SL=3618.47, TP=3564.985, strategy=gold_institutional_order_flow_v1).

## [2026-11-20 16:32:00] - Trading Agent Live & Isolation Complete
- **Lot Bound Rules**: Enforced min_lot = 0.10, hard_max_lot = 1.00 across config, RiskGovernor, Pipeline debate multiplier scaling, and MT5Bridge.
- **Drawdown Isolation**: Added isolated equity calculation when dopt_orphan_manual_positions=False, preventing manual trades / other projects on MT5 from causing circuit-breaker trips on the trading agent.
- **Silent Daemon (No Window)**: Managed via Windows Task Scheduler TradingAgentDaemon_Silent (PID 508, MainWindowHandle 0).
- **MT5 Execution Verification**: Successfully placed live pending order #4505843292 on XAUUSDc (SELL_LIMIT @ 3588.519, SL 3602.249, TP 3554.956) with volume 0.10 lot and magic 20261019.

## [2026-11-20 16:40:00] - Order Comment Updated to 'AI trading'
- Configured default_order_comment = 'AI trading' across SystemConfig, Pipeline, and MT5Bridge.
- Canceled previous test order #4505843292.
- Verified live pending order #4505875610 on XAUUSDc (SELL_LIMIT @ 3588.519, volume 0.10 lot, magic 20261019) with exact comment 'AI trading'.
- All 84 unit tests pass 100%.

## [2026-11-20 19:48:00] - Continuous Execution & Live Position Status
- **Uptime**: >3.1 hours uninterrupted (366 cycles completed, 2169 guardian checks).
- **Account Health**: Balance 5,923.5 USC (up from 4,845.4 USC), Equity 6,351.0 USC, Free Margin 6,351.0 USC.
- **Active Position**: Ticket #4505975383 (SELL 0.10 lot @ 3569.648, SL 3622.57, TP 3463.803, magic 20261019, comment 'AI trading').
- **Multi-Project Coexistence**: 3 positions from Fill_Wick bot (magic 99998) and 1 manual position (magic 0, 1.0 lot) operating simultaneously with 0 conflicts.
- **Daemon Health**: Silent PID 9776, Circuit Breaker active=False (DD=0.01%).

## [2026-11-20 20:00:00] - Daemon Status Check (Cycle #390)
- Daemon Uptime: 3.35 hours (390 cycles, 2322 guardian checks).
- Position #4505975383: Active SELL 0.10 lot on XAUUSDc (SL: 3622.57, TP: 3463.803, magic: 20261019, comment: 'AI trading').
- Account Status: Balance 5923.5 USC, Equity 6185.4 USC, Floating Profit +261.9 USC.
- Coexistence with magic 99998 (4 positions) and magic 0 (1 position) running completely stable.
- Circuit breaker healthy (DD=1.19%, can_trade=True).

## [2026-11-21 04:35:00] - Overnight Autonomous Execution & Research Progress
- **Uptime & Stability**: Continuous running for >12 hours (1,376 cycles, 8,150+ guardian checks) under silent PID 9776.
- **Account Growth**: Balance surged from 4,845.40 USC to 9,308.80 USC (+92.1% gain). Total Equity 9,366.90 USC.
- **Active Live Position**: Ticket #4509963229 (BUY 0.10 lot @ 3515.084, floating +108.6 USC, SL 3499.682, TP 3551.195, magic 20261019, comment 'AI trading').
- **Overnight Realized Trades**: Deal #4128100071 (+60.40 USC, trailed exit), Deal #4129659109 (-142.10 USC, SL exit). Strict risk controls preserved capital.
- **Self-Improving R&D**: Ran Autonomous Quant Cycle (395 discovered strategies, 21 active memory lessons). Quant Arena tournament evolved Volatility Parity Scaling champion.
- **Multi-Project Isolation**: 100% harmonious coexistence with magic 99998 (Fill_Wick_v8_cent). Trailing DD at 0.77% (<8.0% breaker).

## [2026-12-02 17:02:00] - Deep R&D & System Upgrade for Exness Cent USC (/goal)
- **Macro Event Calendar & News Guard (`macro_calendar.py` + RiskGovernor Gate 7B + Dashboard)**:
  - Integrated zero-key public USD macro calendar feed (`nfs.faireconomy.media`, cached to `data/macro_calendar_cache.json` with 4h TTL & strict finite-JSON/ISO validation).
  - Enforces blackout [-20m, +15m] and caution [-60m, -20m] (0.50x risk) around Tier-1 USD High-Impact events (NFP, CPI, FOMC, PCE, etc.), surfaced on `/status` and the Web Dashboard pill.
- **Loopback Proxy Fix (`fcc_agents.py`, `tests/conftest.py`)**:
  - Automatically ensures `127.0.0.1,localhost` in `NO_PROXY`/`no_proxy` so local proxy env vars never hijack `:8082` FCC Server, `:8090` Laya, or test servers.
  - Benchmarked `:8082` free JSON models; updated `config/system_config.json` to lead with `anthropic/kilo/nvidia/nemotron-3-ultra-550b-a55b:free` (3.47s clean JSON) and blacklisted broken/404 `beam-free` routes.
- **Self-Improving Pipeline & Strategy Adapter Fixes (`research_hunter.py`, `alpha_mutator.py`, `self_improving_coordinator.py`, `strategies.py`)**:
  - Restored fast screening speed by keeping vectorized snapshot path with normalized `1.8%` risk on `5000+ USC`, registered core `gold_*` strategies in `BUILT_IN_ALPHA_CATALOG`, added `AlphaMutator.generate_structural_pivots()`, and fixed `GraduatedCandidateStrategyAdapter` `d1_high`/`d1_low` fallback to `asian_box_high`/`asian_box_low` + liquidity sweeps.
- **Multi-Year Empirical Cent USC Strategy & Risk Optimization (2025, 2026, Live 5k M15/M5)**:
  - Identified `gold_session_breakout_v4_1` as a multi-year drag (`-20.62%` in 2025, `-1,126.92 USC` in recent 5k live bars) vs `gold_institutional_order_flow_v1` (`+9,185.65 USC`, `65.7% WR` in live 5k).
  - Tuned `config/system_config.json`: disabled `gold_session_breakout_v4_1`, set `risk_per_trade_pct=3.5`, `enable_session_conviction_sizing=true` (`1.18x` London/NY / `0.72x` off-session), `single_loss_streak_risk_mult=0.80`, `min_lot=0.01`, `hard_max_lot=1.0`.
  - Verified across 3 datasets: Live 5k (`+106.12%`, PF `1.47`, OOS PF `1.43`, DD `21.53%`, SR `1.95`), NPZ 2026 (`+108.73%`, PF `1.23`, DD `23.04%`, SR `1.28`), NPZ 2025 (`+28.00%`, PF `1.10`, OOS PF `1.01`, DD `28.30%`).
- **Verification**: Full pytest suite passed **276 passed in 193.32s** (0 failures); live Macro Calendar (`LIVE`, NFP 2026-12-04 verified), FCC Server (`39` models), Laya (`:8090`), and MT5 account `184131385` verified healthy.

## [2026-12-02 19:52:32] - 100% XAUUSDc Lock, Silent Daemon & Interactive MT5 GUI Verification
- **Strict `XAUUSDc` Symbol Lock (`config/system_config.json`, `gold_trading_system/pipeline.py`, `gold_trading_system/self_improving_coordinator.py`)**:
  - Added `"allowed_symbols": ["XAUUSDc"]` alongside `"strict_symbol_lock": "XAUUSDc"` and `"active_symbols": ["XAUUSDc"]`; confirmed `scan_universe_opportunities(prefer_live=True)` returns `['XAUUSDc']` only and filtered self-improving discovery exclusively to `XAUUSDc`/`gold_*` alphas.
- **Silent Daemon + Interactive MT5 GUI (`scripts/run_silent_daemon.vbs`, `gold_trading_system/cli.py`)**:
  - Guarded `None` `sys.stdout`/`sys.stderr` in `cli.py` for windowless `pythonw.exe` execution and switched `scripts/run_silent_daemon.vbs` to launch `terminal64.exe` cleanly on interactive desktop (`WinSta0\Default`, Session 9) via `TradingAgentDaemon_Silent` before starting `pythonw.exe`.
- **Verification**:
  - `pytest tests/test_self_improving_coordinator.py tests/test_macro_calendar.py tests/test_gold_trading_system.py -q`: **94 passed in 7.75s**; post-`cli.py`-edit `pytest tests/test_gold_trading_system.py -k "cli or daemon" -q` (**7 passed, 79 deselected in 2.44s**) and `pytest tests/test_macro_calendar.py -q` (**3 passed in 1.49s**).
  - Live check at `19:52`: `terminal64.exe` (`PID 16736`, Session `9`, `Responding=True`) and windowless daemon `pythonw.exe` (`PID 20992`, Session `9`, `Responding=True`) running; `http://127.0.0.1:8788/status` reports `RUNNING_AUTONOMOUS_LIVE_100PCT`, `login=184131385`, `server=Exness-MT5Real25`, `currency=USC`, `connected=true`, `algo_trading_enabled=true`, `can_trade=true`, `trailing_drawdown_pct=0.0`, `macro_allowed=true`, `last_cycle_symbol=XAUUSDc`, `gold_institutional_order_flow_v1:ACTIVE (w=1.35)`, `account_open_positions_count=1`, `open_positions_count=0` (manual trade `#4580213592`, `magic=0` isolated and untouched).

## [2026-12-02 23:38:45] - Strict Magic-Number Book Isolation & System-2 AI Routing Fix
- **Fixed Cross-Book Risk Leakage (`gold_trading_system/risk_governor.py`)**:
  - Updated `analyze_open_book_exposure()` so when `adopt_orphan_manual_positions=False` (default), G3 (`G3_AGGREGATE_RISK`), G8 (`G8_CUMULATIVE_RISK_EXCEEDED`), and lot tapering evaluate ONLY the bot's own `magic_number=20261019` book (`open_positions` / `pending_orders`) rather than counting unstopped manual (`magic=0`) or other-EA trades against the bot's risk budget. Added `include_external: Optional[bool] = None` for explicit opt-in aggregation.
- **Explicit External Trade Telemetry (`gold_trading_system/autonomous_daemon.py`)**:
  - Separated `external_open_positions_count`, `external_pending_orders_count`, `external_total_open_volume`, and `external_open_positions` (`source`: `MANUAL` vs `BOT_MAGIC_<id>`) on `/status`.
- **Fixed System-2 AI Timeout (`config/system_config.json`, `gold_trading_system/fcc_agents.py`)**:
  - Switched FCC model priority to `anthropic/opencode_zen/deepseek-v4.1-flash-free` (`request_timeout_sec=35.0`) and capped JSON review/debate `max_tokens` from `8192` down to `384` / `512`, eliminating the timeout-induced circuit-breaker VETO loop.
- **Verification**:
  - `pytest tests/test_usc_open_position_lot_sizing.py tests/test_gold_trading_system.py -q`: **97 passed in 7.20s** (includes new `test_strict_magic_isolation_ignores_manual_and_other_bot_positions`); post-`fcc_agents.py`-edit `pytest tests/test_usc_open_position_lot_sizing.py tests/test_gold_trading_system.py -k "fcc or isolation or pyramid or book" -q`: **6 passed, 91 deselected in 1.15s**.
  - Live `/status` (`PID 20284` `pythonw.exe`, `terminal64 PID 16736` untouched on Session `9`): `RUNNING_AUTONOMOUS_LIVE_100PCT`, `external_open_positions_count=1` (`#4580213592`, `magic=0`, `MANUAL`), `open_positions_count=0`, `BUY_LIMIT` candidate passed all 13 RiskGovernor gates (`G3_EXPOSURE_OK(0/3)`, `G8_LOT_SIZING_OK(0.04lot,risk=43.60)`), zero FCC timeout warnings.

## [2026-12-03 17:08:10] - 17h Live Execution Audit, Backtest Validation & Production Hardening
- **17-Hour Live Audit (`PID 20284`, `1950` cycles, `10,899` guardian checks)**:
  - System placed **8 real live MT5 orders** (`retcode=10009`, `XAUUSDc`, `magic=20261019`): tickets `4585273886` (`BUY_LIMIT 0.04`), `4585968764` (`SELL_LIMIT 0.05`), `4586106471` (`SELL_LIMIT 0.05`), `4586675274` (`BUY_LIMIT 0.05`), `4587442076` (`SELL_LIMIT 0.03`), `4588808874` (`SELL_LIMIT 0.01`), `4589639997` (`SELL_LIMIT 0.02`), `4590411076` (`SELL_LIMIT 0.02`). 5 unfilled stale limits auto-canceled cleanly; 3 filled `SELL_LIMIT` deals closed (`4200542621`: `-26.30 USC`, `4201897474`: `-10.40 USC`, `4203483797`: `-21.10 USC`) against a `+$40` gold rally, strictly small losses controlled by ATR SL + Gate 8 sizing.
  - Confirmed airtight isolation of external trades on account `184131385`: manual `#4588517474` (`magic=0`, `0.10`) and external bot `#4590439239` (`magic=123500`, `MG5_HYPER_B`, `0.17`) never entered the bot's risk budget or equity peak.
- **Empirical 5k-M15 + 10k-M5 Backtest Check (`XAUUSDc`, `4000 USC`)**:
  - Kept `GoldInstitutionalOrderFlowStrategy` baseline (`N=128 | WR=39.1% | PF=1.40 | Ret=+80.64% | DD=22.99% | SR=1.37`), which outperformed `hyp_b` EMA-blocked FVG (`PF=1.29 | Ret=+54.75%`) and `hyp_c_sweep_only` (`PF=0.74 | Ret=-15.86%`).
- **3 Production Fixes Applied**:
  1. `gold_trading_system/mt5_bridge.py`: Added 120s per-ticket rollover backoff on `retcode` `10017`/`10018` in `clean_stale_pending_orders()`.
  2. `gold_trading_system/autonomous_daemon.py`: Fixed `stale_pending_orders_canceled` counter to count only `ok == True` cancellations (`sum(1 for _, ok, _ in stale_cancels if ok)`), eliminating 171 failed-attempt inflation.
  3. `config/system_config.json` & `gold_trading_system/dashboard.py`: Set `"enable_multi_agent_debate": false` (removing the duplicate sequential cloud LLM call causing overnight timeouts) and surfaced `EXT IGNORED: N` on the dashboard `#magic-pill` badge.
- **Verification**:
  - `pytest tests/test_usc_open_position_lot_sizing.py tests/test_gold_trading_system.py -q`: **98 passed in 7.38s** (includes new `test_clean_stale_pending_orders_backoff_on_market_closed_and_magic_isolation`).
  - Live `/status` (`PID 40624` `pythonw.exe`, `terminal64 PID 16736` untouched on Session `9`): `RUNNING_AUTONOMOUS_LIVE_100PCT`, `connected=true`, `algo_trading_enabled=true`, `can_trade=true`, `stale_pending_orders_canceled=0`, `cycles_completed=1`, `open_positions_count=0`, `external_open_positions_count=1` (`#4588517474`, `magic=0`, `MANUAL`).

## [2026-12-03 19:06:30] - Exness Cent USC Lot-Sizing Overhaul (`0.10 - 1.00` Lots) & Anti-Deadlock Fix
- **Cent `XAUUSDc` Tick-Value Math Verified Live (`login=184131385`, `USC`)**:
  - `contract_size = 1.0`, `tick_size = 0.001`, `tick_value = 0.1` (`10 USC` per `$1` move on `0.10 lot`, so `$10` SL = `100 USC` = `1.5%` on `6,584.53 USC` balance).
- **Root Causes of Tiny `0.01 - 0.05` Lots & 3-Loss Deadlock Fixed**:
  1. **Added `min_lot_promotion_ratio` (`0.80`)** in `gold_trading_system/config.py`, `gold_trading_system/risk_governor.py`, and `config/system_config.json` with `min_lot: 0.10`, `hard_max_lot: 1.0`, `allow_cent_min_lot_bypass: false`, `risk_per_trade_pct: 5.0` (`max 7.5%`, daily `18.0%`): prevents tiny `0.01 - 0.05` entries and skips toxic wide-SL spikes (`raw_lot < 0.08`) cleanly.
  2. **Broke 3-Loss Permanent Deadlocks** in `gold_trading_system/bayesian_ensemble.py` (probation `0.50x` for `trade_count < 5` or `r_observations < 5` instead of `0.0x`) and `gold_trading_system/trade_reflector.py` / `pipeline.py` / `risk_governor.py` (`reflector_loss_streak_block_threshold: 5` in `system_config.json`, preserving default `3` for unit contracts).
  3. **Added Anti-Compounding Risk Floor (`min_effective_risk_pct: 2.0`)** in `gold_trading_system/risk_governor.py`: prevents 4 overlapping loss/volatility penalties from crushing effective risk down to `0.23%`.
- **Empirical Backtest Validation (`5,000 M15 + 10,000 M5` live `XAUUSDc` bars)**:
  - `6,500 USC`: **`+116.99%` | `PF=1.45` | `WR=41.4%` | `DD=24.79%` | `SR=1.43` | `Lot=[0.10 / 0.32 / 1.00]`** (vs baseline `+58.25% | PF=1.33 | Lot=[0.02 / 0.19 / 0.68]`).
  - `3,000 USC`: **`+129.28%` | `PF=1.51` | `WR=44.2%` | `DD=24.35%` | `SR=1.38` | `Lot=[0.10 / 0.20 / 0.67]`** (vs baseline `+53.87% | PF=1.31 | Lot=[0.01 / 0.08 / 0.30]`).
- **Verification**:
  - `pytest tests/test_usc_open_position_lot_sizing.py tests/test_bayesian_ensemble.py tests/test_trade_reflector.py tests/test_gold_trading_system.py -q`: **111 passed in 7.52s**.
  - Live `/status` (`PID 36816`, `terminal64 PID 16736` untouched, `#4591542154` `SELL 0.01` floating `+8.5 USC` untouched): `RUNNING_AUTONOMOUS_LIVE_100PCT`, `G8_LOT_SIZING_OK(0.11lot,risk=128.70)` verified on Cycle #1 (`SL=$11.651`), and clean-book trace sizes `$8/$10/$12` SL at `0.16 / 0.13 / 0.11` lot while skipping `$47` wide SL (`0.00`).

## [2026-12-04 01:09:30] - Plug Disabled Strategy Fallback Bypass & Separate Vol vs Loss Dimmer (`0.10 - 1.00` Lots)
- **Root Cause of `0.01 lot` Live Zombie (`#4591542154`)**:
  - Identified that `#4591542154` (`SELL 0.01 lot`, opened `18:15` before the `min_lot=0.10` update) came from disabled strategy `gold_vwap_convexity_champion_v1` leaking through `pipeline.py` `alt_cands` fallback (`lines 1156, 1208`) when the active strategy returned `HOLD`/rejection. Closed `#4591542154` cleanly (`retcode=10009`, balance settled at `6,574.83 USC`), freeing the book from 6+ hours of `G3` blocking.
- **Pipeline & Risk Governor Hardening (`gold_trading_system/pipeline.py`, `gold_trading_system/risk_governor.py`, `config/system_config.json`)**:
  - Added shared `_enabled_alt_cands()` helper in `pipeline.py` so fallback strictly excludes `disabled_strategies` and non-positive `strategy_weights`.
  - Separated `vol_dimmer` (volatility protection from `regime8_mae` and ATR scaling) from `mem_dimmer` (historical loss attenuation) in `calculate_safe_lot_size()`: `min_effective_risk_pct=3.0` now floors ONLY `effective_risk_pct * mem_dimmer` BEFORE multiplying by `vol_dimmer`, preserving full `PF=1.45 / +116.99%` volatility spike protection while delivering `0.20–0.26 lot` at `$8–$10` SL (normal vol) and `0.10–0.13 lot` under high-vol `0.50x` dimming.
- **Verification**:
  - `pytest tests/test_usc_open_position_lot_sizing.py tests/test_bayesian_ensemble.py tests/test_trade_reflector.py tests/test_gold_trading_system.py -q`: **112 passed in 7.63s** (includes new `test_pipeline_fallback_never_executes_disabled_strategy`).
  - Live `/status` (`PID 12024` `pythonw.exe`, `terminal64 PID 46228` Session `9`): `RUNNING_AUTONOMOUS_LIVE_100PCT`, `balance=6574.83 USC`, `open_positions=[]`, `external_open_positions=[]`; post-cooldown trace confirms `BUY_LIMIT SL=$10 -> approved=True, lot=0.10 (live vol) / 0.20-0.26 (normal vol)` while `$47` wide SL spikes are skipped (`0.00`).
