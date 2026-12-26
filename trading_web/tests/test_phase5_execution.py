"""Phase 5 automated test suite: TradeLedger, IndependentRiskPolicy & ExecutionEngine.

Covers Master Prompt Acceptance Criteria & Audit Leads #1-#3:
- State machine strict transitions & mandatory Section 7 fields.
- Test 4 (Trade Execution): broker-confirmation-only progression, rejection handling,
  ``chart_visible_status`` Source-of-Truth invariant, ``SIMULATED``/``PAPER`` tagging.
- Test 5 (Position Management): ``modify_sl_tp``, ``partial_close_position``, live PnL sync.
- Test 6 (Closing): full close & broker-side SL/TP close reconciliation.
- Test 8 (Failure Recovery): broker disconnect safe state, timeout after broker accept +
  ``reconcile_with_broker()`` duplicate-order prevention, per-symbol frozen ``XAUUSDc``
  blocked with ``stale_data`` even when ``BTCUSDc`` is fresh (Audit Lead #1).
- All 11 deterministic independent risk gates & machine-readable ``block_reasons``.
- SHA-256 hash-chain tamper detection (edited, deleted, tail-truncated, reordered lines).
- Restart-persistent realized equity curve & max peak-to-trough drawdown (Audit Lead #3).
- Dynamic ``SymbolSpec`` sizing across 2-digit, 3-digit, and 5-digit symbols.
- ``MT5ReadAndScopedAdapter`` ``magic == 20261224`` isolation + strictly READ-ONLY MT5
  probe smoke test (never arms live execution, never places/modifies/closes real orders).
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from typing import Any, Dict, List

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web.app import load_config  # noqa: E402
from trading_web.execution_engine import (  # noqa: E402
    BROKER_STATE_CONNECTED,
    BROKER_STATE_DISCONNECTED,
    ExecutionEngine,
    LiveTradingNotArmedError,
    MT5ReadAndScopedAdapter,
    MagicScopeViolationError,
    PaperSimulatedBrokerAdapter,
    ProtectedOperationsLiveGate,
    make_agi_comment,
    parse_agi_comment,
)
from trading_web.risk_policy import (  # noqa: E402
    SPEC_SOURCE_BROKER_LIVE,
    SPEC_SOURCE_SIMULATED_CONFIG,
    IndependentRiskPolicy,
    RiskPolicyConfig,
    RiskOrderRequest,
    SymbolSpec,
    SymbolSpecResolver,
)
from trading_web.trade_ledger import (  # noqa: E402
    DEFAULT_MAGIC,
    BrokerConfirmationRequiredError,
    InvalidTradeTransitionError,
    LedgerIntegrityError,
    TradeLedger,
    TradeStateMachine,
    TradeStatus,
)


class Phase5BaseTestCase(unittest.TestCase):
    """Shared temporary workspace, deterministic clock, ledger, policy, and simulated broker."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="tw_phase5_")
        self.now = [1735225800.0]  # 2024-12-26T15:10:00Z baseline deterministic clock
        self.cfg = load_config()
        self.ledger_path = os.path.join(self.tmp, "trade_ledger.jsonl")
        self.ledger = TradeLedger(
            self.ledger_path,
            initial_balance=10000.0,
            clock=lambda: self.now[0],
        )
        self.spec_resolver = SymbolSpecResolver(self.cfg)
        self.policy_cfg = RiskPolicyConfig(
            max_risk_per_trade_pct=0.5,
            hard_max_risk_pct=1.0,
            min_rr=1.5,
            max_lot=2.0,
            max_daily_loss_pct=3.0,
            max_drawdown_pct=8.0,
            max_open_positions=3,
            max_positions_per_symbol=2,
            max_total_volume=3.0,
            max_total_exposure_risk_pct=2.0,
            max_spread_points=350.0,
            max_spread_points_by_symbol={"XAUUSDc": 350.0, "BTCUSDc": 1500.0},
            max_slippage_points=25.0,
            min_margin_level_pct=150.0,
            max_free_margin_utilization_pct=80.0,
            default_leverage=100.0,
            max_consecutive_losses=3,
            max_stale_bars=10.0,
            default_timeframe="M5",
        )
        self.policy = IndependentRiskPolicy(
            self.policy_cfg,
            spec_resolver=self.spec_resolver,
            clock=lambda: self.now[0],
        )
        self.adapter = PaperSimulatedBrokerAdapter(
            self.cfg,
            source_mode="SIMULATED",
            initial_balance=10000.0,
            currency="USD",
            leverage=100.0,
            magic=DEFAULT_MAGIC,
            clock=lambda: self.now[0],
        )
        # Set clean, low-spread quote on XAUUSDc (digits=3, point=0.001, vpu=100.0)
        self.adapter.update_quote(
            "XAUUSDc",
            bid=3600.000,
            ask=3600.100,
            ts=self.now[0],
            bars=[
                {"t": int(self.now[0] - 300), "o": 3598.0, "h": 3601.0, "l": 3597.0, "c": 3599.5, "v": 100.0},
                {"t": int(self.now[0]), "o": 3599.5, "h": 3600.5, "l": 3599.0, "c": 3600.0, "v": 120.0},
            ],
        )
        self.engine = ExecutionEngine(
            ledger=self.ledger,
            risk_policy=self.policy,
            adapter=self.adapter,
            magic=DEFAULT_MAGIC,
            clock=lambda: self.now[0],
        )

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def advance_bar(self, sec: float = 300.0, bid: float = 3600.000, ask: float = 3600.100, symbol: str = "XAUUSDc") -> None:
        self.now[0] += sec
        prev_md = self.adapter.get_market_snapshots().get(symbol) or {}
        bars = list(prev_md.get("bars") or [])
        bars.append({"t": int(self.now[0]), "o": bid, "h": ask, "l": bid, "c": bid, "v": 100.0})
        self.adapter.update_quote(symbol, bid=bid, ask=ask, ts=self.now[0], bars=bars[-20:])


