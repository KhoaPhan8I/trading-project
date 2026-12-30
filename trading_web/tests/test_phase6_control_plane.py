"""Phase 6a — Deliverable 7: Only View audit and the protected control plane.

Run:
    python -m unittest trading_web.tests.test_phase6_control_plane -v

Every route of the app is called with the caller it is written for: the GET routes answer a
read-only viewer and change nothing; every other non-GET route outside /api/control/* answers
403 / 405 (chart writes stay 403 only_view_enforced). Each control action needs its confirm phrase
and the X-Control-Who header, and every attempt is audited with who, when, what and result.
Pause / resume, emergency stop, risk limits and LIVE arm / disarm do what they say.
PAPER / simulated data only: no network beyond the loopback test server on port 0, no real model call.
"""
from __future__ import annotations

import ast
import inspect
import json
import textwrap
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import asdict

from trading_web.agent_loop import LOOP_STAGES
from trading_web.control_plane import ACTIONS, LEGACY_POST_ROUTES
from trading_web.execution_engine import MT5ReadAndScopedAdapter
from trading_web.risk_policy import RiskPolicyConfig
from trading_web.server import TradingWebHandler, make_server
from trading_web.tests.test_phase4 import LiveAutoBase
from trading_web.tests.test_phase6_execution_engine import EngineBase, _quote
from trading_web.trade_ledger import TradeStatus

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
SYMBOL = "XAUUSDc"
WHO = {"X-Control-Who": "tester"}
LIVE_ARM = {"confirm_live": True, "confirm_risk": True, "confirm_phrase": "XAC NHAN LIVE"}

# method, path, status a read-only viewer gets
GET_ROUTES = (
    ("GET", "/", 200), ("GET", "/index.html", 200), ("GET", "/favicon.ico", 204), ("GET", "/static/app.js", 200),
    ("GET", "/api/health", 200), ("GET", "/api/stream?once=1", 200),
    ("GET", "/api/structure?symbol=XAUUSDc&timeframe=M5", 200), ("GET", "/api/watchlist", 200),
    ("GET", "/api/ask/history", 200), ("GET", "/api/ask/status?job_id=nope", 404), ("GET", "/api/state", 200),
    ("GET", "/api/candles?symbol=XAUUSDc&timeframe=M5&limit=60", 200), ("GET", "/api/council/latest", 200),
    ("GET", "/api/council/status?job_id=nope", 404), ("GET", "/api/council/history", 200), ("GET", "/api/auto", 200),
    ("GET", "/api/live/status", 200), ("GET", "/api/live/positions", 200), ("GET", "/api/live/audit", 200),
    ("GET", "/api/decisions/nope", 404), ("GET", "/api/journal", 200), ("GET", "/api/journal.csv", 200),
    ("GET", "/api/systems", 200), ("GET", "/api/evolution", 200), ("GET", "/api/live/auto", 200),
    ("GET", "/api/live/auto/status", 200), ("GET", "/api/live/auto-status", 200),
    ("GET", "/api/chart/objects", 200), ("GET", "/api/chart/activity", 200), ("GET", "/api/chart/viewport", 200),
    ("GET", "/api/control/status", 200), ("GET", "/api/control/risk_limits", 200), ("GET", "/api/control/audit", 200),
    ("GET", "/api/nope", 404), ("GET", "/api/control/nope", 404), ("GET", "/nope", 404),
)


