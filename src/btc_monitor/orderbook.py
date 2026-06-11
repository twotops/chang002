"""Order book state + depth imbalance, with sanity checks.

The book is kept as a price->qty map per side so snapshots and incremental
deltas (qty==0 removes a level) both work. We only ever read the top-N levels,
so we sort lazily on read; for the depths used in crypto (top 10-20) this is
cheap and avoids maintaining a heap.
"""
from __future__ import annotations

from dataclasses import dataclass

from .types import BookSnapshot


@dataclass
class BookHealth:
    ok: bool
    reason: str = ""


class OrderBook:
    def __init__(self, depth: int, max_spread_frac: float):
        self.depth = depth
        self.max_spread_frac = max_spread_frac
        self.bids: dict[float, float] = {}
        self.asks: dict[float, float] = {}
        self.ts: float = 0.0

    # --- mutation ---
    def apply_snapshot(self, snap: BookSnapshot) -> None:
        self.bids = {lvl.price: lvl.qty for lvl in snap.bids if lvl.qty > 0}
        self.asks = {lvl.price: lvl.qty for lvl in snap.asks if lvl.qty > 0}
        self.ts = snap.ts

    def apply_delta(self, ts: float, bids=(), asks=()) -> None:
        for price, qty in bids:
            if qty <= 0:
                self.bids.pop(price, None)
            else:
                self.bids[price] = qty
        for price, qty in asks:
            if qty <= 0:
                self.asks.pop(price, None)
            else:
                self.asks[price] = qty
        self.ts = ts

    # --- reads ---
    def best_bid(self) -> float | None:
        return max(self.bids) if self.bids else None

    def best_ask(self) -> float | None:
        return min(self.asks) if self.asks else None

    def mid(self) -> float | None:
        bb, ba = self.best_bid(), self.best_ask()
        if bb is None or ba is None:
            return None
        return (bb + ba) / 2.0

    def spread_frac(self) -> float | None:
        bb, ba = self.best_bid(), self.best_ask()
        m = self.mid()
        if bb is None or ba is None or not m:
            return None
        return (ba - bb) / m

    def health(self) -> BookHealth:
        bb, ba = self.best_bid(), self.best_ask()
        if bb is None or ba is None:
            return BookHealth(False, "empty_side")
        if bb >= ba:
            return BookHealth(False, "crossed_book")
        sf = self.spread_frac()
        if sf is not None and sf > self.max_spread_frac:
            return BookHealth(False, f"wide_spread:{sf:.4f}")
        return BookHealth(True)

    def imbalance(self) -> float | None:
        """Top-N depth imbalance in [-1, 1].

        +1 => all resting size on the bid (buy-side pressure), -1 => ask-heavy.
        """
        if not self.bids or not self.asks:
            return None
        top_bids = sorted(self.bids, reverse=True)[: self.depth]
        top_asks = sorted(self.asks)[: self.depth]
        bid_vol = sum(self.bids[p] for p in top_bids)
        ask_vol = sum(self.asks[p] for p in top_asks)
        denom = bid_vol + ask_vol
        if denom == 0:
            return None
        return (bid_vol - ask_vol) / denom