class TradeStateMachineAndLedgerFieldTests(Phase5BaseTestCase):
    """Section 7 State Machine transitions, mandatory fields & source_mode honesty."""

    def test_mandatory_section7_fields_and_strict_transitions(self) -> None:
        tr = self.ledger.create_trade(
            symbol="XAUUSDc",
            order_type="MARKET_BUY",
            entry=3600.100,
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            strategy_id="smc_fvg_v1",
            agent_id="superchart_agi_01",
            decision_id="dec_001",
            idempotency_key="idem_s7_001",
            source_mode="SIMULATED",
        )
        d = tr.to_dict()
        mandatory_fields = (
            "order_id",
            "idempotency_key",
            "broker_ticket",
            "strategy_id",
            "agent_id",
            "decision_id",
            "symbol",
            "timestamps",
            "execution_status",
            "order_type",
            "entry",
            "sl",
            "tp",
            "volume",
            "filled_volume",
            "actual_fill_price",
            "exit_price",
            "realized_pnl",
            "magic",
            "source_mode",
        )
        for key in mandatory_fields:
            self.assertIn(key, d, f"Missing mandatory Section 7 field: {key}")

        self.assertEqual(tr.magic, DEFAULT_MAGIC)
        self.assertEqual(tr.source_mode, "SIMULATED")
        self.assertEqual(tr.execution_status, TradeStatus.SIGNAL_DETECTED)
        self.assertEqual(tr.chart_visible_status, TradeStatus.SIGNAL_DETECTED)

        # Illegal shortcuts MUST raise InvalidTradeTransitionError
        with self.assertRaises(InvalidTradeTransitionError):
            self.ledger.transition(tr.order_id, TradeStatus.POSITION_OPEN, broker_confirmed=True)
        with self.assertRaises(InvalidTradeTransitionError):
            self.ledger.transition(tr.order_id, TradeStatus.ORDER_SUBMITTED)

        # Walk valid pre-broker path
        tr = self.ledger.transition(tr.order_id, TradeStatus.SIGNAL_VALIDATED)
        tr = self.ledger.transition(tr.order_id, TradeStatus.RISK_APPROVED)
        tr = self.ledger.transition(tr.order_id, TradeStatus.ORDER_SUBMITTED)
        self.assertEqual(tr.chart_visible_status, "PENDING_BROKER_CONFIRMATION")

        # Transitioning to ORDER_ACCEPTED without broker_confirmed=True is forbidden!
        with self.assertRaises(BrokerConfirmationRequiredError):
            self.ledger.transition(tr.order_id, TradeStatus.ORDER_ACCEPTED, broker_confirmed=False)

        # Confirmed broker transitions
        tr = self.ledger.transition(
            tr.order_id,
            TradeStatus.ORDER_ACCEPTED,
            broker_confirmed=True,
            broker_ticket=70001,
        )
        self.assertEqual(tr.chart_visible_status, TradeStatus.ORDER_ACCEPTED)
        tr = self.ledger.transition(
            tr.order_id,
            TradeStatus.FILLED,
            broker_confirmed=True,
            filled_volume=0.10,
            actual_fill_price=3600.100,
        )
        tr = self.ledger.transition(tr.order_id, TradeStatus.POSITION_OPEN, broker_confirmed=True)
        self.assertEqual(tr.chart_visible_status, TradeStatus.POSITION_OPEN)

        tr = self.ledger.transition(
            tr.order_id,
            TradeStatus.POSITION_MODIFIED,
            broker_confirmed=True,
            sl=3598.000,
            tp=3612.000,
        )
        self.assertEqual(tr.chart_visible_status, TradeStatus.POSITION_MODIFIED)

        tr = self.ledger.transition(
            tr.order_id,
            TradeStatus.POSITION_CLOSED,
            broker_confirmed=True,
            exit_price=3612.000,
            realized_pnl_delta=119.0,
        )
        self.assertEqual(tr.chart_visible_status, TradeStatus.POSITION_CLOSED)
        self.assertAlmostEqual(tr.realized_pnl, 119.0, places=4)

        # Terminal state cannot transition further
        with self.assertRaises(InvalidTradeTransitionError):
            self.ledger.transition(tr.order_id, TradeStatus.POSITION_MODIFIED, broker_confirmed=True)

        # Verify every visited state timestamp was recorded
        for st in (
            TradeStatus.SIGNAL_DETECTED,
            TradeStatus.SIGNAL_VALIDATED,
            TradeStatus.RISK_APPROVED,
            TradeStatus.ORDER_SUBMITTED,
            TradeStatus.ORDER_ACCEPTED,
            TradeStatus.FILLED,
            TradeStatus.POSITION_OPEN,
            TradeStatus.POSITION_MODIFIED,
            TradeStatus.POSITION_CLOSED,
        ):
            self.assertIn(st, tr.timestamps)

    def test_simulated_venue_never_disguised_as_live(self) -> None:
        with self.assertRaises(ValueError):
            PaperSimulatedBrokerAdapter(self.cfg, source_mode="LIVE")
        with self.assertRaises(ValueError):
            self.ledger.create_trade(
                symbol="XAUUSDc",
                order_type="MARKET_BUY",
                entry=3600.0,
                sl=3590.0,
                tp=3620.0,
                volume=0.05,
                source_mode="LIVE",
                broker_venue="SIMULATED",
            )


