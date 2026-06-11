"""Unit tests for the monitor's core invariants (stdlib unittest)."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from btc_monitor import AlertHub, BookLevel, BookSnapshot, Monitor, MonitorConfig, Side, Trade
from btc_monitor.indicators import ATR, EMA, CandleAggregator, RollingWindow
from btc_monitor.orderbook import OrderBook
from btc_monitor.signals import PremiumTracker, TradeIntensity


def book(ts, mid, skew=0.0, qty=2.0):
    bids = tuple(BookLevel(round(mid * (1 - 0.0001 * (i + 1)), 2),
                           qty * (1 + max(0, skew))) for i in range(10))
    asks = tuple(BookLevel(round(mid * (1 + 0.0001 * (i + 1)), 2),
                           qty * (1 + max(0, -skew))) for i in range(10))
    return BookSnapshot(ts, bids, asks)


def feed_calm(m, n=120, ts0=1000.0, price=68000.0, dt=0.25):
    ts = ts0
    for i in range(n):
        ts += dt
        m.on_book(book(ts, price))
        m.on_trade(Trade(ts, price, 0.1, Side.BUY if i % 2 else Side.SELL))
    return ts, price


class TestIndicators(unittest.TestCase):
    def test_ema_converges(self):
        e = EMA(10)
        for _ in range(1000):
            e.update(100.0)
        self.assertAlmostEqual(e.value, 100.0, places=6)

    def test_atr_needs_warmup(self):
        atr = ATR(14)
        agg = CandleAggregator(60)
        ts = 0.0
        last = None
        for i in range(20):
            ts += 61
            c = agg.update(ts, 100 + i, 1.0)
            if c:
                last = atr.update(c)
        self.assertIsNotNone(last)

    def test_rolling_extent_catches_roundtrip(self):
        w = RollingWindow(300)
        w.push(0, 100)
        w.push(1, 95)   # -5% dip
        w.push(2, 100)  # back to start
        self.assertAlmostEqual(w.pct_change(), 0.0)       # endpoints flat
        self.assertGreaterEqual(w.extent_pct(), 5.0)       # but swing is caught


class TestOrderBook(unittest.TestCase):
    def test_crossed_book_unhealthy(self):
        ob = OrderBook(10, 0.01)
        ob.apply_snapshot(BookSnapshot(1, (BookLevel(101, 1),), (BookLevel(100, 1),)))
        self.assertFalse(ob.health().ok)

    def test_imbalance_sign(self):
        ob = OrderBook(10, 0.01)
        ob.apply_snapshot(book(1, 100, skew=1.0))  # bid-heavy
        self.assertGreater(ob.imbalance(), 0)

    def test_wide_spread_unhealthy(self):
        ob = OrderBook(10, 0.001)
        ob.apply_snapshot(BookSnapshot(1, (BookLevel(99, 1),), (BookLevel(101, 1),)))
        self.assertFalse(ob.health().ok)


class TestTradeIntensity(unittest.TestCase):
    def test_whale_is_capped(self):
        cfg = MonitorConfig()
        ti = TradeIntensity(cfg)
        ts = 0.0
        for i in range(80):
            ts += 0.25
            ti.update(Trade(ts, 100, 0.1, Side.BUY if i % 2 else Side.SELL))
        ts += 0.25
        ti.update(Trade(ts, 100, 100.0, Side.BUY))  # whale
        self.assertLess(ti.ratio(ts), 0.5)


class TestMonitor(unittest.TestCase):
    def test_calm_no_alert(self):
        cap = []
        m = Monitor(MonitorConfig(), AlertHub(60, sinks=[cap.append]))
        feed_calm(m, 300)
        self.assertEqual([a for a in cap if a.kind == "volatility"], [])

    def test_glitch_rejected(self):
        cap = []
        m = Monitor(MonitorConfig(), AlertHub(60, sinks=[cap.append]))
        ts, price = feed_calm(m, 60)
        m.on_trade(Trade(ts + 0.25, 1.0, 0.1, Side.SELL))
        self.assertGreaterEqual(m.state.rejected_ticks, 1)
        self.assertEqual([a for a in cap if a.kind == "volatility"], [])

    def test_real_move_alerts_and_escalates(self):
        cap = []
        m = Monitor(MonitorConfig(), AlertHub(60, sinks=[cap.append]))
        ts, price = feed_calm(m, 120)
        for _ in range(40):
            ts += 0.25
            price *= (1 - 0.001)
            m.on_book(book(ts, price, skew=-0.5))
            m.on_trade(Trade(ts, round(price, 2), 0.3, Side.SELL))
        vol = [a for a in cap if a.kind == "volatility"]
        self.assertGreaterEqual(len(vol), 1)
        self.assertTrue(any(a.severity == "critical" for a in vol))

    def test_safe_mode_suppresses_trend(self):
        m = Monitor(MonitorConfig(), AlertHub(60, sinks=[lambda a: None]))
        ts, _ = feed_calm(m, 80)
        m.watchdog(ts + 10)  # induce staleness
        self.assertTrue(m.state.safe_mode)
        self.assertEqual(m._update_trend(ts + 10), [])

    def test_premium_persistent_vs_spike(self):
        cap = []
        m = Monitor(MonitorConfig(), AlertHub(0, sinks=[cap.append]))
        ts, base = 0.0, 68000.0
        for _ in range(50):
            ts += 5
            m.on_reference_price(ts, base * 1.03, base)
        self.assertEqual([a for a in cap if a.kind == "premium"], [])
        ts += 5
        m.on_reference_price(ts, base * 1.08, base)
        self.assertGreaterEqual(len([a for a in cap if a.kind == "premium"]), 1)


class TestPremiumTracker(unittest.TestCase):
    def test_zscore_zero_when_constant(self):
        pt = PremiumTracker(MonitorConfig())
        res = None
        for i in range(20):
            res = pt.update(i, 103.0, 100.0)
        self.assertFalse(res["abnormal"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