class _Http:
    """Loopback test server on port 0 and raw request helpers (no mapping, no implicit confirmation)."""

    def setUp(self):
        super().setUp()
        self.server = make_server(self.app, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.assertNotIn(self.port, (8788, 8789))
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        finally:
            super().tearDown()

    def _http(self, method, path, body=None, expect=200, headers=None, raw=False):
        url = f"http://127.0.0.1:{self.port}{path}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {**(headers or {})}
        if data is not None:
            hdrs.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
        try:
            with _OPENER.open(req, timeout=20) as r:
                txt, status = r.read().decode("utf-8", errors="replace"), r.status
        except urllib.error.HTTPError as exc:
            with exc:
                txt, status = exc.read().decode("utf-8", errors="replace"), exc.code
        self.assertEqual(status, expect, f"{method} {path}: {txt[:300]}")
        return txt if raw else json.loads(txt)

    def _ctl(self, action, body=None, expect=200, who="tester"):
        """POST one control action with its confirm phrase (a body ``confirm`` overrides it)."""
        payload = {"confirm": ACTIONS[action][0], **(body or {})}
        return self._http("POST", f"/api/control/{action}", payload, expect=expect,
                          headers={"X-Control-Who": who} if who is not None else {})

    def _snapshot(self):
        """Everything a viewer write could change."""
        app = self.app
        return {
            "watched": (app.watched["symbol"], app.watched["timeframe"]), "mode": app.mode,
            "auto_cycle": dict(app.auto_cycle), "positions": len(app.paper.view({})["positions"]),
            "closed": len(app.paper.all_closed()), "loop": app.loop.state()["state"],
            "jobs": len(app._jobs), "ask_jobs": len(app._ask_jobs), "live_audit": len(app.live_audit.tail(1000)),
            "limits": asdict(app.paper.policy.config), "live_token": app._live_token,
        }

    def _order(self, price, **extra):
        return {"symbol": SYMBOL, "side": "BUY", "lot": 0.01, "entry": price, "sl": price - 6.0, "tp": price + 12.0,
                **extra}

    def _price(self):
        return float(self.app.market.get_market(SYMBOL, "M5", 5, source="auto", force=True)["bid"])


class RouteTableTests(_Http, EngineBase):
    def test_get_routes_answer_a_read_only_viewer(self):
        before = self._snapshot()
        for method, path, expect in GET_ROUTES:
            res = self._http(method, path, expect=expect, raw=True)
            if path.startswith("/api/stream"):
                self.assertTrue(res.startswith("retry:") and '"type": "state"' in res, path)
            elif path.startswith("/api/") and expect == 200 and path != "/api/journal.csv":
                self.assertIsInstance(json.loads(res), dict, path)
        self.assertEqual(self._http("GET", "/api/control/status")["loop_state"]["state"], "RUNNING")
        self.assertEqual(self._snapshot(), before)

    def test_route_table_lists_every_get_route_of_the_server(self):
        tree = ast.parse(textwrap.dedent(inspect.getsource(TradingWebHandler.do_GET)))
        literals = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
                    and isinstance(n.value, str) and n.value.startswith("/")}
        listed = {path.split("?")[0] for _method, path, _expect in GET_ROUTES}
        prefixes = {p for p in literals if p.endswith("/")}  # /static/, /api/decisions/, the /api/ 404 fallthrough
        self.assertEqual(sorted(p for p in literals if p not in prefixes and p not in listed), [])
        for prefix in prefixes - {"/api/"}:
            self.assertTrue(any(path.startswith(prefix) for path in listed), prefix)

    def test_every_mutating_route_outside_the_control_plane_is_read_only(self):
        before = self._snapshot()
        # the legacy POST routes: refused even with the control plane's phrase and who header
        for path, action in LEGACY_POST_ROUTES.items():
            res = self._http("POST", path, {"confirm": ACTIONS[action][0], "mode": "LIVE", "enabled": True},
                             expect=403, headers=WHO)
            self.assertEqual((res["error"], res["control_path"]), ("viewer_read_only", f"/api/control/{action}"), path)
        for path in ("/api/chart", "/api/chart/objects", "/api/chart/activity", "/api/chart/viewport"):
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                res = self._http(method, path, {"confirm": "PAUSE"} if method != "DELETE" else None, expect=403, headers=WHO)
                self.assertEqual(res["error"], "only_view_enforced", f"{method} {path}")
        for method in ("PUT", "PATCH", "DELETE"):
            self._http(method, "/api/control/pause", {"confirm": "PAUSE"}, expect=405, headers=WHO)
            self._http(method, "/api/control/risk_limits", {"confirm": "SET_RISK_LIMITS"}, expect=405, headers=WHO)
            self._http(method, "/api/state", None, expect=405)
            self._http(method, "/", None, expect=405)
        self._http("POST", "/api/nope", {"confirm": "PAUSE"}, expect=404, headers=WHO)
        self._http("POST", "/api/control/nope", {"confirm": "PAUSE"}, expect=404, headers=WHO)
        self._http("POST", "/", {}, expect=405)
        # no CORS preflight is ever approved, so a browser page cannot reach the control plane
        self._http("OPTIONS", "/api/control/pause", None, expect=501, raw=True)
        self.assertEqual(self._snapshot(), before)

    def test_get_state_cannot_change_what_the_agent_works_on(self):
        before = self._snapshot()
        for qs in ("?symbol=BTCUSDc", "?timeframe=H1", "?symbol=BTCUSDc&timeframe=H1"):
            res = self._http("GET", "/api/state" + qs, expect=403)
            self.assertEqual(res["error"], "viewer_read_only")
        self.assertEqual(self._snapshot(), before)
        # the workspace is set on the control plane, and the chart follows it
        self.assertEqual(self.app.chart_controller.viewport.symbol, "XAUUSDc")
        res = self._ctl("workspace", {"symbol": "BTCUSDc", "timeframe": "H1"})
        self.assertEqual((res["symbol"], res["timeframe"]), ("BTCUSDc", "H1"))
        self.assertEqual(self._http("GET", "/api/state")["watched"], {"symbol": "BTCUSDc", "timeframe": "H1"})