class Test4TradeExecutionTests(Phase5BaseTestCase):
    """Master Prompt Test 4: Trade Execution & Broker Source-of-Truth chart invariant."""

    def test_market_order_advances_only_after_broker_confirmation(self) -> None:
        out = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            idempotency_key="t4_mkt_1",
            strategy_id="smc_bos",
            decision_id="dec_t4_1",
        )
        self.assertTrue(out.ok, out.to_dict())
        self.assertIsNotNone(out.trade)
        tr = out.trade
        self.assertEqual(tr.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(tr.chart_visible_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(tr.source_mode, "SIMULATED")
        self.assertTrue(tr.is_simulated)
        self.assertIsNotNone(tr.broker_ticket)
        self.assertAlmostEqual(tr.actual_fill_price, 3600.100, places=3)
        # Equity=10,000, risk=0.5% ($50), SL dist=5.0, vpu=100 -> loss/lot=$500 -> volume=0.10
        self.assertAlmostEqual(tr.volume, 0.10, places=4)
        self.assertAlmostEqual(tr.filled_volume, 0.10, places=4)
        self.assertEqual(len(self.engine.list_open_positions()), 1)

    def test_broker_rejection_handled_cleanly_never_marked_open(self) -> None:
        self.adapter.simulate_reject = "requote_rejected_by_liquidity_provider"
        out = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            idempotency_key="t4_rej_1",
        )
        self.assertFalse(out.ok)
        self.assertIsNotNone(out.trade)
        self.assertEqual(out.trade.execution_status, TradeStatus.ORDER_REJECTED)
        self.assertEqual(out.trade.chart_visible_status, TradeStatus.ORDER_REJECTED)
        self.assertFalse(out.trade.chart_view()["open_volume"] > 0)
        self.assertEqual(len(self.engine.list_open_positions()), 0)

    def test_pending_order_submit_cancel_and_bar_trigger(self) -> None:
        # 1) Submit BUY_LIMIT and cancel
        out1 = self.engine.submit_pending_order(
            symbol="XAUUSDc",
            order_type="BUY_LIMIT",
            entry=3596.000,
            sl=3591.000,
            tp=3606.000,
            idempotency_key="t4_pend_cancel",
        )
        self.assertTrue(out1.ok, out1.to_dict())
        self.assertEqual(out1.trade.execution_status, TradeStatus.ORDER_ACCEPTED)
        self.assertEqual(out1.trade.chart_visible_status, TradeStatus.ORDER_ACCEPTED)
        self.assertEqual(len(self.engine.list_pending_orders()), 1)

        canc = self.engine.cancel_pending_order(out1.trade.order_id, idempotency_key="t4_canc_1")
        self.assertTrue(canc.ok)
        self.assertEqual(canc.trade.execution_status, TradeStatus.ORDER_CANCELLED)
        self.assertEqual(canc.trade.chart_visible_status, TradeStatus.ORDER_CANCELLED)
        self.assertEqual(len(self.engine.list_pending_orders()), 0)

        # 2) Submit BUY_LIMIT on next bar and trigger via bar sweep
        self.advance_bar(300.0, bid=3600.000, ask=3600.100)
        out2 = self.engine.submit_pending_order(
            symbol="XAUUSDc",
            order_type="BUY_LIMIT",
            entry=3597.000,
            sl=3592.000,
            tp=3607.000,
            idempotency_key="t4_pend_fill",
        )
        self.assertTrue(out2.ok)
        self.assertEqual(out2.trade.chart_visible_status, TradeStatus.ORDER_ACCEPTED)

        # Bar dips to 3596.800 (triggering BUY_LIMIT @ 3597.000) and bounces to 3601.000
        self.now[0] += 300.0
        self.adapter.process_bar(
            "XAUUSDc",
            {"t": int(self.now[0]), "o": 3599.5, "h": 3601.5, "l": 3596.8, "c": 3601.0, "v": 200.0},
        )
        rep = self.engine.reconcile_with_broker()
        self.assertTrue(rep.ok)
        self.assertIn(out2.trade.order_id, rep.pending_triggered)
        reconciled = self.ledger.get_trade(out2.trade.order_id)
        self.assertEqual(reconciled.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(reconciled.chart_visible_status, TradeStatus.POSITION_OPEN)
        self.assertAlmostEqual(reconciled.actual_fill_price, 3597.000, places=3)

    def test_partial_fill_handling(self) -> None:
        self.adapter.simulate_partial_fill = 0.5
        out = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t4_partial_1",
        )
        self.assertTrue(out.ok, out.to_dict())
        self.assertEqual(out.trade.execution_status, TradeStatus.PARTIALLY_FILLED)
        self.assertEqual(out.trade.chart_visible_status, TradeStatus.PARTIALLY_FILLED)
        self.assertAlmostEqual(out.trade.filled_volume, 0.05, places=4)
        self.assertAlmostEqual(out.trade.open_volume, 0.05, places=4)


class Test5PositionManagementTests(Phase5BaseTestCase):
    """Master Prompt Test 5: Modify SL/TP, Partial Close, and Live PnL Sync."""

    def test_modify_sl_tp_chart_never_lies_before_broker_confirmation(self) -> None:
        opened = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t5_open_1",
        )
        self.assertTrue(opened.ok)
        oid = opened.trade.order_id

        # 1) Rejected SL/TP modification leaves confirmed SL/TP untouched
        self.adapter.simulate_reject = "invalid_stops"
        rej_mod = self.engine.modify_sl_tp(oid, sl=3597.000, tp=3615.000)
        self.assertFalse(rej_mod.ok)
        tr_after_rej = self.ledger.get_trade(oid)
        self.assertEqual(tr_after_rej.chart_visible_status, TradeStatus.POSITION_OPEN)
        self.assertAlmostEqual(tr_after_rej.chart_view()["sl"], 3595.100, places=3)
        self.assertAlmostEqual(tr_after_rej.chart_view()["tp"], 3610.100, places=3)
        self.adapter.simulate_reject = False

        # 2) Timeout after accept: chart_view STILL shows old SL/TP until reconciled!
        self.adapter.simulate_timeout_after_accept = True
        to_mod = self.engine.modify_sl_tp(oid, sl=3597.500, tp=3615.000, idempotency_key="t5_mod_to")
        self.assertFalse(to_mod.ok)
        self.assertTrue(to_mod.timed_out)
        tr_during_to = self.ledger.get_trade(oid)
        self.assertEqual(tr_during_to.chart_visible_status, TradeStatus.POSITION_OPEN)
        self.assertAlmostEqual(tr_during_to.chart_view()["sl"], 3595.100, places=3)
        self.assertAlmostEqual(tr_during_to.chart_view()["tp"], 3610.100, places=3)

        # Reconcile confirms broker actually applied new SL/TP -> now chart updates!
        self.adapter.simulate_timeout_after_accept = False
        rep = self.engine.reconcile_with_broker()
        self.assertTrue(rep.ok)
        self.assertIn(oid, rep.positions_modified)
        tr_reconciled = self.ledger.get_trade(oid)
        self.assertEqual(tr_reconciled.chart_visible_status, TradeStatus.POSITION_MODIFIED)
        self.assertAlmostEqual(tr_reconciled.chart_view()["sl"], 3597.500, places=3)
        self.assertAlmostEqual(tr_reconciled.chart_view()["tp"], 3615.000, places=3)

    def test_partial_close_and_live_pnl_sync(self) -> None:
        opened = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3620.100,
            volume=0.10,
            idempotency_key="t5_pclose_open",
        )
        self.assertTrue(opened.ok)
        oid = opened.trade.order_id

        # Price moves +10.0 points in our favor (3600.100 -> bid=3610.100)
        self.advance_bar(300.0, bid=3610.100, ask=3610.200)
        rep = self.engine.reconcile_with_broker()
        self.assertTrue(rep.ok)
        synced = self.ledger.get_trade(oid)
        # +10.0 * 0.10 lot * 100 vpu = +$100.0 floating PnL
        self.assertAlmostEqual(synced.unrealized_pnl, 100.0, places=3)
        self.assertAlmostEqual(synced.mark_price, 3610.100, places=3)

        # Partial close 0.04 lot -> realizes +$40.0, leaves 0.06 lot open (+$60.0 floating)
        pclose = self.engine.partial_close_position(oid, volume=0.04, idempotency_key="t5_pclose_1")
        self.assertTrue(pclose.ok, pclose.to_dict())
        self.assertEqual(pclose.trade.execution_status, TradeStatus.POSITION_MODIFIED)
        self.assertAlmostEqual(pclose.trade.open_volume, 0.06, places=4)
        self.assertAlmostEqual(pclose.trade.realized_pnl, 40.0, places=3)
        self.assertAlmostEqual(self.ledger.realized_balance(), 10040.0, places=3)


class Test6ClosingTests(Phase5BaseTestCase):
    """Master Prompt Test 6: Full Close & Broker-Side SL/TP Close Reconciliation."""

    def test_full_close_after_partial_close_no_double_counting(self) -> None:
        opened = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3625.100,
            volume=0.10,
            idempotency_key="t6_full_1",
        )
        self.assertTrue(opened.ok)
        oid = opened.trade.order_id

        self.advance_bar(300.0, bid=3610.100, ask=3610.200)
        self.engine.partial_close_position(oid, volume=0.04)  # +40.0 realized

        self.advance_bar(300.0, bid=3620.100, ask=3620.200)
        closed = self.engine.close_position(oid, idempotency_key="t6_close_1")  # +20.0 * 0.06 * 100 = +120.0
        self.assertTrue(closed.ok, closed.to_dict())
        self.assertEqual(closed.trade.execution_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(closed.trade.chart_visible_status, TradeStatus.POSITION_CLOSED)
        self.assertAlmostEqual(closed.trade.open_volume, 0.0, places=6)
        self.assertAlmostEqual(closed.trade.exit_price, 3620.100, places=3)
        self.assertAlmostEqual(closed.trade.realized_pnl, 160.0, places=3)
        self.assertAlmostEqual(self.ledger.realized_balance(), 10160.0, places=3)
        self.assertAlmostEqual(self.adapter.balance, 10160.0, places=3)

    def test_broker_side_sl_and_tp_reconciliation(self) -> None:
        # 1) Trade 1 hits TP on broker
        t1 = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t6_tp_hit",
        )
        self.assertTrue(t1.ok)
        self.advance_bar(300.0, bid=3610.500, ask=3610.600)  # triggers TP @ 3610.100 on broker
        self.assertEqual(len(self.adapter.list_open_positions()), 0)
        # Before reconciliation, ledger has not yet received broker close confirmation
        self.assertEqual(self.ledger.get_trade(t1.trade.order_id).chart_visible_status, TradeStatus.POSITION_OPEN)

        rep1 = self.engine.reconcile_with_broker()
        self.assertTrue(rep1.ok)
        self.assertIn(t1.trade.order_id, rep1.positions_closed)
        c1 = self.ledger.get_trade(t1.trade.order_id)
        self.assertEqual(c1.chart_visible_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(c1.exit_reason, "TP_HIT")
        self.assertAlmostEqual(c1.exit_price, 3610.100, places=3)
        self.assertAlmostEqual(c1.realized_pnl, 100.0, places=3)

        # 2) Trade 2 hits SL on broker
        self.advance_bar(300.0, bid=3600.000, ask=3600.100)
        t2 = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="SELL",
            sl=3605.000,
            tp=3590.000,
            volume=0.10,
            idempotency_key="t6_sl_hit",
        )
        self.assertTrue(t2.ok)
        self.advance_bar(300.0, bid=3605.000, ask=3605.100)  # ask >= 3605.000 triggers SELL SL
        rep2 = self.engine.reconcile_with_broker()
        self.assertIn(t2.trade.order_id, rep2.positions_closed)
        c2 = self.ledger.get_trade(t2.trade.order_id)
        self.assertEqual(c2.chart_visible_status, TradeStatus.POSITION_CLOSED)
        self.assertEqual(c2.exit_reason, "SL_HIT")
        self.assertAlmostEqual(c2.realized_pnl, -50.0, places=3)


