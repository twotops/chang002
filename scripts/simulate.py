"""Step 2+3 harness: inject extreme market scenarios and verify the monitor
neither lags nor emits false signals.

Run:  python scripts/simulate.py
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from btc_monitor import (  # noqa: E402
    Alert, AlertHub, BookLevel, BookSnapshot, Monitor, MonitorConfig, Side, Trade,
)


def _silent_hub(cfg):
    captured: list[Alert] = []
    hub = AlertHub(cfg.alert_cooldown_seconds, sinks=[captured.append])
    return hub, captured


def _book(ts, mid, skew=0.0, qty=2.0):
    bids, asks = [], []
    for i in range(10):
        bids.append(BookLevel(round(mid * (1 - 0.0001 * (i + 1)), 2), qty * (1 + max(0, skew))))
        asks.append(BookLevel(round(mid * (1 + 0.0001 * (i + 1)), 2), qty * (1 + max(0, -skew))))
    return BookSnapshot(ts, tuple(bids), tuple(asks))


def kinds(alerts):
    out = {}
    for a in alerts:
        out.setdefault(a.kind, 0)
        out[a.kind] += 1
    return out


# --------------------------------------------------------------------------- #
def scenario_baseline():
    """Calm market: must NOT raise a volatility alert (false-positive check)."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    price = 68000.0
    import random
    rng = random.Random(1)
    for _ in range(2000):
        ts += 0.25
        price *= (1 + rng.gauss(0, 0.0002))  # gentle
        m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, round(price, 2),
                         0.1, Side.BUY if rng.random() > 0.5 else Side.SELL))
    vol = [a for a in cap if a.kind == "volatility"]
    return "baseline_calm", {"volatility_alerts": len(vol)}, len(vol) == 0


def scenario_single_glitch_tick():
    """One non-economic print ($1) must be rejected, NOT trigger an alert."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    price = 68000.0
    for i in range(60):
        ts += 0.25
        m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, price, 0.1, Side.BUY))
    # inject a single glitch
    ts += 0.25
    m.on_trade(Trade(ts, 1.0, 0.1, Side.SELL))  # absurd print
    # continue normal
    for i in range(20):
        ts += 0.25
        m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, price, 0.1, Side.BUY))
    vol = [a for a in cap if a.kind == "volatility"]
    ok = len(vol) == 0 and m.state.rejected_ticks >= 1
    return "single_glitch_tick", {"volatility_alerts": len(vol),
                                   "rejected": m.state.rejected_ticks}, ok


def scenario_flash_crash():
    """A *real, sustained* 4% drop over ~10s MUST trigger a critical alert."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    price = 68000.0
    for _ in range(120):  # warm up window
        ts += 0.25
        m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, price, 0.1, Side.SELL))
    # sustained crash: -4% across 40 ticks (gradual enough to pass jump guard)
    for _ in range(40):
        ts += 0.25
        price *= (1 - 0.001)
        m.on_book(_book(ts, price, skew=-0.5))
        m.on_trade(Trade(ts, round(price, 2), 0.3, Side.SELL))
    vol = [a for a in cap if a.kind == "volatility"]
    crit = [a for a in vol if a.severity == "critical"]
    return "flash_crash_real", {"volatility_alerts": len(vol),
                                "critical": len(crit)}, len(vol) >= 1 and len(crit) >= 1