class ControlHoldTests(_Http, EngineBase):
    def test_pause_holds_the_loop_and_resume_releases_it(self):
        app = self.app
        self.assertEqual(self._ctl("auto", {"enabled": True, "interval_sec": 30})["ok"], True)
        self.assertEqual(app._auto_tick()["skipped"], None)

        denied = self._http("POST", "/api/control/pause", {}, expect=403, headers=WHO)
        self.assertEqual((denied["error"], denied["required_confirm"]), ("confirmation_required", "PAUSE"))
        self.assertEqual(self._http("POST", "/api/control/pause", {"confirm": "PAUSE"}, expect=400)["error"], "who_required")
        self.assertEqual(app.loop.state()["state"], "RUNNING")

        ok = self._ctl("pause", {"reason": "operator check"})
        self.assertEqual((ok["ok"], ok["loop_state"]["state"]), (True, "PAUSED"))
        self.assertEqual((ok["control"]["action"], ok["control"]["who"], ok["control"]["audit_id"][:3]),
                         ("pause", "tester", "au_"))
        self.assertEqual(app.loop.state()["reason"], "paused by tester: operator check")
        # a held loop launches nothing, evolves nothing and refuses a manual run
        tick = app._auto_tick()
        self.assertEqual((tick["ran"], tick["launched"], tick["skipped"], tick["paused_reason"]),
                         (False, [], "agent_paused", "paused"))
        self.assertEqual(len(app._jobs), 0)
        self.assertEqual(app._evolution_tick(), {"enabled": True, "held": "PAUSED"})
        code, res = app.run_council_async(SYMBOL, "M5", "auto")
        self.assertEqual((code, res["error"], res["loop_state"]), (409, "agent is PAUSED — no council cycle", "PAUSED"))
        ctx = app.loop.run_cycle(SYMBOL, "M5", "auto", auto_run=True)
        self.assertEqual(list(ctx["stages"]), list(LOOP_STAGES))
        self.assertEqual(set(ctx["stages"].values()), {"skipped"})
        self.assertEqual({m["reason"] for m in ctx["stage_meta"].values()}, {"cycle_paused:paused"})
        self.assertEqual(ctx["verdict"], None)
        # the hold is visible on every read surface
        st = self._http("GET", "/api/state")
        self.assertEqual(st["control"]["agent_paused"], True)
        self.assertEqual(st["control"]["loop_state"]["state"], "PAUSED")
        self.assertEqual((st["loop"]["state"], st["auto"]["agent_paused"], st["auto"]["auto_paused"],
                          st["auto"]["paused_reason"]), ("PAUSED", True, True, "agent_paused"))
        self.assertEqual(self._http("GET", "/api/health")["control"]["agent_paused"], True)
        status = self._http("GET", "/api/control/status")
        self.assertEqual((status["agent_paused"], status["emergency_stop"], status["loop_state"]["state"]),
                         (True, False, "PAUSED"))
        self.assertEqual(status["actions"], {name: phrase for name, (phrase, _run) in ACTIONS.items()})
        stage = next(e for e in self._events(["LOOP_STAGE"]) if e["outcome"] == "agent_paused")
        self.assertEqual((stage["stage"], stage["outcome"], stage["meta"]), ("RISK_CHECK", "agent_paused",
                                                                              {"control": "pause", "who": "tester"}))
        self.assertTrue(stage["cycle_id"].startswith("ctl_"))
        # the hold survives a restart
        app2 = self.make_app()
        try:
            self.assertEqual(app2.loop.state()["state"], "PAUSED")
        finally:
            app2.shutdown()

        ok = self._ctl("resume")
        self.assertEqual(ok["loop_state"]["state"], "RUNNING")
        self.assertEqual(app._auto_tick()["skipped"], None)
        self.assertEqual(app._evolution_tick().get("held"), None)
        ctx = app.loop.run_cycle(SYMBOL, "M5", "auto")
        self.assertNotEqual(set(ctx["stages"].values()), {"skipped"})
        self.assertIn("agent_resumed", [e["outcome"] for e in self._events(["LOOP_STAGE"])])

    def test_pause_arriving_mid_cycle_still_blocks_the_order(self):
        app, ctl = self.app, self.app.chart_controller
        real_sync = ctl.sync_market_analysis

        def sync_then_pause(*a, **k):
            res = real_sync(*a, **k)
            app.loop.set_state("PAUSED", "operator pause")
            return res

        ctl.sync_market_analysis = sync_then_pause
        try:
            ctx = app.loop.run_cycle(SYMBOL, "M5", "auto", auto_run=True)
        finally:
            ctl.sync_market_analysis = real_sync
        self.assertEqual((ctx["stages"]["ANALYZE"], ctx["stages"]["VALIDATE"]), ("ok", "ok"))
        self.assertIsNotNone(ctx["verdict"])
        self.assertEqual(ctx["stages"]["RISK_CHECK"], "blocked")  # the independent gate reads the hold itself
        self.assertIn("loop_state:PAUSED", ctx["stage_meta"]["RISK_CHECK"]["block_reasons"])
        self.assertEqual(ctx["stages"]["EXECUTE"], "blocked")
        self.assertEqual(ctx["execution"]["note"], "loop PAUSED — không vào lệnh mới")
        self.assertEqual(app.paper.state["positions"], [])
        self.assertEqual(app.loop.state()["state"], "PAUSED")
        self.assertFalse(self._http("GET", "/api/control/status")["emergency_stop"])

    def test_emergency_stop_blocks_every_new_order_until_released(self):
        app = self.app
        self.assertEqual(self._ctl("auto", {"enabled": True, "interval_sec": 30})["ok"], True)
        price = self._price()
        payload = self._order(price)
        res, err = app.paper.open_position(payload, _quote(price))
        self.assertIsNone(err, err)
        pid = res["position"]["id"]

        ok = self._ctl("emergency_stop", {"reason": "manual kill switch test"})
        self.assertEqual((ok["ok"], ok["loop_state"]["state"], ok["closed"], ok["note"]),
                         (True, "EMERGENCY_STOP", [], None))
        self.assertTrue(app.paper.policy.emergency_stop_active)
        # every new order is rejected by the emergency gate, the open position is left alone
        pre = app.paper.precheck(payload, _quote(price))
        gate = next(g for g in pre["gates"] if g["name"] == "emergency_stop_and_circuit_breaker")
        self.assertEqual((pre["approved"], gate["passed"], gate["codes"]), (False, False, ["emergency_stop"]))
        res2, err2 = app.paper.open_position({**payload, "decision_id": "dec_ctl_1"}, _quote(price))
        self.assertIsNone(res2)
        self.assertIn("RISK_REJECTED: ", err2)
        self.assertIn("emergency_stop_and_circuit_breaker (emergency_stop=True", err2)
        self.assertEqual([p["id"] for p in app.paper.view({})["positions"]], [pid])
        # the loop is held and the state is visible everywhere
        tick = app._auto_tick()
        self.assertEqual((tick["ran"], tick["skipped"], tick["paused_reason"]),
                         (False, "agent_emergency_stop", "emergency_stop"))
        ctx = app.loop.run_cycle(SYMBOL, "M5", "auto", auto_run=True)
        self.assertEqual(set(ctx["stages"].values()), {"skipped"})
        self.assertEqual(ctx["paused"], "emergency_stop")
        st = self._http("GET", "/api/state")
        self.assertEqual(st["control"]["emergency_stop"], True)
        self.assertEqual(st["control"]["emergency_stop_reason"], "tester: manual kill switch test")
        self.assertEqual((st["auto"]["emergency_stop"], st["auto"]["paused_reason"]), (True, "emergency_stop"))
        self.assertEqual(self._http("GET", "/api/health")["control"]["emergency_stop"], True)
        self.assertEqual(self._http("GET", "/api/control/status")["emergency_stop"], True)
        stopped = next(e for e in self._events(["LOOP_STAGE"]) if e["outcome"] == "emergency_stop")
        self.assertEqual(stopped["meta"],
                         {"control": "emergency_stop", "who": "tester", "reason": "manual kill switch test", "closed": []})
        # the stop survives a restart: the rebuilt policy is stopped again
        app2 = self.make_app()
        try:
            self.assertEqual(app2.loop.state()["state"], "EMERGENCY_STOP")
            self.assertTrue(app2.paper.policy.emergency_stop_active)
            self.assertFalse(app2.paper.precheck(payload, _quote(price))["approved"])
        finally:
            app2.shutdown()
        # pause and resume cannot override an emergency stop
        self.assertEqual(self._ctl("pause", expect=409)["ok"], False)
        self.assertEqual(self._ctl("resume", expect=409)["ok"], False)
        self.assertEqual(app.loop.state()["state"], "EMERGENCY_STOP")
        # with the explicit flag the stop closes open PAPER positions through the engine
        ok2 = self._ctl("emergency_stop", {"close_positions": True, "reason": "flatten"})
        self.assertEqual((ok2["closed"], ok2["note"]), ([pid], None))
        self.assertEqual(app.paper.view({})["positions"], [])
        closed = app.paper.all_closed()[-1]
        self.assertEqual((closed["id"], closed["exit_reason"], closed["source_mode"]), (pid, "EMERGENCY_STOP", "PAPER"))
        self.assertEqual(app.paper.ledger.get_trade(pid).execution_status, TradeStatus.POSITION_CLOSED)
        self.assertTrue(app.paper.ledger.verify_chain().valid)
        close = self._events(["CLOSING_POSITION"])[-1]
        self.assertEqual((close["meta"]["reason"], close["meta"]["rule"], close["meta"]["who"]),
                         ("EMERGENCY_STOP", "emergency_stop", "tester"))
        self.assertEqual(self._events(["LOOP_STAGE"])[-1]["meta"]["closed"], [pid])

        ok3 = self._ctl("emergency_release")
        self.assertEqual((ok3["ok"], ok3["loop_state"]["state"]), (True, "RUNNING"))
        self.assertFalse(app.paper.policy.emergency_stop_active)
        self.assertTrue(app.paper.precheck(payload, _quote(price))["approved"])
        self.assertEqual(app._auto_tick()["skipped"], None)
        self.assertEqual(self._events(["LOOP_STAGE"])[-1]["outcome"], "emergency_released")
        self.assertEqual(self._ctl("emergency_release", expect=409)["ok"], False)

    def test_risk_limits_are_validated_persisted_and_enforced(self):
        app = self.app
        default = self._http("GET", "/api/control/risk_limits")["limits"]
        self.assertEqual(default, asdict(RiskPolicyConfig.from_app_config(self.cfg)))
        self.assertEqual(self._http("GET", "/api/state")["control"]["risk_limits"], default)
        for limits in ({"max_risk_per_trade_pct": 0.25, "nope": 1}, {"max_lot": -1}, {"max_open_positions": 0},
                       {"max_open_positions": 2.0}, {"max_risk_per_trade_pct": 2.0}, {"hard_max_risk_pct": 5.0},
                       {"require_tp": "yes"}, {"max_lot": True}, {"default_timeframe": " "}, {"max_spread_points_by_symbol": []}):
            res = self._ctl("risk_limits", {"limits": limits}, expect=400)
            self.assertEqual((res["ok"], res["error"].startswith("risk limits không hợp lệ: ")), (False, True), limits)
        for body in ({"limits": {}}, {}, {"limits": [1]}):
            self.assertEqual(self._ctl("risk_limits", body, expect=400)["ok"], False, body)
        self.assertEqual(asdict(app.paper.policy.config), default)  # a refused change leaves the policy alone

        limits = {"max_risk_per_trade_pct": 0.25, "max_open_positions": 1, "max_positions_per_symbol": 2}
        ok = self._ctl("risk_limits", {"limits": limits})
        expected = {**default, **limits}
        self.assertEqual(ok["limits"], expected)
        self.assertEqual(asdict(app.paper.policy.config), expected)
        self.assertEqual(self._http("GET", "/api/control/risk_limits")["limits"], expected)
        self.assertEqual(self._http("GET", "/api/state")["control"]["risk_limits"], expected)
        # the order authority enforces the limit that was just set
        price = self._price()
        payload = self._order(price)
        res, err = app.paper.open_position(payload, _quote(price))
        self.assertIsNone(err, err)
        pre = app.paper.precheck({**payload, "decision_id": "dec_ctl_limits"}, _quote(price))
        gate = next(g for g in pre["gates"] if g["name"] == "max_open_positions")
        self.assertEqual((pre["approved"], gate["codes"]), (False, ["max_open_positions"]))
        res2, err2 = app.paper.open_position({**payload, "decision_id": "dec_ctl_limits"}, _quote(price))
        self.assertIsNone(res2)
        self.assertIn("RISK_REJECTED: max_open_positions", err2)
        # saved limits survive a restart and a paper reset, which both rebuild the policy
        app2 = self.make_app()
        try:
            self.assertEqual(asdict(app2.paper.policy.config), expected)
        finally:
            app2.shutdown()
        self.assertEqual(self._ctl("paper/reset", {})["ok"], True)
        self.assertEqual(asdict(app.paper.policy.config), expected)