class Test8FailureRecoveryAndStalenessTests(Phase5BaseTestCase):
    """Master Prompt Test 8: Disconnect Safe State, Reconcile-Before-Retry & Audit Lead #1."""

    def test_broker_disconnect_enters_safe_state_and_preserves_open_positions(self) -> None:
        opened = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t8_open_before_drop",
        )
        self.assertTrue(opened.ok)

        # Simulate broker outage
        self.adapter.simulate_disconnect = True
        rep = self.engine.reconcile_with_broker()
        self.assertFalse(rep.ok)
        self.assertEqual(rep.connection_state, BROKER_STATE_DISCONNECTED)
        self.assertEqual(self.engine.connection_state, BROKER_STATE_DISCONNECTED)
        self.assertTrue(self.engine.is_safe_locked)

        # Open position MUST NOT be falsely marked closed while disconnected (UNKNOWN != ABSENT)
        still_open = self.ledger.get_trade(opened.trade.order_id)
        self.assertEqual(still_open.execution_status, TradeStatus.POSITION_OPEN)

        # Any new order during disconnect is blocked by Gate 11 with broker_disconnected
        self.now[0] += 300.0
        blocked = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.0,
            tp=3610.0,
            idempotency_key="t8_blocked_while_down",
        )
        self.assertFalse(blocked.ok)
        self.assertIn("broker_disconnected", blocked.block_reasons)

        # Reconnect -> reconcile restores CONNECTED state cleanly
        self.adapter.simulate_disconnect = False
        self.advance_bar(60.0, bid=3601.000, ask=3601.100)
        rep_ok = self.engine.reconcile_with_broker()
        self.assertTrue(rep_ok.ok)
        self.assertEqual(self.engine.connection_state, BROKER_STATE_CONNECTED)

    def test_timeout_after_broker_accept_reconciles_without_duplicate_order(self) -> None:
        self.adapter.simulate_timeout_after_accept = True
        first = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t8_idem_timeout_accept",
        )
        # Timed out in transport after broker accepted
        self.assertFalse(first.ok)
        self.assertTrue(first.timed_out)
        self.assertTrue(first.reconciliation_required)
        self.assertEqual(first.trade.execution_status, TradeStatus.ORDER_SUBMITTED)
        # Chart NEVER claims accepted/open before confirmation arrives!
        self.assertEqual(first.trade.chart_visible_status, "PENDING_BROKER_CONFIRMATION")
        self.assertEqual(len(self.adapter.list_open_positions()), 1)

        # Clear transport timeout and retry with SAME idempotency_key -> reconciles FIRST, zero duplicate!
        self.adapter.simulate_timeout_after_accept = False
        retry = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t8_idem_timeout_accept",
        )
        self.assertTrue(retry.ok, retry.to_dict())
        self.assertTrue(retry.idempotent_replay)
        self.assertTrue(retry.reconciled)
        self.assertEqual(retry.trade.order_id, first.trade.order_id)
        self.assertEqual(retry.trade.execution_status, TradeStatus.POSITION_OPEN)
        self.assertEqual(retry.trade.chart_visible_status, TradeStatus.POSITION_OPEN)
        # Still strictly ONE position on the broker!
        self.assertEqual(len(self.adapter.list_open_positions()), 1)

    def test_timeout_before_accept_reconciles_absent_to_order_rejected(self) -> None:
        self.adapter.simulate_timeout_before_accept = True
        attempt = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            volume=0.10,
            idempotency_key="t8_timeout_absent",
        )
        self.assertFalse(attempt.ok)
        self.assertEqual(attempt.trade.execution_status, TradeStatus.ORDER_SUBMITTED)
        self.assertEqual(len(self.adapter.list_open_positions()), 0)

        self.adapter.simulate_timeout_before_accept = False
        rep = self.engine.reconcile_with_broker()
        self.assertTrue(rep.ok)
        self.assertIn(attempt.trade.order_id, rep.submitted_rejected)
        resolved = self.ledger.get_trade(attempt.trade.order_id)
        self.assertEqual(resolved.execution_status, TradeStatus.ORDER_REJECTED)
        self.assertEqual(resolved.chart_visible_status, TradeStatus.ORDER_REJECTED)

    def test_audit_lead_1_per_symbol_frozen_xauusdc_blocked_when_btcusdc_is_fresh(self) -> None:
        """Audit Lead #1 regression test: weekend fresh BTCUSDc must NEVER mask frozen XAUUSDc."""
        # Exact weekend timestamps from Audit Lead #1:
        # Saturday 2026-12-26T15:10:00Z = 1798297800, Friday last XAUUSDc bar 2026-12-24T18:35:00Z = 1798137300
        sat_now = 1798297800.0
        fri_frozen_ts = 1798137300.0  # 160,500s old (> 3000s limit)
        self.now[0] = sat_now

        # BTCUSDc is actively trading on Saturday (fresh bar 60s ago)
        self.adapter.update_quote(
            "BTCUSDc",
            bid=46900.00,
            ask=46905.00,
            ts=sat_now - 60.0,
            bars=[
                {"t": int(sat_now - 360), "o": 46880.0, "h": 46910.0, "l": 46870.0, "c": 46895.0, "v": 50.0},
                {"t": int(sat_now - 60), "o": 46895.0, "h": 46920.0, "l": 46890.0, "c": 46900.0, "v": 60.0},
            ],
        )
        # XAUUSDc has been frozen since Friday 18:35Z
        self.adapter.update_quote(
            "XAUUSDc",
            bid=3600.000,
            ask=3600.100,
            ts=fri_frozen_ts,
            bars=[
                {"t": int(fri_frozen_ts - 300), "o": 3599.0, "h": 3601.0, "l": 3598.5, "c": 3600.0, "v": 80.0},
                {"t": int(fri_frozen_ts), "o": 3600.0, "h": 3600.5, "l": 3599.5, "c": 3600.0, "v": 40.0},
            ],
        )

        # 1) BTCUSDc order passes freshness check
        btc_out = self.engine.submit_market_order(
            symbol="BTCUSDc",
            side="BUY",
            sl=46500.00,
            tp=47700.00,
            idempotency_key="lead1_btc_ok",
        )
        self.assertTrue(btc_out.ok, btc_out.to_dict())
        self.assertNotIn("stale_data", btc_out.block_reasons)

        # 2) XAUUSDc order is strictly blocked with stale_data despite BTCUSDc being fresh!
        xau_out = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            idempotency_key="lead1_xau_stale",
        )
        self.assertFalse(xau_out.ok)
        self.assertEqual(xau_out.trade.execution_status, TradeStatus.RISK_REJECTED)
        self.assertIn("stale_data", xau_out.block_reasons)
        self.assertEqual(len(self.engine.list_open_positions(symbol="XAUUSDc")), 0)

        # 3) Even passing BTCUSDc's fresh snapshot directly as target_market for XAUUSDc is rejected!
        btc_md = self.adapter.get_market_snapshots()["BTCUSDc"]
        direct_eval = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.0, tp=3610.0),
            account={"equity": 10000.0, "balance": 10000.0, "margin_free": 10000.0},
            target_market=btc_md,
            now_epoch=sat_now,
        )
        self.assertFalse(direct_eval.approved)
        self.assertIn("stale_data", direct_eval.block_reasons)

    def test_reconcile_adopts_unknown_magic_20261224_and_ignores_magic_0(self) -> None:
        # Inject an orphan position with magic==20261224 and two foreign positions (magic==0 and magic==888888)
        with self.adapter._lock:
            self.adapter._positions[91001] = {
                "ticket": 91001,
                "symbol": "XAUUSDc",
                "side": "BUY",
                "lot": 0.05,
                "volume": 0.05,
                "entry": 3598.000,
                "price_open": 3598.000,
                "price": 3600.000,
                "price_current": 3600.000,
                "sl": 3592.000,
                "tp": 3610.000,
                "profit": 10.0,
                "swap": 0.0,
                "time": int(self.now[0]),
                "magic": DEFAULT_MAGIC,
                "comment": "agi:orphan91001",
            }
            self.adapter._positions[91002] = {
                "ticket": 91002,
                "symbol": "XAUUSDc",
                "side": "SELL",
                "lot": 0.20,
                "volume": 0.20,
                "entry": 3605.000,
                "price_open": 3605.000,
                "price": 3600.100,
                "price_current": 3600.100,
                "sl": 0.0,
                "tp": 0.0,
                "profit": 98.0,
                "swap": 0.0,
                "time": int(self.now[0]),
                "magic": 0,  # Manual position — MUST NEVER BE ADOPTED OR TOUCHED
                "comment": "manual trade",
            }
            self.adapter._positions[91003] = {
                "ticket": 91003,
                "symbol": "BTCUSDc",
                "side": "BUY",
                "lot": 0.10,
                "volume": 0.10,
                "entry": 46000.0,
                "price_open": 46000.0,
                "price": 46900.0,
                "price_current": 46900.0,
                "sl": 45000.0,
                "tp": 48000.0,
                "profit": 0.9,
                "swap": 0.0,
                "time": int(self.now[0]),
                "magic": 888888,  # Another EA — MUST NEVER BE ADOPTED OR TOUCHED
                "comment": "dca-bot",
            }

        rep = self.engine.reconcile_with_broker()
        self.assertTrue(rep.ok)
        self.assertEqual(len(rep.orphan_positions_adopted), 1)
        self.assertIsNotNone(self.ledger.get_by_broker_ticket(91001))
        self.assertIsNone(self.ledger.get_by_broker_ticket(91002))
        self.assertIsNone(self.ledger.get_by_broker_ticket(91003))


