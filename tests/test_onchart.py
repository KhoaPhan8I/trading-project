"""Tests for the 100% on-chart AGI bridge (schema, risk, engine, actions, HTTP/IPC).

Run:  python -m pytest tests/test_onchart.py -q
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from gold_trading_system.config import FCCAgentConfig, SystemConfig
from gold_trading_system.onchart.bridge import (
    CMD_FILE_NAME,
    STATE_FILE_NAME,
    OnChartBridge,
    build_arg_parser,
)
from gold_trading_system.onchart.engine import LIVE_CONFIRM_TOKEN, OnChartEngine
from gold_trading_system.onchart.fcc import FCCClient
from gold_trading_system.onchart.market import (
    MockMarketSource,
    compute_indicators,
    timeframe_to_seconds,
)
from gold_trading_system.onchart.memory import OnChartMemory
from gold_trading_system.onchart.mock import MockFCCClient
from gold_trading_system.onchart.prompts import (
    COUNCIL_ROLES,
    CONTEXT_BEGIN,
    CONTEXT_END,
    build_council_prompt,
    extract_json_object,
    load_role_skills,
    load_skill_definitions,
    validate_council_json,
)
from gold_trading_system.onchart.risk import (
    RiskLimits,
    RiskManager,
    daily_loss_breached,
    effective_risk_pct,
    size_lot,
    spread_ok,
)
from gold_trading_system.onchart.schema import (
    MAX_EVENTS_IN_STATE,
    ONCHART_SCHEMA,
    ONCHART_SCHEMA_VERSION,
    validate_state,
)

T0 = 1_700_000_000.0


class Clock:
    def __init__(self, t: float = T0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t

    def advance(self, seconds: float) -> float:
        self.t += float(seconds)
        return self.t


def make_engine(tmp_path: Path, clock: Clock | None = None, **kwargs) -> OnChartEngine:
    clock = clock or Clock()
    params = dict(
        config=SystemConfig.from_env_or_file(),
        fcc_client=MockFCCClient(),
        market_source=MockMarketSource(),
        memory=OnChartMemory(None),
        state_path=tmp_path / "onchart_state.json",
        limits=RiskLimits(),
        now_fn=clock,
        persist=True,
    )
    params.update(kwargs)
    return OnChartEngine(**params)


def valid_buy(**overrides):
    data = {"action": "BUY", "entry": 2650.0, "sl": 2646.0, "tp": 2658.0}
    data.update(overrides)
    return data


def base_account(**overrides):
    data = {
        "equity": 10000.0,
        "balance": 10000.0,
        "daily_pnl": 0.0,
        "day_start_equity": 10000.0,
        "floating_pnl": 0.0,
    }
    data.update(overrides)
    return data


def base_quote(**overrides):
    data = {"bid": 2650.0, "ask": 2650.25, "spread": 0.25}
    data.update(overrides)
    return data


# --------------------------------------------------------------------- schema
def test_schema_valid_mock_state_and_roundtrip(tmp_path: Path):
    engine = make_engine(tmp_path)
    state = engine.run_cycle(trigger="test")
    assert validate_state(state) == []
    assert state["schema"] == ONCHART_SCHEMA
    assert state["schema_version"] == ONCHART_SCHEMA_VERSION
    # JSON roundtrip must remain valid (UTF-8, no NaN).
    blob = json.dumps(state, ensure_ascii=False, allow_nan=False)
    again = json.loads(blob)
    assert validate_state(again) == []
    saved = json.loads((tmp_path / "onchart_state.json").read_text(encoding="utf-8"))
    assert validate_state(saved) == []


def test_schema_rejects_bad_fields(tmp_path: Path):
    engine = make_engine(tmp_path)
    state = engine.run_cycle(trigger="test")
    bad = json.loads(json.dumps(state))

    bad["schema"] = "other"
    bad["schema_version"] = 99
    bad["mode"] = "YOLO"
    bad["agi_mode"] = "TURBO"
    bad["council"]["confidence"] = 1.5
    bad["council"]["action"] = "MOON"
    bad["council"]["regime"] = "SIDEWAYS"
    bad["proposal"]["action"] = "BUY_LIMIT"
    bad["positions"] = "nope"
    bad["fcc"]["status"] = "MAYBE"
    del bad["safety"]["max_positions"]
    errors = validate_state(bad)
    joined = " | ".join(errors)
    assert "schema must equal" in joined
    assert "schema_version" in joined
    assert "mode must be" in joined
    assert "agi_mode" in joined
    assert "confidence" in joined
    assert "council.action" in joined
    assert "council.regime" in joined
    assert "proposal.action" in joined
    assert "positions must be a list" in joined
    assert "fcc.status" in joined
    assert "safety.max_positions" in joined

    too_many = json.loads(json.dumps(state))
    too_many["events"] = [
        {"ts": "x", "ts_epoch": 1.0, "level": "INFO", "msg": "m"}
        for _ in range(MAX_EVENTS_IN_STATE + 1)
    ]
    assert any("events exceeds" in e for e in validate_state(too_many))
    assert any("JSON object" in e for e in validate_state([]))


# ----------------------------------------------------------------------- risk
def test_risk_sizing_and_hard_caps():
    limits = RiskLimits()
    assert limits.risk_per_trade_pct == 0.5
    assert limits.max_risk_per_trade_pct == 1.0
    assert effective_risk_pct(limits, 50.0) == 1.0
    assert effective_risk_pct(limits, -3.0) == 0.0
    sized = size_lot(limits, 10000.0, 0.5, 4.0)
    # budget = 50 USD; raw = 50 / (4 * 100) = 0.125 -> floored to 0.12
    assert sized["lot"] == pytest.approx(0.12)
    assert sized["risk_amount"] == pytest.approx(48.0)
    assert sized["risk_pct"] == pytest.approx(0.48)
    # Hard currency cap: 10% of a huge account is clamped to 50 USD.
    big = size_lot(limits, 1_000_000.0, 1.0, 4.0)
    assert big["lot"] == pytest.approx(0.12)  # 50 USD budget / 400 = 0.125 -> 0.12
    assert big["risk_amount"] <= limits.max_risk_amount_currency + 1e-9
    # Below broker minimum lot -> zero lot.
    tiny = size_lot(limits, 100.0, 0.5, 4.0)
    assert tiny["lot"] == 0.0

    assert daily_loss_breached(-300.0, 10000.0, 3.0) is True
    assert daily_loss_breached(-299.0, 10000.0, 3.0) is False
    assert daily_loss_breached(10.0, 10000.0, 3.0) is False
    assert spread_ok(0.25, 0.60) is True
    assert spread_ok(0.61, 0.60) is False


def test_risk_limits_from_system_config_are_tighten_only():
    cfg = SystemConfig.from_env_or_file()
    limits = RiskLimits.from_system_config(cfg)
    base = RiskLimits()
    assert limits.max_risk_per_trade_pct <= base.max_risk_per_trade_pct
    assert limits.risk_per_trade_pct <= limits.max_risk_per_trade_pct
    assert limits.max_daily_loss_pct <= base.max_daily_loss_pct
    assert limits.max_positions <= base.max_positions
    assert limits.max_daily_entries <= base.max_daily_entries
    assert limits.max_lot <= base.max_lot
    assert limits.min_lot >= base.min_lot
    assert limits.from_system_config.__self__ is RiskLimits  # classmethod sanity
    # Aggressive legacy values (5% risk, 18% daily loss, 3 positions) never leak.
    assert limits.max_risk_per_trade_pct <= 1.0
    assert limits.max_daily_loss_pct <= 3.0
    assert limits.max_positions == 1


def test_risk_manager_approves_valid_buy_and_sell():
    rm = RiskManager(RiskLimits())
    buy = rm.evaluate(
        decision=valid_buy(), account=base_account(), positions=[], quote=base_quote(),
        confidence=0.72, uncertainty=0.28, atr=2.0,
    )
    assert buy.approved and buy.action == "BUY"
    # Sized on executable fill (ask 2650.25 vs SL 2646 = 4.25): 50/(4.25*100)=0.1176 -> 0.11
    assert buy.lot == pytest.approx(0.11)
    assert buy.risk_amount == pytest.approx(46.75, abs=0.01)
    assert buy.risk_pct <= 0.5 + 1e-9
    assert buy.rr == pytest.approx(2.0)

    sell = rm.evaluate(
        decision={"action": "SELL", "entry": 2650.0, "sl": 2653.0, "tp": 2644.0},
        account=base_account(), positions=[], quote=base_quote(),
        confidence=0.70, uncertainty=0.25,
    )
    assert sell.approved and sell.action == "SELL"
    assert sell.lot == pytest.approx(0.16)  # 50 / (3 * 100) = 0.1666 -> 0.16
    assert sell.rr == pytest.approx(2.0)


@pytest.mark.parametrize(
    "kwargs, expected_code",
    [
        (dict(kill_switch=True), "KILL_SWITCH"),
        (dict(account=base_account(daily_pnl=-350.0)), "DAILY_LOSS_STOP"),
        (dict(quote=base_quote(spread=0.95, ask=2650.95)), "SPREAD_FILTER"),
        (dict(positions=[{"ticket": 1, "side": "BUY", "lot": 0.1}]), "MAX_POSITIONS"),
        (dict(daily_entries=3), "DAILY_ENTRY_CAP"),
        (dict(confidence=0.40, uncertainty=0.30), "LOW_CONFIDENCE"),
        (dict(confidence=0.80, uncertainty=0.80), "HIGH_UNCERTAINTY"),
        (dict(decision=valid_buy(sl=2660.0, tp=2665.0)), "INVALID_LEVELS"),
        (dict(decision=valid_buy(sl=2649.0, tp=2651.0)), "RR_TOO_LOW"),
        (dict(decision=valid_buy(sl=2580.0, tp=2800.0)), "SL_DISTANCE_OUT_OF_BOUNDS"),
        (dict(decision=valid_buy(entry=2700.0, sl=2695.0, tp=2710.0)), "ENTRY_TOO_FAR_FROM_MARKET"),
        (dict(account=base_account(equity=100.0, balance=100.0, day_start_equity=100.0)), "LOT_BELOW_MIN"),

    ],
)
def test_risk_manager_veto_codes(kwargs, expected_code):
    rm = RiskManager(RiskLimits())
    params = dict(
        decision=valid_buy(), account=base_account(), positions=[], quote=base_quote(),
        confidence=0.72, uncertainty=0.28,
    )
    params.update(kwargs)
    rd = rm.evaluate(**params)
    assert rd.approved is False
    assert expected_code in rd.veto_reasons, rd.veto_reasons
    assert rd.action == "WAIT"
    assert rd.lot == 0.0


def test_risk_manager_passthrough_actions():
    rm = RiskManager(RiskLimits())
    wait = rm.evaluate(decision={"action": "WAIT"}, account=base_account(), positions=[], quote=base_quote())
    assert wait.approved is False and wait.action == "WAIT" and wait.veto_reasons == []
    hold = rm.evaluate(decision={"action": "HOLD"}, account=base_account(), positions=[], quote=base_quote())
    assert hold.approved is False and hold.action == "HOLD"
    close_flat = rm.evaluate(decision={"action": "CLOSE"}, account=base_account(), positions=[], quote=base_quote())
    assert close_flat.approved is False and "NO_POSITION" in close_flat.veto_reasons
    close_open = rm.evaluate(decision={"action": "CLOSE"}, account=base_account(),
                             positions=[{"ticket": 1}], quote=base_quote())
    assert close_open.approved is True and close_open.action == "CLOSE"


# ---------------------------------------------------------------- skills/prompt
def test_skills_load_and_prompt_contains_contract():
    defs = load_skill_definitions()
    assert set(defs.keys()) == set(COUNCIL_ROLES)
    for role, d in defs.items():
        assert d["name"] == role
        assert d["description"]
        assert len(d["body"]) > 100
    skills = load_role_skills()
    assert all(role in skills and skills[role].strip() for role in COUNCIL_ROLES)
    context = {"symbol": "XAUUSDc", "price": {"bid": 2650.0}, "marker": "QA"}
    prompt = build_council_prompt(context, skills, lessons=["bài học 1"])
    assert CONTEXT_BEGIN in prompt and CONTEXT_END in prompt
    for role in COUNCIL_ROLES:
        assert f"VAI TRÒ: {role}" in prompt
    assert "bài học 1" in prompt
    assert '"action": "BUY|SELL|WAIT|HOLD|CLOSE"' in prompt
    between = prompt.split(CONTEXT_BEGIN, 1)[1].split(CONTEXT_END, 1)[0].strip()
    assert json.loads(between)["marker"] == "QA"


def test_missing_skills_raise(tmp_path: Path):
    with pytest.raises(FileNotFoundError):
        load_role_skills(tmp_path)


def test_extract_json_object_variants():
    payload = {"action": "WAIT", "note": "co { ngoac } trong chuoi"}
    raw = json.dumps(payload)
    assert extract_json_object(raw) == payload
    assert extract_json_object("```json\n" + raw + "\n```") == payload
    assert extract_json_object("Mở đầu\n" + raw + "\nKết thúc") == payload
    assert extract_json_object("[1, 2, 3]") is None
    assert extract_json_object("không có json") is None
    assert extract_json_object("") is None
    assert extract_json_object(None) is None  # type: ignore[arg-type]


def test_validate_council_json_normalizes_and_rejects():
    good = {
        "regime": "trend_up",
        "roles": [
            {"role": "structure-analyst", "stance": "bull", "confidence": 1.7, "summary": "ema up"},
            {"role": "risk-manager", "stance": "neutral", "confidence": 0.6, "summary": "ok"},
            {"role": "execution-trader", "stance": "BULL", "confidence": 0.7, "summary": "plan"},
        ],
        "confidence": 0.75,
        "uncertainty": 0.25,
        "action": "buy",
        "entry": 2650.0,
        "sl": 2646.0,
        "tp": 2658.0,
        "rationale": "r" * 500,
        "lessons_used": ["a", "b"],
        "memory_note": "note",
    }
    ok, errors, norm = validate_council_json(good)
    assert ok and errors == []
    assert norm["regime"] == "TREND_UP"
    assert norm["action"] == "BUY"
    assert norm["votes"] == {"bull": 2, "bear": 0, "neutral": 1}
    assert norm["confidence"] == pytest.approx(0.75)
    assert norm["roles"][0]["confidence"] == 1.0  # clamped role confidence
    assert validate_council_json(dict(good, confidence=9, uncertainty=-2))[2]["confidence"] == 1.0
    assert validate_council_json(dict(good, confidence=9, uncertainty=-2))[2]["uncertainty"] == 0.0
    assert len(norm["rationale"]) <= 280
    assert len(norm["roles"]) == 3

    # votes always recomputed from stances; missing role filled neutral.
    partial = {"action": "WAIT", "confidence": 0.5, "roles": [{"role": "structure-analyst", "stance": "BEAR", "confidence": 0.5}], "votes": {"bull": 5}}
    ok2, _, norm2 = validate_council_json(partial)
    assert ok2 is True
    assert norm2["votes"] == {"bull": 0, "bear": 1, "neutral": 2}
    assert [r["role"] for r in norm2["roles"]] == list(COUNCIL_ROLES)

    bad_levels = dict(good, action="BUY", sl=2660.0, tp=2665.0)
    ok3, errs3, _ = validate_council_json(bad_levels)
    assert ok3 is False and any("sl < entry < tp" in e for e in errs3)

    bad_action = dict(good, action="MOON")
    ok4, errs4, norm4 = validate_council_json(bad_action)
    assert ok4 is False and norm4["action"] == "WAIT"
    assert not validate_council_json(["not", "object"])[0]


# ---------------------------------------------------------------------- memory
def test_memory_bounded_feedback_and_no_lookahead(tmp_path: Path):
    mpath = tmp_path / "mem.json"
    mem = OnChartMemory(mpath, max_journal=6, max_lessons=4)
    mem.record_decision(ts=100.0, symbol="XAUUSDc", regime="TREND_UP", action="BUY", confidence=0.7,
                        entry=2650.0, sl=2646.0, tp=2658.0, lot=0.12, ticket=1, note="first")
    mem.record_outcome(ts=200.0, ticket=1, symbol="XAUUSDc", regime="TREND_UP", action="BUY",
                       entry=2650.0, exit_price=2658.0, pnl=96.0, reason="TP",
                       lesson="TREND_UP BUY TP worked")
    mem.record_outcome(ts=300.0, ticket=2, symbol="XAUUSDc", regime="RANGE", action="SELL",
                       entry=2650.0, exit_price=2653.0, pnl=-36.0, reason="SL", lesson="RANGE SELL failed")
    mem.record_outcome(ts=400.0, ticket=3, symbol="XAUUSDc", regime="TREND_DOWN", action="SELL",
                       entry=2650.0, exit_price=2644.0, pnl=72.0, reason="TP", lesson="TREND_DOWN SELL TP")
    mem.record_outcome(ts=500.0, ticket=4, symbol="XAUUSDc", regime="TREND_UP", action="BUY",
                       entry=2650.0, exit_price=2646.0, pnl=-48.0, reason="SL", lesson="TREND_UP BUY SL")
    # Outcome records are present in the journal right after closing trades.
    assert sum(1 for e in mem.journal if e.get("kind") == "outcome" and e.get("outcome") == "LOSS") == 2
    for i in range(20):
        mem.record_decision(ts=600.0 + i, symbol="XAUUSDc", regime="RANGE", action="WAIT",
                            confidence=0.5, entry=0, sl=0, tp=0, lot=0, ticket=100 + i)
    assert len(mem.journal) <= 6
    assert len(mem.lessons) <= 4

    # No lookahead: as_of before the lesson timestamp hides it.
    early = mem.recent_lessons(as_of_ts=250.0, limit=10)
    assert "TREND_UP BUY TP worked" in early
    assert "RANGE SELL failed" not in early
    assert "TREND_UP BUY SL" not in early
    # Regime preference + bounded limit.
    up = mem.recent_lessons("TREND_UP", limit=2, as_of_ts=1000.0)
    assert len(up) == 2
    assert up[0] == "TREND_UP BUY SL"
    # Lessons survive reload; journal is bounded to the most recent cap.
    mem2 = OnChartMemory(mpath, max_journal=6, max_lessons=4)
    assert mem2.stats() == mem.stats()
    assert mem2.recent_lessons(as_of_ts=1000.0, limit=5)


# ---------------------------------------------------------------------- engine
def test_engine_mock_cycle_paper_trade_and_no_live_executor(tmp_path: Path):
    calls = []

    def live_executor(**kwargs):
        calls.append(kwargs)
        return {"ticket": 1}

    clock = Clock()
    engine = make_engine(tmp_path, clock, live_executor=None)
    state = engine.run_cycle(trigger="test")
    assert validate_state(state) == []
    assert state["fcc"]["status"] == "LIVE"
    assert state["fcc"]["latency_ms"] == pytest.approx(9.5)
    assert state["fcc"]["model"] == "mock/demo-council-v1"
    assert state["council"]["action"] == "BUY"
    assert sum(state["council"]["votes"].values()) == 3
    assert len(state["council"]["roles"]) == 3
    assert state["council"]["confidence"] == pytest.approx(0.74)
    assert state["council"]["uncertainty"] == pytest.approx(0.26)
    assert state["proposal"]["action"] == "BUY"
    assert state["proposal"]["executed"] is True
    assert state["proposal"]["veto"] is False
    assert state["proposal"]["lot"] > 0
    assert state["proposal"]["risk_pct"] <= 0.5 + 1e-6
    assert 1 <= len(state["positions"]) <= state["safety"]["max_positions"]
    pos = state["positions"][0]
    assert pos["side"] == "BUY"
    assert pos["ticket"] == state["proposal"]["ticket"]
    assert len(state["equity_curve"]) >= 2
    assert any(e["level"] == "TRADE" and "PAPER BUY" in e["msg"] for e in state["events"])
    assert engine.memory.stats()["journal"] >= 1
    # Paper-only defaults; no live executor injected -> nothing live happens.
    assert state["mode"] == "PAPER"
    assert state["safety"]["paper_only"] is True
    assert state["safety"]["live_execution_enabled"] is False
    assert calls == []
    # Risk hard caps respected on the actual position.
    entry, sl, lot = pos["entry"], pos["sl"], pos["lot"]
    risk_amount = abs(entry - sl) * lot * engine.limits.contract_size
    assert risk_amount <= engine.limits.max_risk_amount_currency + 1e-6
    assert risk_amount / 10000.0 * 100.0 <= engine.limits.max_risk_per_trade_pct + 1e-6

    # A second cycle is blocked by MAX_POSITIONS (already 1 open).
    state2 = engine.run_cycle(trigger="test2")
    assert len(state2["positions"]) == 1
    assert "MAX_POSITIONS" in state2["proposal"]["veto_reasons"]
    assert state2["proposal"]["action"] == "WAIT"


def test_engine_bear_bias_opens_sell(tmp_path: Path):
    clock = Clock()
    engine = make_engine(tmp_path, clock, fcc_client=MockFCCClient(bias="BEAR"))
    state = engine.run_cycle(trigger="test")
    assert state["council"]["action"] == "SELL"
    assert state["proposal"]["executed"] is True
    assert state["positions"][0]["side"] == "SELL"
    assert state["positions"][0]["sl"] > state["positions"][0]["entry"] > state["positions"][0]["tp"]


def test_engine_fcc_offline_waits(tmp_path: Path):
    engine = make_engine(tmp_path, fcc_client=MockFCCClient(fail_health=True))
    state = engine.run_cycle(trigger="test")
    assert validate_state(state) == []
    assert state["fcc"]["status"] == "OFFLINE"
    assert state["council"]["action"] == "WAIT"
    assert state["proposal"]["action"] == "WAIT"
    assert state["positions"] == []
    assert any(e["level"] == "ERROR" and "FCC OFFLINE" in e["msg"] for e in state["events"])


def test_engine_invalid_json_and_completion_failures_wait(tmp_path: Path):
    engine = make_engine(tmp_path, fcc_client=MockFCCClient(bad_json=True))
    state = engine.run_cycle(trigger="test")
    assert state["proposal"]["action"] == "WAIT"
    assert state["positions"] == []
    assert any("FCC JSON INVALID" in e["msg"] for e in state["events"])

    engine2 = make_engine(tmp_path / "b", fcc_client=MockFCCClient(fail_complete=True))
    state2 = engine2.run_cycle(trigger="test")
    assert state2["fcc"]["status"] == "OFFLINE"
    assert state2["proposal"]["action"] == "WAIT"
    assert state2["positions"] == []
    assert any("FCC CALL FAILED" in e["msg"] for e in state2["events"])


def test_engine_timer_and_bar_close_triggers(tmp_path: Path):
    clock = Clock()
    engine = make_engine(tmp_path, clock, cycle_interval_sec=60.0)
    engine.run_cycle(trigger="init")
    n = engine.cycle_count
    engine.tick(clock.advance(10.0))
    assert engine.cycle_count == n  # not due yet
    engine.tick(clock.advance(55.0))
    assert engine.cycle_count == n + 1  # timer due at +60

    # Bar-close trigger with a long timer interval.
    clock2 = Clock(T0)
    engine2 = make_engine(tmp_path / "bar", clock2, cycle_interval_sec=3600.0)
    engine2.run_cycle(trigger="init")
    n2 = engine2.cycle_count
    engine2.tick(clock2.advance(30.0))
    assert engine2.cycle_count == n2
    engine2.tick(clock2.advance(timeframe_to_seconds("M15")))
    assert engine2.cycle_count == n2 + 1
    assert engine2.last_trigger == "bar_close"


def test_engine_actions_safety_locks_and_confirmations(tmp_path: Path):
    clock = Clock()
    engine = make_engine(tmp_path, clock)
    st = engine.get_state()
    assert st["mode"] == "PAPER" and st["auto"] is True and st["agi_mode"] == "AUTO"

    # LIVE requires token + double_confirm.
    r = engine.handle_action({"action": "set_mode", "mode": "LIVE"})
    assert r["ok"] is False and r["error"] == "LIVE_CONFIRM_REQUIRED"
    assert engine.get_state()["mode"] == "PAPER"
    r = engine.handle_action({"action": "set_mode", "mode": "LIVE", "confirm_token": "NOPE", "double_confirm": True})
    assert r["ok"] is False and r["error"] == "LIVE_CONFIRM_REQUIRED"
    r = engine.handle_action({"action": "set_mode", "mode": "LIVE", "confirm_token": LIVE_CONFIRM_TOKEN})
    assert r["ok"] is False and r["error"] == "LIVE_CONFIRM_REQUIRED"
    r = engine.handle_action({"action": "set_mode", "mode": "LIVE", "confirm_token": LIVE_CONFIRM_TOKEN, "double_confirm": True})
    assert r["ok"] is True
    assert r["state"]["mode"] == "LIVE" and r["state"]["safety"]["live_armed"] is True
    assert r["state"]["safety"]["paper_only"] is False
    # No live executor wired -> execution stays locked; a cycle only advises.
    assert r["state"]["safety"]["live_execution_enabled"] is False
    state = engine.run_cycle(trigger="test")
    assert state["positions"] == []
    assert state["proposal"]["action"] == "BUY"
    assert state["proposal"]["advisory_only"] is True
    assert any("LIVE_LOCKED" in e["msg"] for e in state["events"])
    # Back to PAPER is direct (no token).
    r = engine.handle_action({"action": "set_mode", "mode": "PAPER"})
    assert r["ok"] is True and r["state"]["mode"] == "PAPER"

    # Toggle auto off -> manual council becomes advisory only, no position.
    r = engine.handle_action({"action": "toggle_auto"})
    assert r["ok"] is True and r["state"]["auto"] is False
    assert r["state"]["agi_mode"] == "PAPER"
    state = engine.run_cycle(trigger="manual")
    assert state["proposal"]["advisory_only"] is True
    assert state["positions"] == []
    # Tick while auto off never auto-cycles.
    n = engine.cycle_count
    clock.advance(120.0)
    engine.tick()
    assert engine.cycle_count == n
    engine.handle_action({"action": "toggle_auto"})  # back on

    # Pause blocks timer cycles.
    r = engine.handle_action({"action": "set_paused", "value": True})
    assert r["ok"] is True and r["state"]["agi_mode"] == "PAUSED"
    clock.advance(120.0)
    engine.tick()
    assert engine.cycle_count == n
    engine.handle_action({"action": "set_paused", "value": False})

    # Now let AUTO open one paper position.
    state = engine.run_cycle(trigger="test")
    assert state["positions"] and state["proposal"]["executed"] is True
    ticket = state["positions"][0]["ticket"]

    # close_all requires explicit confirm.
    r = engine.handle_action({"action": "close_all"})
    assert r["ok"] is False and r["error"] == "CONFIRM_REQUIRED"
    assert len(engine.get_state()["positions"]) == 1
    r = engine.handle_action({"action": "close_all", "confirm": True})
    assert r["ok"] is True
    assert r["state"]["positions"] == []
    assert any(e["level"] == "TRADE" and f"#{ticket}" in e["msg"] for e in r["state"]["events"])
    # Closed trade produced a lesson in memory (outcome feedback).
    assert engine.memory.stats()["lessons"] >= 1
    assert any(e.get("kind") == "outcome" for e in engine.memory.journal)

    # Kill switch blocks new entries; switching it off resumes.
    r = engine.handle_action({"action": "kill_switch", "value": True})
    assert r["ok"] is True and r["state"]["safety"]["kill_switch"] is True
    assert r["state"]["agi_mode"] == "PAUSED"
    state = engine.run_cycle(trigger="test")
    assert state["positions"] == []
    assert state["proposal"]["action"] == "WAIT"
    # Kill switch veto happened on the entry intent.
    assert "KILL_SWITCH" in state["proposal"]["veto_reasons"]
    r = engine.handle_action({"action": "kill_switch", "value": False})
    assert r["ok"] is True and r["state"]["safety"]["kill_switch"] is False

    # Input validation.
    assert engine.handle_action("nope")["error"] == "BAD_REQUEST"
    assert engine.handle_action({})["error"] == "MISSING_ACTION"
    assert engine.handle_action({"action": "nope"})["error"] == "UNKNOWN_ACTION"
    assert engine.handle_action({"action": "set_auto", "value": "yes"})["error"] == "INVALID_VALUE"
    assert engine.handle_action({"action": "set_mode", "mode": "TURBO"})["error"] == "INVALID_MODE"


def test_engine_sl_tp_outcome_updates_memory(tmp_path: Path):
    clock = Clock()
    engine = make_engine(tmp_path, clock)
    state = engine.run_cycle(trigger="test")
    pos = state["positions"][0]
    assert pos["side"] == "BUY"
    sl = pos["sl"]
    # Force a quote below SL and tick (not due for a new cycle).
    clock.advance(1.0)
    engine._last_quote = {"bid": sl - 1.0, "ask": sl - 0.75, "spread": 0.25}
    state2 = engine.tick()
    assert state2["positions"] == []
    assert engine.memory.stats()["lessons"] >= 1
    lesson_texts = engine.memory.recent_lessons(as_of_ts=clock.t + 10.0, limit=5)
    assert any("SL" in t for t in lesson_texts)
    assert any(e["level"] == "TRADE" and "LOSS" in e["msg"] for e in state2["events"])


def test_engine_market_source_error_waits(tmp_path: Path):
    class BrokenMarket:
        def get_context(self):
            raise RuntimeError("no ticks")

    engine = make_engine(tmp_path, market_source=BrokenMarket())
    state = engine.run_cycle(trigger="test")
    assert state["proposal"]["action"] == "WAIT"
    assert state["positions"] == []
    assert any("MARKET OFFLINE" in e["msg"] for e in state["events"])


def test_indicators_are_deterministic():
    src = MockMarketSource()
    ctx = src.get_context()
    ind = ctx["indicators"]
    for key in ("close", "ema20", "ema50", "rsi14", "atr14", "high20", "low20", "momentum_pct", "trend"):
        assert key in ind
    bars = [{"open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"]} for b in ctx["bars"][-40:]]
    ind2 = compute_indicators(bars)
    assert ind2["close"] == pytest.approx(bars[-1]["close"])
    assert 0.0 <= ind2["rsi14"] <= 100.0
    assert ind2["atr14"] > 0
    src1, src2 = MockMarketSource(), MockMarketSource()
    assert src1.get_context()["indicators"] == src2.get_context()["indicators"]


# ----------------------------------------------------------------------- bridge
def _http(method: str, url: str, body: dict | None = None, timeout: float = 5.0):
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        return exc.code, json.loads(raw)


def test_bridge_http_and_file_ipc(tmp_path: Path):
    clock = Clock()
    engine = make_engine(tmp_path, clock)
    ipc_dir = tmp_path / "MQL5Files"
    bridge = OnChartBridge(engine, host="127.0.0.1", port=0, ipc_dir=ipc_dir, tick_sec=0.2)
    bridge.create_server()
    bridge.start()
    try:
        base = bridge.url("")
        assert bridge.port > 0
        code, health = _http("GET", base + "/health")
        assert code == 200 and health["status"] == "ok"
        assert health["service"] == "agi-onchart-bridge"
        assert health["schema_version"] == ONCHART_SCHEMA_VERSION
        assert health["mock"] is True

        code, state = _http("GET", base + "/state")
        assert code == 200 and validate_state(state) == []
        assert state["mode"] == "PAPER"

        code, skills = _http("GET", base + "/skills")
        assert code == 200 and skills["loaded"] == sorted(COUNCIL_ROLES)

        # Run one council cycle through POST /cycle (paper trade opens).
        code, res = _http("POST", base + "/cycle", {"x": 1})
        assert code == 200 and res["ok"] is True
        assert validate_state(res["state"]) == []
        assert len(res["state"]["positions"]) == 1

        # Toggle auto via /action.
        code, res = _http("POST", base + "/action", {"action": "toggle_auto"})
        assert code == 200 and res["state"]["auto"] is False
        code, res2 = _http("POST", base + "/action", {"action": "toggle_auto"})
        assert code == 200 and res2["state"]["auto"] is True

        # LIVE without double confirm rejected over HTTP.
        code, res = _http("POST", base + "/action", {"action": "set_mode", "mode": "LIVE"})
        assert code == 400 and res["ok"] is False and res["error"] == "LIVE_CONFIRM_REQUIRED"

        # close_all without confirm rejected, with confirm succeeds.
        code, res = _http("POST", base + "/action", {"action": "close_all"})
        assert code == 400 and res["error"] == "CONFIRM_REQUIRED"
        code, res = _http("POST", base + "/action", {"action": "close_all", "confirm": True})
        assert code == 200 and res["ok"] is True and res["state"]["positions"] == []

        # Error paths.
        code, res = _http("POST", base + "/action", {"action": "nope"})
        assert code == 400 and res["error"] == "UNKNOWN_ACTION"
        code, res = _http("GET", base + "/missing")
        assert code == 404 and res["error"] == "NOT_FOUND"
        req = urllib.request.Request(base + "/action", data=b"{not json", headers={"Content-Type": "application/json"}, method="POST")
        try:
            urllib.request.urlopen(req, timeout=5)
            pytest.fail("expected 400")
        except urllib.error.HTTPError as exc:
            assert exc.code == 400
            assert json.loads(exc.read().decode())["error"] == "BAD_REQUEST"

        # File IPC fallback: EA writes command file -> bridge processes & writes state file.
        cmd_file = ipc_dir / CMD_FILE_NAME
        state_file = ipc_dir / STATE_FILE_NAME
        cmd_file.write_text(json.dumps({"action": "set_mode", "mode": "PAPER"}), encoding="utf-8")
        result = bridge.poll_ipc_once()
        assert result is not None and result["ok"] is True
        assert not cmd_file.exists()
        assert state_file.exists()
        saved = json.loads(state_file.read_text(encoding="utf-8"))
        assert validate_state(saved) == []
        assert saved["mode"] == "PAPER"

        # Invalid command file -> error result, file removed, bridge alive.
        cmd_file.write_text("{broken", encoding="utf-8")
        result = bridge.poll_ipc_once()
        assert result is not None and result["ok"] is False and result["error"] == "INVALID_JSON"
        assert not cmd_file.exists()
        assert bridge.poll_ipc_once() is None
        # State written by tick loop / dispatch stays valid.
        bridge.write_state_file()
        assert validate_state(json.loads(state_file.read_text(encoding="utf-8"))) == []
    finally:
        bridge.stop()


def test_bridge_cli_arg_parser_and_cli_once(tmp_path: Path, capsys):
    args = build_arg_parser().parse_args(["--mock", "--port", "8799", "--cycle-sec", "30", "--ipc-dir", str(tmp_path)])
    assert args.mock is True and args.port == 8799 and args.cycle_sec == 30.0
    assert str(tmp_path) == args.ipc_dir

    from gold_trading_system.onchart.bridge import main

    rc = main([
        "--mock", "--once",
        "--cycle-sec", "30",
        "--state-file", str(tmp_path / "cli_state.json"),
        "--memory-file", str(tmp_path / "cli_memory.json"),
    ])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert validate_state(payload) == []
    assert payload["positions"], "mock demo must open a paper position for on-chart overlays"
    assert payload["fcc"]["status"] == "LIVE"
    assert (tmp_path / "cli_state.json").exists()


# ------------------------------------------------------------------- FCC live
def test_live_fcc_health_probe_or_skip():
    client = FCCClient(FCCAgentConfig(request_timeout_sec=1.5))
    health = client.health()
    if health.error and ("URLError" in health.error or "Connection" in health.error or "refused" in health.error.lower()):
        pytest.skip(f"FCC gateway not running on this host: {health.error}")
    assert health.ok is True, health.error
    assert health.latency_ms >= 0.0
