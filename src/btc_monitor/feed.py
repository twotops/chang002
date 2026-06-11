"""Pluggable market-data feeds.

`SimulatedFeed` is deterministic and dependency-free (used by the simulation
harness and tests). `BinanceFeed` is the live adapter; it imports websockets
lazily so the rest of the package runs without it installed.
"""
from __future__ import annotations

import random
from collections.abc import Iterator

from .types import BookLevel, BookSnapshot, Side, Trade


class SimulatedFeed:
    """Generate a deterministic random-walk trade + book stream.

    Scenario injection (flash crash, premium, volume surge, feed gap) is done by
    the harness wrapping this generator — see scripts/simulate.py.
    """

    def __init__(self, start_price: float = 68000.0, seed: int = 7,
                 vol: float = 0.0006, tick_dt: float = 0.25):
        self.price = start_price
        self.rng = random.Random(seed)
        self.vol = vol
        self.tick_dt = tick_dt
        self.t = 0.0

    def _book(self, ts: float, qty_scale: float = 1.0,
              skew: float = 0.0) -> BookSnapshot:
        bids, asks = [], []
        for i in range(10):
            bp = self.price * (1 - 0.0001 * (i + 1))
            ap = self.price * (1 + 0.0001 * (i + 1))
            bq = (1.0 + self.rng.random()) * qty_scale * (1 + max(0.0, skew))
            aq = (1.0 + self.rng.random()) * qty_scale * (1 + max(0.0, -skew))
            bids.append(BookLevel(round(bp, 2), round(bq, 4)))
            asks.append(BookLevel(round(ap, 2), round(aq, 4)))
        return BookSnapshot(ts, tuple(bids), tuple(asks))

    def step(self) -> tuple[Trade, BookSnapshot]:
        self.t += self.tick_dt
        self.price *= (1 + self.rng.gauss(0, self.vol))
        side = Side.BUY if self.rng.random() > 0.5 else Side.SELL
        qty = round(0.05 + self.rng.random() * 0.3, 4)
        trade = Trade(self.t, round(self.price, 2), qty, side)
        return trade, self._book(self.t)

    def stream(self, n: int) -> Iterator[tuple[Trade, BookSnapshot]]:
        for _ in range(n):
            yield self.step()


def binance_feed(symbol: str = "btcusdt"):
    """Live adapter (async generator). Requires `websockets` + `aiohttp`.

    Yields ("trade", Trade) and ("book", BookSnapshot) tuples. Kept minimal;
    production use should add the REST snapshot + depth-update sequencing per
    Binance's order-book maintenance guide.
    """
    import asyncio  # noqa: F401  (documents async context)

    async def _gen():
        try:
            import json

            import websockets
        except ImportError as e:  # pragma: no cover
            raise RuntimeError(
                "Live feed needs `pip install websockets`. "
                "Use SimulatedFeed for offline runs."
            ) from e

        url = (f"wss://stream.binance.com:9443/stream?streams="
               f"{symbol}@trade/{symbol}@depth10@100ms")
        async for ws in websockets.connect(url, ping_interval=15):
            try:
                async for raw in ws:
                    msg = json.loads(raw)
                    stream = msg.get("stream", "")
                    d = msg.get("data", {})
                    if stream.endswith("@trade"):
                        ts = d["T"] / 1000.0
                        side = Side.SELL if d["m"] else Side.BUY  # m=buyer is maker
                        yield "trade", Trade(ts, float(d["p"]), float(d["q"]), side)
                    elif "@depth" in stream:
                        ts = d.get("E", 0) / 1000.0
                        bids = tuple(BookLevel(float(p), float(q)) for p, q in d["bids"])
                        asks = tuple(BookLevel(float(p), float(q)) for p, q in d["asks"])
                        yield "book", BookSnapshot(ts, bids, asks)
            except Exception:
                continue  # reconnect on drop

    return _gen()
