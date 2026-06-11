"""Entry point for the BTC monitoring loop.

Demo (offline, no deps):
    python scripts/run.py --demo

Live (Binance BTC/USDT, needs `pip install websockets`):
    python scripts/run.py --live

Live with a second exchange for premium tracking is left as an adapter exercise;
plug any FX-normalised reference price into Monitor.on_reference_price().
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from btc_monitor import AlertHub, Monitor, MonitorConfig  # noqa: E402
from btc_monitor.alerts import console_sink, jsonl_sink  # noqa: E402
from btc_monitor.feed import SimulatedFeed, binance_feed  # noqa: E402


def build_monitor() -> Monitor:
    cfg = MonitorConfig()
    hub = AlertHub(cfg.alert_cooldown_seconds,
                   sinks=[console_sink, jsonl_sink("alerts.jsonl")])
    return Monitor(cfg, hub)


def run_demo(n: int = 4000, inject_crash: bool = True):
    """Replay a synthetic stream, optionally splicing in a flash crash."""
    m = build_monitor()
    feed = SimulatedFeed()
    print(f"[demo] streaming {n} synthetic events "
          f"(flash crash @ ~{int(n*0.6)})...")
    for i, (trade, snap) in enumerate(feed.stream(n)):
        if inject_crash and int(n * 0.6) <= i < int(n * 0.6) + 40:
            # sustained -0.1%/tick drop = ~4% flash crash
            feed.price *= (1 - 0.001)
            trade = trade.__class__(trade.ts, round(feed.price, 2),
                                    trade.qty * 3, trade.side)
            snap = feed._book(trade.ts, skew=-0.6)
        m.on_book(snap)
        m.on_trade(trade)
    s = m.state
    print(f"[demo] done. accepted={s.accepted_ticks} rejected={s.rejected_ticks} "
          f"alerts={len(m.hub.history)} last_trend={s.last_trend.value} "
          f"score={s.last_score:+.2f}")


def run_live():
    import asyncio

    async def _main():
        m = build_monitor()
        print("[live] connecting to Binance btcusdt trade+depth...")
        async for kind, payload in binance_feed("btcusdt"):
            if kind == "trade":
                m.on_trade(payload)
            else:
                m.on_book(payload)

    asyncio.run(_main())


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--demo", action="store_true", help="offline synthetic run")
    g.add_argument("--live", action="store_true", help="live Binance feed")
    ap.add_argument("-n", type=int, default=4000, help="demo event count")
    args = ap.parse_args()
    if args.live:
        run_live()
    else:
        run_demo(args.n)


if __name__ == "__main__":
    main()
