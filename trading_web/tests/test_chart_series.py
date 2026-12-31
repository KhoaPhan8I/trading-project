"""Per-bar RSI/ATR series behind the Superchart panes (stdlib unittest).

Run:
    python -m unittest trading_web.tests.test_chart_series -v
"""
from __future__ import annotations

import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from trading_web.app import load_config  # noqa: E402
from trading_web.market import MarketService  # noqa: E402
from trading_web.onchart_bridge import indicators  # noqa: E402


def _bars(n=80):
    out = []
    p = 2400.0
    for i in range(n):
        c = p + math.sin(i * 1.7) * 3.0
        out.append({"t": 1_700_000_000 + 300 * i, "o": p, "h": max(p, c) + abs(math.cos(i)) * 2,
                    "l": min(p, c) - abs(math.sin(i * 0.7)) * 2, "c": c, "v": 100.0 + i})
        p = c
    return out


class ChartSeriesTests(unittest.TestCase):
    def test_series_end_at_the_scalar_values(self):
        bars = _bars()
        closes = [b["c"] for b in bars]
        rsi = indicators.rsi_series(closes)
        atr = indicators.atr_series(bars)
        self.assertEqual((len(rsi), len(atr)), (80, 80))
        self.assertEqual(rsi[:14], [None] * 14)
        self.assertEqual(atr[:14], [None] * 14)
        self.assertAlmostEqual(rsi[-1], indicators.rsi(closes), places=9)
        self.assertAlmostEqual(atr[-1], indicators.atr(bars), places=9)

    def test_short_history_is_all_none(self):
        self.assertEqual(indicators.rsi_series([1.0] * 10), [None] * 10)
        self.assertEqual(indicators.atr_series(_bars(5)), [None] * 5)

    def test_candles_payload_carries_aligned_series(self):
        ms = MarketService(load_config())
        md = ms.get_market("XAUUSDc", "M5", 120, source="demo")
        ind = md["indicators"]
        self.assertEqual(len(ind["rsi14_series"]), len(md["bars"]))
        self.assertEqual(len(ind["atr14_series"]), len(md["bars"]))
        self.assertAlmostEqual(ind["rsi14_series"][-1], ind["rsi14"], places=6)
        self.assertAlmostEqual(ind["atr14_series"][-1], ind["atr14"], places=6)


if __name__ == "__main__":
    unittest.main()