class Independent11RiskGatesTests(Phase5BaseTestCase):
    """Comprehensive verification of all 11 Section 6.E deterministic risk gates."""

    def _base_account(self, **overrides: Any) -> Dict[str, Any]:
        acct = {
            "equity": 10000.0,
            "balance": 10000.0,
            "margin": 0.0,
            "margin_free": 10000.0,
            "leverage": 100.0,
        }
        acct.update(overrides)
        return acct

    def _fresh_market(self, symbol: str = "XAUUSDc", bid: float = 3600.000, ask: float = 3600.100) -> Dict[str, Dict[str, Any]]:
        return {
            symbol: {
                "symbol": symbol,
                "bid": bid,
                "ask": ask,
                "point": 0.001,
                "digits": 3,
                "tick_size": 0.001,
                "tick_value": 0.1,
                "contract_size": 1.0,
                "volume_min": 0.01,
                "volume_step": 0.01,
                "volume_max": 50.0,
                "trading_session_open": True,
                "spec_source": SPEC_SOURCE_SIMULATED_CONFIG,
                "bars": [
                    {"t": int(self.now[0] - 300), "o": bid, "h": ask, "l": bid, "c": bid, "v": 100.0},
                    {"t": int(self.now[0]), "o": bid, "h": ask, "l": bid, "c": bid, "v": 100.0},
                ],
            }
        }

    def test_all_11_gates_pass_on_clean_order_and_return_11_gate_checks(self) -> None:
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            ledger=self.ledger,
            now_epoch=self.now[0],
        )
        self.assertTrue(res.approved, res.to_dict())
        self.assertEqual(res.block_reasons, [])
        self.assertEqual(len(res.gates), 11)
        self.assertEqual([g.gate_number for g in res.gates], list(range(1, 12)))
        self.assertAlmostEqual(res.approved_volume, 0.10, places=4)

    def test_gate_01_risk_per_trade_and_min_rr(self) -> None:
        # Oversized volume exceeding 0.5% risk per trade ($250 risk = 2.5% > 0.5%)
        res_vol = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100, volume=0.50),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res_vol.approved)
        self.assertIn("risk_per_trade", res_vol.block_reasons)

        # Missing SL
        res_no_sl = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=0.0, tp=3610.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res_no_sl.approved)
        self.assertIn("risk_per_trade", res_no_sl.block_reasons)

        # Min R:R violated (SL dist=5.0, TP dist=2.0 -> RR=0.4 < 1.5, addressing Audit Lead #2)
        res_rr = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3602.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res_rr.approved)
        self.assertIn("risk_per_trade", res_rr.block_reasons)

    def test_gate_02_max_daily_loss(self) -> None:
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(equity=9650.0, balance=9650.0),
            day_start_equity=10000.0,  # 3.5% daily loss >= 3.0% limit
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("max_daily_loss", res.block_reasons)

    def test_gate_03_max_drawdown_from_persistent_ledger(self) -> None:
        # Record a losing trade in ledger creating 8.5% peak-to-trough drawdown (>= 8.0% limit)
        t = self.ledger.create_trade(
            symbol="XAUUSDc", order_type="MARKET_BUY", entry=3600.0, sl=3515.0, tp=3800.0, volume=1.0
        )
        self.ledger.transition(t.order_id, TradeStatus.SIGNAL_VALIDATED)
        self.ledger.transition(t.order_id, TradeStatus.RISK_APPROVED)
        self.ledger.transition(t.order_id, TradeStatus.ORDER_SUBMITTED)
        self.ledger.transition(t.order_id, TradeStatus.ORDER_ACCEPTED, broker_confirmed=True, broker_ticket=1)
        self.ledger.transition(t.order_id, TradeStatus.FILLED, broker_confirmed=True, filled_volume=1.0, actual_fill_price=3600.0)
        self.ledger.transition(t.order_id, TradeStatus.POSITION_OPEN, broker_confirmed=True)
        self.ledger.transition(
            t.order_id,
            TradeStatus.POSITION_CLOSED,
            broker_confirmed=True,
            exit_price=3515.0,
            realized_pnl_delta=-850.0,
        )

        self.advance_bar(300.0)
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(equity=9150.0, balance=9150.0),
            day_start_equity=9150.0,  # isolate drawdown gate from daily loss gate
            market_by_symbol=self._fresh_market(),
            ledger=self.ledger,
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("max_drawdown", res.block_reasons)

    def test_gate_04_max_open_positions(self) -> None:
        open_pos = [
            {"ticket": 1, "symbol": "XAUUSDc", "volume": 0.02, "entry": 3600.0, "sl": 3598.0},
            {"ticket": 2, "symbol": "BTCUSDc", "volume": 0.02, "entry": 46900.0, "sl": 46800.0},
            {"ticket": 3, "symbol": "BTCUSDc", "volume": 0.02, "entry": 46900.0, "sl": 46800.0},
        ]
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            open_positions=open_pos,
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("max_open_positions", res.block_reasons)

    def test_gate_05_max_exposure_volume_and_aggregate_risk(self) -> None:
        # Existing position already carries 1.8% risk ($180); candidate adds 0.5% ($50) -> 2.3% > 2.0% cap
        open_pos = [
            {"ticket": 10, "symbol": "BTCUSDc", "volume": 1.80, "entry": 46900.0, "sl": 46800.0},
        ]
        md = self._fresh_market()
        md["BTCUSDc"] = {
            "symbol": "BTCUSDc",
            "bid": 46900.0,
            "ask": 46905.0,
            "point": 0.01,
            "digits": 2,
            "tick_size": 0.01,
            "tick_value": 0.01,
            "contract_size": 0.01,
            "volume_min": 0.01,
            "volume_step": 0.01,
            "volume_max": 50.0,
        }
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            open_positions=open_pos,
            market_by_symbol=md,
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("max_exposure", res.block_reasons)

    def test_gate_06_max_spread(self) -> None:
        # Spread = 0.500 / 0.001 = 500 points > 350 limit for XAUUSDc
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(bid=3600.000, ask=3600.500),
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("max_spread", res.block_reasons)

    def test_gate_07_slippage_protection(self) -> None:
        # Expected 3600.050, live ask 3600.100 -> 50 pts drift > 25 pts max_slippage_points
        res = self.policy.evaluate(
            RiskOrderRequest(
                symbol="XAUUSDc",
                order_type="MARKET_BUY",
                sl=3595.100,
                tp=3610.100,
                expected_price=3600.050,
            ),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(bid=3600.000, ask=3600.100),
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("slippage_exceeded", res.block_reasons)

    def test_gate_08_margin_protection(self) -> None:
        # Free margin too low & post-order margin level below 150%
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(equity=10000.0, margin=7000.0, margin_free=2.0, leverage=100.0),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("insufficient_margin", res.block_reasons)

    def test_gate_09_duplicate_order_protection_idempotency_decision_and_same_bar(self) -> None:
        bar_ts = int(self.now[0])
        first = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            idempotency_key="g9_idem_1",
            decision_id="g9_dec_1",
            bar_timestamp=bar_ts,
        )
        self.assertTrue(first.ok)

        # 1) Direct RiskPolicy evaluation with duplicate idempotency_key
        dup_idem = self.policy.evaluate(
            RiskOrderRequest(
                symbol="XAUUSDc",
                order_type="MARKET_BUY",
                sl=3595.100,
                tp=3610.100,
                idempotency_key="g9_idem_1",
            ),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            ledger=self.ledger,
            now_epoch=self.now[0],
        )
        self.assertFalse(dup_idem.approved)
        self.assertIn("duplicate_order", dup_idem.block_reasons)

        # 2) Same symbol + side + bar_timestamp even after closing on the same bar
        self.engine.close_position(first.trade.order_id)
        same_bar = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side="BUY",
            sl=3595.100,
            tp=3610.100,
            idempotency_key="g9_idem_2",
            bar_timestamp=bar_ts,
        )
        self.assertFalse(same_bar.ok)
        self.assertIn("duplicate_order", same_bar.block_reasons)

    def test_gate_10_emergency_stop_and_circuit_breaker(self) -> None:
        self.policy.activate_emergency_stop("manual_operator_halt")
        res_em = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res_em.approved)
        self.assertIn("emergency_stop", res_em.block_reasons)
        self.policy.clear_emergency_stop()

        self.policy.trip_circuit_breaker("loss_streak_tripped")
        res_cb = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=self._base_account(),
            market_by_symbol=self._fresh_market(),
            now_epoch=self.now[0],
        )
        self.assertFalse(res_cb.approved)
        self.assertIn("circuit_breaker", res_cb.block_reasons)
        self.policy.reset_circuit_breaker()

    def test_gate_11_broker_disconnected_market_closed_and_stale_data(self) -> None:
        md = self._fresh_market()
        md["XAUUSDc"]["trading_session_open"] = False
        md["XAUUSDc"]["bars"][-1]["t"] = int(self.now[0] - 99999)
        res = self.policy.evaluate(
            RiskOrderRequest(symbol="XAUUSDc", order_type="MARKET_BUY", sl=3595.100, tp=3610.100),
            account=None,
            market_by_symbol=md,
            broker_connected=False,
            broker_state="DISCONNECTED",
            now_epoch=self.now[0],
        )
        self.assertFalse(res.approved)
        self.assertIn("broker_disconnected", res.block_reasons)
        self.assertIn("stale_data", res.block_reasons)
        self.assertIn("market_closed", res.block_reasons)