def scenario_volume_surge_whale():
    """A single whale print must NOT flip the trend by itself (cap check)."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    price = 68000.0
    # balanced flow first
    for i in range(80):
        ts += 0.25
        m.on_book(_book(ts, price, skew=0.0))
        m.on_trade(Trade(ts, price, 0.1, Side.BUY if i % 2 else Side.SELL))
    inten_before = m.intensity.ratio(ts)
    # one giant buy print (100 BTC) vs the ~0.1 BTC norm
    ts += 0.25
    m.on_trade(Trade(ts, price, 100.0, Side.BUY))
    inten_after = m.intensity.ratio(ts)
    # capped intensity should stay well short of +1 saturation
    ok = inten_after is not None and inten_after < 0.6
    return "volume_surge_whale", {"intensity_before": round(inten_before or 0, 3),
                                  "intensity_after": round(inten_after or 0, 3)}, ok


def scenario_feed_gap():
    """Feed goes silent -> watchdog must enter SAFE mode + emit feed alert,
    and trend signals must be suppressed."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    price = 68000.0
    for i in range(80):
        ts += 0.25
        m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, price, 0.1, Side.BUY))
    # silence for 10s, then watchdog fires
    ts += 10.0
    alerts = m.watchdog(ts)
    feed_alerts = [a for a in alerts if a.kind == "feed"]
    ok = m.state.safe_mode and len(feed_alerts) == 1
    # while safe, a trend call must not be produced
    trend_after = m._update_trend(ts)
    ok = ok and len(trend_after) == 0
    return "feed_gap_safe_mode", {"safe_mode": m.state.safe_mode,
                                  "feed_alerts": len(feed_alerts)}, ok


def scenario_premium_anomaly():
    """Persistent premium = no alert; sudden divergence = alert (z-score)."""
    cfg = MonitorConfig()
    hub, cap = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    ts = 1000.0
    base = 68000.0
    # steady ~3% kimchi-style premium: should NOT alert
    for _ in range(50):
        ts += 5.0
        m.on_reference_price(ts, base * 1.03, base)
    persistent_alerts = len([a for a in cap if a.kind == "premium"])
    # sudden jump to 8%: should alert
    ts += 5.0
    m.on_reference_price(ts, base * 1.08, base)
    spike_alerts = len([a for a in cap if a.kind == "premium"])
    ok = persistent_alerts == 0 and spike_alerts >= 1
    return "premium_anomaly", {"persistent_alerts": persistent_alerts,
                               "after_spike": spike_alerts}, ok


def scenario_lag_throughput():
    """Throughput check: process 200k events; must stay well under real-time."""
    cfg = MonitorConfig()
    hub, _ = _silent_hub(cfg)
    m = Monitor(cfg, hub)
    n = 200_000
    ts = 1000.0
    price = 68000.0
    import random
    rng = random.Random(3)
    t0 = time.perf_counter()
    for i in range(n):
        ts += 0.05
        price *= (1 + rng.gauss(0, 0.0002))
        if i % 5 == 0:
            m.on_book(_book(ts, price))
        m.on_trade(Trade(ts, round(price, 2), 0.1,
                         Side.BUY if rng.random() > 0.5 else Side.SELL))
    dt = time.perf_counter() - t0
    rate = n / dt
    # Must comfortably beat real exchange burst rates (~hundreds–low-thousands
    # msg/s) while dropping ZERO ticks. Headroom target: >15k events/s.
    ok = rate > 15_000 and m.state.rejected_ticks == 0
    return "lag_throughput", {"events": n, "seconds": round(dt, 3),
                              "events_per_sec": int(rate),
                              "rejected": m.state.rejected_ticks}, ok


SCENARIOS = [
    scenario_baseline,
    scenario_single_glitch_tick,
    scenario_flash_crash,
    scenario_volume_surge_whale,
    scenario_feed_gap,
    scenario_premium_anomaly,
    scenario_lag_throughput,
]


def main():
    print("=" * 68)
    print("BTC Monitor — Step 2/3 scenario verification")
    print("=" * 68)
    passed = 0
    for fn in SCENARIOS:
        name, metrics, ok = fn()
        passed += ok
        status = "PASS" if ok else "FAIL"
        print(f"[{status}] {name:24s} {metrics}")
    print("-" * 68)
    print(f"{passed}/{len(SCENARIOS)} scenarios passed")
    return 0 if passed == len(SCENARIOS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
