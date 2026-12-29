# SuperChart AGI v3 Profiles

Repo default `trading_web/config.json` keeps `safety.live_execution_enabled: false` and conservative defaults so all regression tests run safely.

## `xauusd_x10_live.json`

Overlay profile for aggressive gold-only (`XAUUSDc`, `magic 20261224`) dynamic compounding:

- Kilo-first model order + `fcc_max_tokens: 1600`, `fcc_request_timeout_sec: 20.0`, `model_cooldown_sec: 15.0`.
- `council.quant_fallback_enabled: true`, `council.min_hold_sec_before_flip: 180`.
- `min_target_lot: 0.15`, `max_volume: 3.0`, `max_risk_pct: 12.0`, `hard_max_risk_pct: 20.0`.
- `min_account_equity_usc: 100.0`, `target_equity_usc: 15250.0` (auto-disarms and sets `target_locked: true` when equity >= target with 0 open own-magic positions).
- Trailing stop: Breakeven + buffer at `+1.0R`, ATR trailing (`1.0 * ATR`) locking `>= +1.0R` at `+1.8R`, monotonic, 15s cooldown.
- Shared-account isolation: every position/order/deal query, modify, close, and daily loss stop calculation scopes strictly to `magic == 20261224`.

### Launch with profile

```powershell
python -m trading_web.server --profile xauusd_x10_live
# or via env:
$env:TRADING_WEB_PROFILE = "xauusd_x10_live"
python -m trading_web.server
```

### Loopback Control Plane (`/api/control/<action>`)

Browser routes stay strictly read-only (`403 viewer_read_only` on legacy POST routes). All mutations require:
- Loopback `Host` (`127.0.0.1`, `localhost`, or `::1`)
- Header `X-Control-Who: <operator>`
- Body `confirm` matching the action phrase below

| Purpose | Route | Body |
| --- | --- | --- |
| `PAPER -> LIVE` | `POST /api/control/mode` | `{"confirm":"SET_MODE","mode":"LIVE","confirm_live":true,"confirm_risk":true,"confirm_phrase":"LIVE READ-ONLY"}` |
| Arm `LIVE AUTO` | `POST /api/control/live/auto/arm` | `{"confirm":"ARM_LIVE_AUTO","confirm_auto_risk":true,"confirm_live":true,"confirm_phrase":"XAC NHAN LIVE"}` |
| Enable Auto-Cycle | `POST /api/control/auto` | `{"confirm":"SET_AUTO","enabled":true,"interval_sec":45,"symbols":["XAUUSDc"],"auto_execute":true}` |
| Disarm `LIVE AUTO` | `POST /api/control/live/auto/disarm` | `{"confirm":"DISARM_LIVE_AUTO","reason":"operator"}` |
| Emergency Stop | `POST /api/control/emergency_stop` | `{"confirm":"EMERGENCY_STOP","reason":"operator"}` |