class HashChainTamperAndPersistentDrawdownTests(Phase5BaseTestCase):
    """SHA-256 hash-chain tamper detection & Audit Lead #3 restart-persistent drawdown."""

    def _run_closed_trade(self, idem: str, side: str, move_pts: float, volume: float = 0.10) -> None:
        self.advance_bar(300.0, bid=3600.000, ask=3600.100)
        # 5-pt SL: 0.10 lot * 5.0 pts * 100 vpu = $50 = 0.5% of $10k (within Gate 1 cap)
        sl = 3595.100 if side == "BUY" else 3605.000
        tp = 3620.100 if side == "BUY" else 3580.000
        out = self.engine.submit_market_order(
            symbol="XAUUSDc",
            side=side,
            sl=sl,
            tp=tp,
            volume=volume,
            idempotency_key=idem,
        )
        self.assertTrue(out.ok, out.to_dict())
        new_bid = round(3600.100 + move_pts, 3) if side == "BUY" else round(3600.000 - move_pts - 0.100, 3)
        new_ask = round(new_bid + 0.100, 3)
        self.advance_bar(300.0, bid=new_bid, ask=new_ask)
        closed = self.engine.close_position(out.trade.order_id)
        self.assertTrue(closed.ok, closed.to_dict())

    def test_verify_chain_catches_edited_deleted_truncated_and_reordered_lines(self) -> None:
        self._run_closed_trade("hc_1", "BUY", +5.0, volume=0.05)
        self._run_closed_trade("hc_2", "BUY", -3.0, volume=0.05)

        ver_ok = self.ledger.verify_chain()
        self.assertTrue(ver_ok)
        self.assertGreaterEqual(ver_ok.checked_count, 10)

        with open(self.ledger_path, "r", encoding="utf-8") as fh:
            original_lines = fh.readlines()

        # 1) Edited line (tampering PnL / note in middle line)
        edited = list(original_lines)
        edited[3] = edited[3].replace("SIGNAL_VALIDATED", "TAMPERED_STATE")
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.writelines(edited)
        ver_edit = self.ledger.verify_chain()
        self.assertFalse(ver_edit)
        self.assertIn("entry_hash mismatch", ver_edit.error or "")

        # Reload with verify_on_load=True raises LedgerIntegrityError
        with self.assertRaises(LedgerIntegrityError):
            TradeLedger(self.ledger_path, verify_on_load=True)

        # 2) Deleted middle line
        deleted_mid = original_lines[:4] + original_lines[5:]
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.writelines(deleted_mid)
        ver_del = self.ledger.verify_chain()
        self.assertFalse(ver_del)

        # 3) Reordered lines
        reordered = list(original_lines)
        reordered[2], reordered[3] = reordered[3], reordered[2]
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.writelines(reordered)
        ver_reord = self.ledger.verify_chain()
        self.assertFalse(ver_reord)

        # 4) Tail-truncated last line caught via head seal
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.writelines(original_lines[:-1])
        ver_trunc = self.ledger.verify_chain()
        self.assertFalse(ver_trunc)
        self.assertIn("head seal mismatch", ver_trunc.error or "")

        # Restore original -> valid again
        with open(self.ledger_path, "w", encoding="utf-8") as fh:
            fh.writelines(original_lines)
        self.assertTrue(self.ledger.verify_chain())

    def test_audit_lead_3_restart_persistent_equity_curve_and_max_drawdown(self) -> None:
        """Audit Lead #3 regression test: equity curve & peak-to-trough drawdown survive server restart."""
        # Allow consecutive losses so we can record 4 consecutive losing trades cleanly
        self.policy.config.max_consecutive_losses = 10
        # This test checks ledgers/drawdown math with a fixed 0.10 lot; after losses equity
        # dips to 9960 so $50 risk = 0.502% > 0.5% Gate 1 cap. Raise cap slightly to 0.55%
        # so the fixed-lot PnL table below stays exact (Gate 1 itself is covered elsewhere).
        self.policy.config.max_risk_per_trade_pct = 0.55

        # Start = 10,000.0
        # Trade 1 WIN: +5.0 pts * 0.10 lot * 100 = +50.0 -> equity 10,050.0 (PEAK)
        self._run_closed_trade("dd_w1", "BUY", +5.0, volume=0.10)
        # 4 Losing trades: -20, -30, -25, -15 = -90.0 -> equity 9,960.0 (TROUGH, DD = 90.0)
        self._run_closed_trade("dd_l1", "BUY", -2.0, volume=0.10)
        self._run_closed_trade("dd_l2", "BUY", -3.0, volume=0.10)
        self._run_closed_trade("dd_l3", "BUY", -2.5, volume=0.10)
        self._run_closed_trade("dd_l4", "BUY", -1.5, volume=0.10)
        # Partial recovery WIN: +40.0 -> current equity 10,000.0
        self._run_closed_trade("dd_w2", "BUY", +4.0, volume=0.10)

        dd_before = self.ledger.compute_drawdown_metrics()
        self.assertAlmostEqual(dd_before["peak_equity"], 10050.0, places=2)
        self.assertAlmostEqual(dd_before["trough_equity"], 9960.0, places=2)
        self.assertAlmostEqual(dd_before["max_drawdown_abs"], 90.0, places=2)
        self.assertAlmostEqual(dd_before["max_drawdown_pct"], round(90.0 / 10050.0 * 100.0, 4), places=4)
        self.assertEqual(dd_before["equity_points"], 7)  # genesis + 6 closed trades

        # Simulate full server restart by instantiating a brand-new TradeLedger from disk!
        reloaded = TradeLedger(self.ledger_path, initial_balance=10000.0, clock=lambda: self.now[0])
        self.assertTrue(reloaded.verify_chain())
        dd_after = reloaded.compute_drawdown_metrics()
        self.assertEqual(dd_after, dd_before)
        self.assertGreater(dd_after["max_drawdown_abs"], 0.0)
        self.assertGreater(dd_after["peak_equity"], dd_after["trough_equity"])
        self.assertEqual(len(reloaded.closed_trades()), 6)


