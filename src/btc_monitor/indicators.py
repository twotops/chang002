"""Incremental, O(1)-amortised indicators (pure Python, no numpy).

Everything here is designed to be *streaming*: state updates per tick instead of
recomputing over a buffer, which is what keeps the loop from lagging under load.
"""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass


class EMA:
    """Exponential moving average updated one sample at a time."""

    def __init__(self, period: int):
        if period < 1:
            raise ValueError("period must be >= 1")
        self.alpha = 2.0 / (period + 1.0)
        self.value: float | None = None

    def update(self, x: float) -> float:
        if self.value is None:
            self.value = x
        else:
            self.value += self.alpha * (x - self.value)
        return self.value


@dataclass
class Candle:
    start: float
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


class CandleAggregator:
    """Aggregate raw trades into fixed-width candles, emitting closed candles."""

    def __init__(self, candle_seconds: float):
        self.w = candle_seconds
        self.cur: Candle | None = None

    def _bucket(self, ts: float) -> float:
        return math.floor(ts / self.w) * self.w

    def update(self, ts: float, price: float, qty: float) -> Candle | None:
        b = self._bucket(ts)
        closed: Candle | None = None
        if self.cur is None:
            self.cur = Candle(b, price, price, price, price, qty)
        elif b > self.cur.start:
            closed = self.cur
            self.cur = Candle(b, price, price, price, price, qty)
        else:
            c = self.cur
            c.high = max(c.high, price)
            c.low = min(c.low, price)
            c.close = price
            c.volume += qty
        return closed


class ATR:
    """Wilder's ATR over closed candles."""

    def __init__(self, period: int):
        self.period = period
        self._prev_close: float | None = None
        self._trs: deque[float] = deque(maxlen=period)
        self.value: float | None = None

    def update(self, candle: Candle) -> float | None:
        if self._prev_close is None:
            tr = candle.high - candle.low
        else:
            tr = max(
                candle.high - candle.low,
                abs(candle.high - self._prev_close),
                abs(candle.low - self._prev_close),
            )
        self._prev_close = candle.close
        if self.value is None:
            self._trs.append(tr)
            if len(self._trs) == self.period:
                self.value = sum(self._trs) / self.period
        else:
            # Wilder smoothing
            self.value = (self.value * (self.period - 1) + tr) / self.period
        return self.value


@dataclass
class _Sample:
    ts: float
    price: float


class RollingWindow:
    """Time-bounded price buffer with O(1)-amortised windowed % change AND swing.

    The naive `max(prices)/min(prices)` swing was O(window) *per tick* and was the
    real lag source under burst load. Here two monotonic deques maintain the
    running window-high and window-low incrementally, so `extent_pct()` is O(1).
    """

    def __init__(self, window_seconds: float):
        self.window = window_seconds
        self.buf: deque[_Sample] = deque()
        self._maxq: deque[_Sample] = deque()  # decreasing prices -> front is max
        self._minq: deque[_Sample] = deque()  # increasing prices -> front is min

    def push(self, ts: float, price: float) -> None:
        s = _Sample(ts, price)
        self.buf.append(s)
        while self._maxq and self._maxq[-1].price <= price:
            self._maxq.pop()
        self._maxq.append(s)
        while self._minq and self._minq[-1].price >= price:
            self._minq.pop()
        self._minq.append(s)
        cutoff = ts - self.window
        while self.buf and self.buf[0].ts < cutoff:
            old = self.buf.popleft()
            if self._maxq and self._maxq[0] is old:
                self._maxq.popleft()
            if self._minq and self._minq[0] is old:
                self._minq.popleft()

    def pct_change(self) -> float | None:
        """Signed % change from the oldest in-window sample to the newest."""
        if len(self.buf) < 2:
            return None
        first = self.buf[0].price
        last = self.buf[-1].price
        if first == 0:
            return None
        return (last - first) / first * 100.0

    def extent_pct(self) -> float | None:
        """Max peak-to-trough swing in the window as % of the window open.

        Captures flash moves that round-trip (down then back up) which a simple
        endpoint pct_change would miss. O(1) via the monotonic deques.
        """
        if len(self.buf) < 2:
            return None
        base = self.buf[0].price
        if base == 0:
            return None
        hi = self._maxq[0].price
        lo = self._minq[0].price
        return (hi - lo) / base * 100.0
