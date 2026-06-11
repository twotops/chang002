"""Trade-intensity (체결 강도), cross-exchange premium, and trend fusion."""
from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from statistics import median

from .config import MonitorConfig
from .indicators import EMA, RollingWindow
from .types import Side, Trade, Trend


@dataclass
class _WTrade:
    ts: float
    side: Side
    qty: float


class TradeIntensity:
    """체결 강도: time-decayed taker buy/sell pressure.

    Returns a ratio in [-1, 1]:  +1 => buying dominates, -1 => selling dominates.
    Three guards against false signals:
      * exponential decay so a stale burst doesn't linger,
      * each trade is winsorised to `whale_cap_median_mult x` the *median* trade
        size, so a single whale print can't pin the ratio (the earlier
        total-relative cap failed: 20% of a whale-dominated total is still huge),
      * None until enough flow exists to be meaningful.
    """

    def __init__(self, cfg: MonitorConfig):
        self.window = cfg.intensity_window_seconds
        self.half_life = cfg.intensity_half_life_seconds
        self.cap_mult = cfg.whale_cap_median_mult
        self.buf: deque[_WTrade] = deque()

    def _decay(self, dt: float) -> float:
        if self.half_life <= 0:
            return 1.0
        return math.exp(-math.log(2) * dt / self.half_life)

    def update(self, t: Trade) -> None:
        self.buf.append(_WTrade(t.ts, t.side, t.qty))
        cutoff = t.ts - self.window
        while self.buf and self.buf[0].ts < cutoff:
            self.buf.popleft()

    def ratio(self, now: float) -> float | None:
        if not self.buf:
            return None
        med = median([w.qty for w in self.buf]) or 0.0
        cap = self.cap_mult * med if med > 0 else float("inf")
        buy_w = sell_w = 0.0
        for w in self.buf:
            eff = min(w.qty, cap)             # winsorise the whale
            wt = self._decay(now - w.ts) * eff
            if w.side == Side.BUY:
                buy_w += wt
            else:
                sell_w += wt
        denom = buy_w + sell_w
        if denom == 0:
            return None
        return (buy_w - sell_w) / denom


class PremiumTracker:
    """Track price premium of one exchange vs a reference (e.g. Kimchi premium).

    Feed it the FX-normalised price from each venue; it reports the premium and a
    z-score of that premium against its own rolling mean, so a *persistent*
    structural premium doesn't keep firing — only deviations do.
    """

    def __init__(self, cfg: MonitorConfig):
        self.win = RollingWindow(cfg.premium_window_seconds)
        self.zscore_alert = cfg.premium_zscore_alert

    def update(self, ts: float, primary: float, reference: float) -> dict | None:
        if reference == 0:
            return None
        premium_pct = (primary - reference) / reference * 100.0
        self.win.push(ts, premium_pct)
        prices = [s.price for s in self.win.buf]
        if len(prices) < 5:
            return {"premium_pct": premium_pct, "z": 0.0, "abnormal": False}
        mean = sum(prices) / len(prices)
        var = sum((p - mean) ** 2 for p in prices) / len(prices)
        std = math.sqrt(var)
        z = 0.0 if std == 0 else (premium_pct - mean) / std
        return {
            "premium_pct": premium_pct,
            "mean": mean,
            "z": z,
            "abnormal": abs(z) >= self.zscore_alert,
        }


class TrendEngine:
    """Fuse price slope, book imbalance, and 체결 강도 into a directional call."""

    def __init__(self, cfg: MonitorConfig):
        self.cfg = cfg
        self.ema_fast = EMA(cfg.ema_fast)
        self.ema_slow = EMA(cfg.ema_slow)

    def update_price(self, price: float) -> None:
        self.ema_fast.update(price)
        self.ema_slow.update(price)

    def _price_slope_component(self) -> float:
        f, s = self.ema_fast.value, self.ema_slow.value
        if f is None or s is None or s == 0:
            return 0.0
        # Normalise EMA gap to a bounded score via tanh; ~0.5% gap -> ~0.76.
        rel = (f - s) / s
        return math.tanh(rel / 0.005)

    def score(self, imbalance: float | None, intensity: float | None) -> dict:
        c = self.cfg
        comps = {
            "price_slope": self._price_slope_component(),
            "book_imbalance": imbalance if imbalance is not None else 0.0,
            "trade_intensity": intensity if intensity is not None else 0.0,
        }
        weights = {
            "price_slope": c.w_price_slope,
            "book_imbalance": c.w_book_imbalance,
            "trade_intensity": c.w_trade_intensity,
        }
        # Down-weight missing inputs by renormalising over available weight only.
        avail = {k: weights[k] for k, v in comps.items()
                 if not (k != "price_slope" and v == 0.0 and _is_missing(k, imbalance, intensity))}
        wsum = sum(avail.values()) or 1.0
        raw = sum(comps[k] * weights[k] for k in avail) / wsum
        raw = max(-1.0, min(1.0, raw))
        return {"score": raw, "components": comps, "trend": self._classify(raw)}

    def _classify(self, s: float) -> Trend:
        c = self.cfg
        if s >= c.trend_strong:
            return Trend.STRONG_UP
        if s >= c.trend_enter:
            return Trend.UP
        if s <= -c.trend_strong:
            return Trend.STRONG_DOWN
        if s <= -c.trend_enter:
            return Trend.DOWN
        return Trend.NEUTRAL


def _is_missing(key: str, imbalance, intensity) -> bool:
    if key == "book_imbalance":
        return imbalance is None
    if key == "trade_intensity":
        return intensity is None
    return False