class DynamicSymbolSpecSizingTests(Phase5BaseTestCase):
    """Dynamic SymbolSpec resolution & deterministic sizing across 2-digit, 3-digit, and 5-digit symbols."""

    def test_sizing_across_2_3_and_5_digit_symbols_and_fallback_flagging(self) -> None:
        # 1) 2-digit symbol (e.g. XAUUSD standard 2-digit: point=0.01, tick_value=1.0 -> vpu=100, step=0.01)
        spec_2d = self.spec_resolver.resolve(
            "XAUUSDm",
            broker_quote={
                "symbol": "XAUUSDm",
                "bid": 2650.00,
                "ask": 2650.20,
                "digits": 2,
                "point": 0.01,
                "tick_size": 0.01,
                "tick_value": 1.0,
                "contract_size": 100.0,
                "volume_min": 0.01,
                "volume_step": 0.01,
                "volume_max": 100.0,
                "is_live": True,
            },
            allow_config_fallback=False,
        )
        self.assertIsNotNone(spec_2d)
        self.assertEqual(spec_2d.spec_source, SPEC_SOURCE_BROKER_LIVE)
        self.assertEqual(spec_2d.digits, 2)
        # Equity=10,000, risk=0.5% ($50), SL dist=$10.00 -> loss/lot=$1,000 -> lot=0.05
        s2 = self.policy.calculate_deterministic_lot(equity=10000.0, entry=2650.20, sl=2640.20, spec=spec_2d)
        self.assertTrue(s2["viable"])
        self.assertAlmostEqual(s2["volume"], 0.05, places=4)
        self.assertAlmostEqual(s2["risk_amount"], 50.0, places=2)

        # 2) 3-digit symbol with 0.05 volume step (e.g. USDJPY: digits=3, point=0.001, tick_value=0.65, step=0.05)
        spec_3d = self.spec_resolver.resolve(
            "USDJPYm",
            broker_quote={
                "symbol": "USDJPYm",
                "bid": 154.200,
                "ask": 154.215,
                "digits": 3,
                "point": 0.001,
                "tick_size": 0.001,
                "tick_value": 0.65,
                "contract_size": 100000.0,
                "volume_min": 0.05,
                "volume_step": 0.05,
                "volume_max": 50.0,
                "is_live": True,
            },
            allow_config_fallback=False,
        )
        self.assertIsNotNone(spec_3d)
        self.assertEqual(spec_3d.digits, 3)
        # SL dist=0.500 -> loss/lot = 0.500 * 650 = $325 -> raw_lot = 50/325 = 0.1538 -> quantized to 0.15 (step 0.05)
        s3 = self.policy.calculate_deterministic_lot(equity=10000.0, entry=154.215, sl=153.715, spec=spec_3d)
        self.assertTrue(s3["viable"])
        self.assertAlmostEqual(s3["volume"], 0.15, places=4)
        self.assertLessEqual(s3["risk_pct"], 0.5)

        # 3) 5-digit FX symbol (EURUSDm: digits=5, point=0.00001, tick_value=1.0 -> vpu=100,000, step=0.01)
        spec_5d = self.spec_resolver.resolve(
            "EURUSDm",
            broker_quote={
                "symbol": "EURUSDm",
                "bid": 1.04500,
                "ask": 1.04512,
                "digits": 5,
                "point": 0.00001,
                "tick_size": 0.00001,
                "tick_value": 1.0,
                "contract_size": 100000.0,
                "volume_min": 0.01,
                "volume_step": 0.01,
                "volume_max": 50.0,
                "is_live": True,
            },
            allow_config_fallback=False,
        )
        self.assertIsNotNone(spec_5d)
        self.assertEqual(spec_5d.digits, 5)
        # SL dist=0.00200 (20 pips) -> loss/lot = 0.002 * 100,000 = $200 -> lot = 50/200 = 0.25
        s5 = self.policy.calculate_deterministic_lot(equity=10000.0, entry=1.04512, sl=1.04312, spec=spec_5d)
        self.assertTrue(s5["viable"])
        self.assertAlmostEqual(s5["volume"], 0.25, places=4)
        self.assertAlmostEqual(s5["risk_amount"], 50.0, places=2)

        # 4) Config fallback is explicitly tagged spec_source="SIMULATED_CONFIG"
        cfg_fallback_spec = self.spec_resolver.resolve("XAUUSDc", broker_quote=None, allow_config_fallback=True)
        self.assertIsNotNone(cfg_fallback_spec)
        self.assertEqual(cfg_fallback_spec.spec_source, SPEC_SOURCE_SIMULATED_CONFIG)