class ControlAuditTests(_Http, EngineBase):
    def test_every_action_needs_its_confirmation_and_is_audited(self):
        before = self._snapshot()
        for action in ACTIONS:
            for body in ({}, {"confirm": "yes"}):
                res = self._http("POST", f"/api/control/{action}", body, expect=403, headers=WHO)
                self.assertEqual(res["error"], "confirmation_required", action)
                self.assertEqual(res["required_confirm"], ACTIONS[action][0])
                self.assertEqual(res["control"]["who"], "tester")
        self.assertEqual(self._snapshot(), before)
        events = self._http("GET", "/api/control/audit?limit=1000")
        rows = events["events"][-2 * len(ACTIONS):]
        self.assertEqual(events["count"], 2 * len(ACTIONS))
        self.assertEqual([r["event"] for r in rows], [a for a in ACTIONS for _ in range(2)])
        for row in rows:
            self.assertTrue(row["id"].startswith("au_") and row["ts"])
            self.assertEqual(row["data"]["who"], "tester")
            self.assertEqual((row["data"]["status"], row["data"]["ok"]), (403, False))
            self.assertEqual(row["data"]["request"], {})
            self.assertEqual(row["data"]["result"]["error"], "confirmation_required")
            self.assertEqual(row["data"]["result"]["required_confirm"], ACTIONS[row["event"]][0])
        # who comes from the header only
        res = self._http("POST", "/api/control/pause", {"confirm": "PAUSE", "who": "body"}, expect=400)
        self.assertEqual(res["error"], "who_required")
        self.assertEqual(self._http("GET", "/api/control/audit?limit=1")["events"][-1]["data"]["who"], "")
        app_state = self.app.loop.state()["state"]
        self.assertEqual(app_state, "RUNNING")
        # a rebound DNS name is not a loopback client: refused before any action, not audited
        n = len(self.app.control.audit.tail(1000))
        res = self._http("POST", "/api/control/pause", {"confirm": "PAUSE"}, expect=403,
                         headers={**WHO, "Host": "evil.example"})
        self.assertIn("loopback", res["error"])
        self.assertEqual(len(self.app.control.audit.tail(1000)), n)
        self.assertEqual(self.app.loop.state()["state"], app_state)

        # accepted and refused-by-the-app actions are audited with their result; phrases and tokens are not kept
        self.assertEqual(len(self._http("GET", "/api/control/audit?limit=1000")["events"]), 2 * len(ACTIONS) + 1)
        ok = self._ctl("pause", {"reason": "audit check"})
        row = self._http("GET", "/api/control/audit?limit=1")["events"][-1]
        self.assertEqual((row["event"], row["data"]["who"], row["data"]["status"], row["data"]["ok"]),
                         ("pause", "tester", 200, True))
        self.assertEqual(row["data"]["request"], {"reason": "audit check"})
        self.assertEqual(row["data"]["result"]["loop_state"]["state"], "PAUSED")
        self.assertEqual(ok["control"]["audit_id"], row["id"])
        refused = self._ctl("emergency_release", expect=409)
        self.assertEqual(refused["control"]["audit_id"], self._http("GET", "/api/control/audit?limit=1")["events"][-1]["id"])
        row = self._http("GET", "/api/control/audit?limit=1")["events"][-1]
        self.assertEqual((row["event"], row["data"]["status"], row["data"]["ok"], row["data"]["result"]["ok"]),
                         ("emergency_release", 409, False, False))
        self._ctl("live/arm", LIVE_ARM, expect=403)  # live execution is disabled in this app
        row = self._http("GET", "/api/control/audit?limit=1")["events"][-1]
        self.assertEqual(row["data"]["request"], {"confirm_live": True, "confirm_risk": True})
        self.assertEqual(row["data"]["status"], 403)
        page = self._http("GET", "/api/control/audit?limit=3")
        self.assertEqual((page["count"], page["events"]), (3, self._http("GET", "/api/control/audit?limit=1000")["events"][-3:]))
        self.assertEqual(len(self._http("GET", "/api/control/audit?limit=1000")["events"]), 2 * len(ACTIONS) + 4)