class MT5ScopedAdapterAndReadOnlySmokeTests(unittest.TestCase):
    """MT5ReadAndScopedAdapter magic==20261224 isolation & strictly READ-ONLY MT5 probe smoke test."""

    def setUp(self) -> None:
        self.cfg = load_config()

    def test_mt5_adapter_forbids_magic_0_defaults_unarmed_and_protects_foreign_tickets(self) -> None:
        with self.assertRaises(ValueError):
            MT5ReadAndScopedAdapter(self.cfg, magic=0)

        trade_calls: List[Dict[str, Any]] = []

        def fake_probe(payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
            return {
                "ok": True,
                "read_only": True,
                "terminal": {"connected": True, "trade_allowed": True},
                "account": {
                    "login": 99999999,
                    "server": "MockServer",
                    "currency": "USC",
                    "balance": 50000.0,
                    "equity": 50000.0,
                    "margin": 0.0,
                    "margin_free": 50000.0,
                    "leverage": 200,
                },
                "quotes": {
                    "XAUUSDc": {
                        "symbol": "XAUUSDc",
                        "bid": 3600.000,
                        "ask": 3600.120,
                        "point": 0.001,
                        "digits": 3,
                        "spread_points": 120.0,
                        "meta": {
                            "tick_size": 0.001,
                            "tick_value": 0.1,
                            "contract_size": 1.0,
                            "lot_min": 0.01,
                            "lot_step": 0.01,
                            "lot_max": 50.0,
                        },
                    }
                },
                "bars": {
                    "XAUUSDc|M5|20": {
                        "bars": [
                            {"t": 1735225500, "o": 3599.0, "h": 3601.0, "l": 3598.0, "c": 3600.0, "v": 100.0},
                            {"t": 1735225800, "o": 3600.0, "h": 3600.5, "l": 3599.5, "c": 3600.0, "v": 100.0},
                        ]
                    }
                },
                "positions": [
                    {"ticket": 111, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.02, "price_open": 3595.0, "sl": 3590.0, "tp": 3610.0, "magic": DEFAULT_MAGIC, "comment": "agi:owned111"},
                    {"ticket": 222, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.10, "price_open": 3580.0, "sl": 0.0, "tp": 0.0, "magic": 0, "comment": "manual"},
                    {"ticket": 333, "symbol": "BTCUSDc", "side": "SELL", "volume": 0.05, "price_open": 47000.0, "sl": 47500.0, "tp": 46000.0, "magic": 777777, "comment": "other_ea"},
                ],
                "orders": [
                    {"ticket": 444, "symbol": "XAUUSDc", "side": "BUY", "type": 2, "volume_current": 0.01, "price_open": 3590.0, "sl": 3585.0, "tp": 3605.0, "magic": DEFAULT_MAGIC, "comment": "agi:ord444"},
                    {"ticket": 555, "symbol": "XAUUSDc", "side": "SELL", "type": 3, "volume_current": 0.05, "price_open": 3620.0, "sl": 0.0, "tp": 0.0, "magic": 0, "comment": "manual_limit"},
                ],
            }

        def fake_trade(payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
            trade_calls.append(payload)
            return {"ok": True, "ticket": 888, "price": 3600.120, "retcode": 10009}

        adapter = MT5ReadAndScopedAdapter(
            self.cfg,
            magic=DEFAULT_MAGIC,
            probe_runner=fake_probe,
            trade_runner=fake_trade,
        )
        # 1) Default unarmed: read-only works, login/server redacted, foreign magics filtered out
        self.assertFalse(adapter.live_trading_armed)
        snap = adapter.snapshot(symbols=["XAUUSDc"])
        self.assertTrue(snap["ok"])
        self.assertEqual(snap["account"]["login"], "***REDACTED***")
        self.assertEqual(snap["account"]["server"], "***REDACTED***")
        self.assertEqual([p["ticket"] for p in snap["positions"]], [111])
        self.assertEqual([o["ticket"] for o in snap["orders"]], [444])
        self.assertEqual(snap["foreign_positions_ignored_count"], 2)

        # 2) Unarmed write attempts are rejected and NEVER invoke trade_runner
        unarmed_res = adapter.submit_market_order(symbol="XAUUSDc", side="BUY", volume=0.01, sl=3590.0, tp=3610.0)
        self.assertFalse(unarmed_res["ok"])
        self.assertEqual(unarmed_res["error"], "live_trading_not_armed")
        self.assertEqual(trade_calls, [])

        # 3) Unauthorized gate cannot arm
        with self.assertRaises(LiveTradingNotArmedError):
            adapter.arm_live_trading(ProtectedOperationsLiveGate(allow_live_arming=True, confirm_live=True, confirm_risk=False, confirm_phrase="XAC NHAN LIVE", operator_id="op"))

        # 4) In isolated mock test ONLY: verify magic==0 and other-EA tickets are strictly protected even if armed
        adapter.arm_live_trading(
            ProtectedOperationsLiveGate(
                allow_live_arming=True,
                confirm_live=True,
                confirm_risk=True,
                confirm_phrase="XAC NHAN LIVE",
                operator_id="unit_test_mock_only",
            )
        )
        with self.assertRaises(MagicScopeViolationError):
            adapter.close_position(ticket=222, magic=0)

        foreign_close = adapter.close_position(ticket=222, magic=DEFAULT_MAGIC)
        self.assertFalse(foreign_close["ok"])
        self.assertIn("magic_scope_violation", foreign_close["error"])
        foreign_ea_mod = adapter.modify_sl_tp(ticket=333, sl=47400.0, tp=46100.0, magic=DEFAULT_MAGIC)
        self.assertFalse(foreign_ea_mod["ok"])
        self.assertIn("magic_scope_violation", foreign_ea_mod["error"])
        self.assertEqual(trade_calls, [])  # Zero calls reached trade_runner for foreign tickets!

        # Owned ticket (111, magic==20261224) succeeds in mock runner with agi:<short_order_id> comment
        comment = make_agi_comment("ord_abc123def456")
        self.assertEqual(comment, "agi:abc123def456")
        self.assertEqual(parse_agi_comment("agi:abc123def456[tp]"), "abc123def456")
        own_close = adapter.close_position(ticket=111, magic=DEFAULT_MAGIC, comment=comment)
        self.assertTrue(own_close["ok"])
        self.assertEqual(len(trade_calls), 1)
        self.assertEqual(trade_calls[0]["magic"], DEFAULT_MAGIC)
        adapter.disarm_live_trading()
        self.assertFalse(adapter.live_trading_armed)

    def test_readonly_mt5_probe_smoke_test(self) -> None:
        """Strictly READ-ONLY live MT5 probe smoke test (skips cleanly if MT5 terminal unavailable).

        NEVER arms live trading, NEVER imports or spawns mt5_trade.py, NEVER sends/modifies/closes orders.
        """
        adapter = MT5ReadAndScopedAdapter(self.cfg, magic=DEFAULT_MAGIC)
        self.assertFalse(adapter.live_trading_armed)

        py = adapter.find_mt5_python()
        if not py:
            self.skipTest("No Python interpreter with MetaTrader5 installed; skipping read-only MT5 probe smoke test.")

        target_sym = str(self.cfg.get("default_symbol") or "XAUUSDc")
        snap = adapter.snapshot(symbols=[target_sym])
        if not snap.get("ok"):
            self.skipTest(f"MT5 terminal not connected/reachable ({snap.get('error')}); skipping read-only smoke test.")

        # Assert strictly read-only & unarmed before and after
        self.assertFalse(adapter.live_trading_armed)
        self.assertTrue(snap.get("read_only"))
        self.assertEqual(snap["account"]["login"], "***REDACTED***")
        self.assertEqual(snap["account"]["server"], "***REDACTED***")

        # Verify every position/order exposed by scoped snapshot belongs strictly to magic == 20261224
        for p in snap.get("positions") or []:
            self.assertEqual(int(p.get("magic") or 0), DEFAULT_MAGIC)
        for o in snap.get("orders") or []:
            self.assertEqual(int(o.get("magic") or 0), DEFAULT_MAGIC)

        spec = adapter.resolve_symbol_spec(target_sym)
        if spec is not None:
            self.assertEqual(spec.symbol, target_sym)
            self.assertEqual(spec.spec_source, SPEC_SOURCE_BROKER_LIVE)
            self.assertGreater(spec.point, 0.0)
            self.assertGreater(spec.volume_step, 0.0)
            self.assertGreaterEqual(spec.volume_max, spec.volume_min)


if __name__ == "__main__":
    unittest.main()