class ControlPlaneLiveTests(_Http, LiveAutoBase):
    def test_live_arm_disarm_keep_their_own_gate_and_default_to_disarmed(self):
        self.assertFalse(MT5ReadAndScopedAdapter().live_trading_armed)
        status = self._http("GET", "/api/control/status")
        self.assertEqual((status["live_trading_armed"], status["live_execution_enabled"], status["mode"]),
                         (False, True, "PAPER"))
        self.assertEqual(self._http("GET", "/api/state")["control"]["live_trading_armed"], False)
        # the control phrase is not enough: the app's own gate refuses while the mode is PAPER
        res = self._ctl("live/arm", LIVE_ARM, expect=403)
        self.assertFalse(res["ok"])
        self.assertFalse(self.app._live_session_armed())
        self.enter_live(self.app)
        self.assertEqual(self._ctl("live/arm", {**LIVE_ARM, "confirm_phrase": "WRONG"}, expect=400)["ok"], False)
        self.assertFalse(self.app._live_session_armed())
        armed = self._ctl("live/arm", LIVE_ARM)
        self.assertTrue(armed["ok"] and armed["token"])
        self.assertTrue(self.app._live_session_armed())
        self.assertEqual(self._http("GET", "/api/control/status")["live_trading_armed"], True)
        # the session token reaches the caller, never the audit record
        row = self._http("GET", "/api/control/audit?limit=1")["events"][-1]
        self.assertEqual((row["event"], row["data"]["status"], row["data"]["ok"]), ("live/arm", 200, True))
        self.assertNotIn("token", json.dumps(row))
        self.assertNotIn(armed["token"], json.dumps(row))
        # a live order still needs the session token
        self.assertEqual(self._ctl("live/close_all", {}, expect=403)["ok"], False)
        dis = self._ctl("live/disarm", {"reason": "test done"})
        self.assertEqual((dis["ok"], dis["armed"]), (True, False))
        self.assertEqual(self._http("GET", "/api/control/status")["live_trading_armed"], False)

    def test_emergency_stop_blocks_live_orders_before_any_broker_call(self):
        self.arm_auto()  # LIVE mode + LIVE AUTO armed on the mock broker
        self.app.set_auto({"enabled": True, "interval_sec": 60, "symbols": ["XAUUSDc"]})
        token = self._ctl("live/arm", LIVE_ARM)["token"]
        self.assertEqual(self._ctl("emergency_stop", {"reason": "kill switch"})["ok"], True)
        self.assertEqual(self._http("GET", "/api/state")["control"]["emergency_stop"], True)
        calls = len(self.broker.calls)
        code, res = self.app.live_order({"token": token, "symbol": "XAUUSDc", "side": "BUY", "volume": 0.01,
                                         "sl": 3600.0, "tp": 3700.0})
        self.assertEqual((code, res["ok"], res["emergency_stop"]), (409, False, True))
        self.assertEqual(self.app.live_audit.tail(1)[0]["event"], "order_rejected_emergency_stop")
        out = self.app._process_live_auto_verdict({"symbol": "XAUUSDc", "action": "BUY", "timeframe": "M5"})
        self.assertEqual((out["opened"], out["closed"], out.get("emergency_stop")), (False, [], True))
        self.assertIn("EMERGENCY STOP", out["note"])
        blocked = self.app.live_audit.tail(1)[0]
        self.assertEqual((blocked["event"], blocked["data"]["reason"]), ("live_auto_blocked", "emergency_stop"))
        self.assertEqual(len(self.broker.calls), calls)
        # released: the veto is gone and the same paths run their normal gates again
        self.assertEqual(self._ctl("emergency_release")["ok"], True)
        self.assertNotIn("emergency_stop", self.app._process_live_auto_verdict(
            {"symbol": "XAUUSDc", "action": "BUY", "timeframe": "M5"}))


if __name__ == "__main__":
    unittest.main()
