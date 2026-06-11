"""The monitoring core: ingest events, apply risk filters, emit signals.

Design notes (why it doesn't lag and doesn't cry wolf):
  * All ingestion is O(1) amortised — no per-event recompute over buffers.
  * Bad *data* is rejected at the door (outlier + max-jump guard) so a single
    glitch print can never enter the windows that drive alerts.
  * Transient *moves* require `confirm_ticks` consecutive breaches before an
    alert, so a 1-tick spike that immediately reverts is ignored.
  * A staleness watchdog drops the system into SAFE mode: directional/trend
    calls are suppressed when data is stale or the book is unhealthy, because a
    trade signal on stale data is worse than no signal.
"""
from __future__ import annotations

from dataclasses import dataclass

from .alerts import AlertHub
from .config import MonitorConfig
from .indicators import ATR, CandleAggregator, RollingWindow
from .orderbook import OrderBook
from .signals import PremiumTracker, TradeIntensity, TrendEngine
from .types import Alert, BookSnapshot, Trade, Trend


@dataclass
class MonitorState:
    last_good_price: float | None = None
    last_event_ts: float = 0.0
    safe_mode: bool = True
    safe_reason: str = "warming_up"
    rejected_ticks: int = 0
    accepted_ticks: int = 0
    consec_rejects: int = 0
    breach_streak: int = 0
    last_trend_eval_ts: float = 0.0
    last_trend: Trend = Trend.NEUTRAL
    last_score: float = 0.0


class Monitor:
    def __init__(self, cfg: MonitorConfig | None = None, hub: AlertHub | None = None):
        self.cfg = cfg or MonitorConfig()
        self.hub = hub or AlertHub(self.cfg.alert_cooldown_seconds)
        self.window = RollingWindow(self.cfg.window_seconds)
        self.candles = CandleAggregator(self.cfg.candle_seconds)
        self.atr = ATR(self.cfg.atr_period)
        self.book = OrderBook(self.cfg.book_depth, self.cfg.max_spread_frac)
        self.intensity = TradeIntensity(self.cfg)
        self.trend = TrendEngine(self.cfg)
        self.premium = PremiumTracker(self.cfg)
        self.state = MonitorState()

    # ------------------------------------------------------------------ guards
    def _accept_tick(self, price: float) -> tuple[bool, str]:
        """Reject non-economic prints before they pollute any window.

        Primary reference is the order-book mid: a real flash crash drags the
        book down with it (price stays near mid -> accepted), while a glitch
        print diverges from a still-healthy book (-> rejected). Falls back to the
        last good price when the book is unavailable. A run of rejects forces a
        resync so a sustained fast move can never blind the monitor.
        """
        if price <= 0:
            return False, "non_positive"
        mid = self.book.mid() if self.book.health().ok else None
        lg = self.state.last_good_price
        if mid is None and lg is None:
            return True, ""  # cold start: nothing to validate against yet
        within_book = mid is not None and abs(price - mid) / mid <= self.cfg.max_rel_jump
        within_last = lg is not None and lg > 0 and abs(price - lg) / lg <= self.cfg.max_rel_jump
        if within_book or within_last:
            self.state.consec_rejects = 0
            return True, ""
        self.state.consec_rejects += 1
        if self.state.consec_rejects >= self.cfg.max_consec_rejects:
            self.state.consec_rejects = 0
            return True, ""  # resync — treat sustained divergence as real
        return False, "diverges_from_refs"

    # ------------------------------------------------------------------ ingest
    def on_trade(self, t: Trade) -> list[Alert]:
        alerts: list[Alert] = []
        ok, reason = self._accept_tick(t.price)
        if not ok:
            self.state.rejected_ticks += 1
            return alerts
        self.state.accepted_ticks += 1
        self.state.last_good_price = t.price
        self.state.last_event_ts = t.ts

        self.window.push(t.ts, t.price)
        self.trend.update_price(t.price)
        self.intensity.update(t)
        closed = self.candles.update(t.ts, t.price, t.qty)
        if closed is not None:
            self.atr.update(closed)

        self._refresh_safe_mode(t.ts)
        alerts += self._check_volatility(t.ts)
        alerts += self._update_trend(t.ts)
        for a in alerts:
            self.hub.emit(a)
        return alerts

    def on_book(self, snap: BookSnapshot) -> None:
        self.book.apply_snapshot(snap)
        self.state.last_event_ts = max(self.state.last_event_ts, snap.ts)
        self._refresh_safe_mode(snap.ts)

    def on_reference_price(self, ts: float, primary: float, reference: float) -> list[Alert]:
        res = self.premium.update(ts, primary, reference)
        alerts: list[Alert] = []
        if res and res.get("abnormal"):
            a = Alert(ts, "premium", "warning",
                      f"Premium anomaly {res['premium_pct']:.2f}% (z={res['z']:.1f})",
                      data=res)
            if self.hub.emit(a):
                alerts.append(a)
        return alerts

    # -------------------------------------------------------------- watchdog
    def watchdog(self, now: float) -> list[Alert]:
        """Call on a timer even when no data arrives, to catch feed gaps."""
        alerts: list[Alert] = []
        gap = now - self.state.last_event_ts if self.state.last_event_ts else 0.0
        if self.state.last_event_ts and gap > self.cfg.staleness_timeout_seconds:
            if not self.state.safe_mode:
                self.state.safe_mode = True
                self.state.safe_reason = f"stale_feed:{gap:.1f}s"
            a = Alert(now, "feed", "critical",
                      f"Feed stale for {gap:.1f}s — SAFE mode, signals suppressed")
            if self.hub.emit(a):
                alerts.append(a)
        return alerts

    # ------------------------------------------------------------- internals
    def _refresh_safe_mode(self, ts: float):
        gap = ts - self.state.last_event_ts if self.state.last_event_ts else 0.0
        health = self.book.health()
        if gap > self.cfg.staleness_timeout_seconds:
            self.state.safe_mode, self.state.safe_reason = True, f"stale:{gap:.1f}s"
        elif not health.ok:
            self.state.safe_mode, self.state.safe_reason = True, f"book:{health.reason}"
        elif self.state.accepted_ticks < 2:
            self.state.safe_mode, self.state.safe_reason = True, "warming_up"
        else:
            self.state.safe_mode, self.state.safe_reason = False, ""

    def _check_volatility(self, ts: float) -> list[Alert]:
        pct = self.window.pct_change()
        extent = self.window.extent_pct()
        if pct is None:
            return []
        worst = max(abs(pct), extent or 0.0)
        if worst >= self.cfg.pct_threshold:
            self.state.breach_streak += 1
        else:
            self.state.breach_streak = 0
            return []
        if self.state.breach_streak < self.cfg.confirm_ticks:
            return []  # not yet confirmed — guards against transient spike

        atr = self.atr.value
        abnormal = ""
        if atr and self.state.last_good_price:
            atr_pct = atr / self.state.last_good_price * 100.0
            if atr_pct and worst > self.cfg.atr_spike_mult * atr_pct:
                abnormal = " [flash/abnormal vs ATR]"
        # Fallback for the cold-start window before ATR has 14 closed candles:
        # an outsized move is critical on magnitude alone.
        if not abnormal and worst >= self.cfg.flash_critical_mult * self.cfg.pct_threshold:
            abnormal = " [flash/abnormal: magnitude]"
        direction = "▲" if (pct or 0) >= 0 else "▼"
        sev = "critical" if abnormal else "warning"
        return [Alert(ts, "volatility", sev,
                      f"{direction} {pct:+.2f}% over {self.cfg.window_seconds/60:.0f}m "
                      f"(swing {extent:.2f}%){abnormal}",
                      data={"pct": pct, "extent": extent, "atr": atr})]

    def _update_trend(self, ts: float) -> list[Alert]:
        if self.state.safe_mode:
            return []  # never make a directional call on degraded data
        # Throttle: the intensity ratio is O(window); recomputing it on every
        # trade is wasteful and unrealistic. Re-evaluate at a fixed cadence.
        if (self.state.last_trend_eval_ts
                and ts - self.state.last_trend_eval_ts < self.cfg.trend_eval_interval_seconds):
            return []
        self.state.last_trend_eval_ts = ts
        imb = self.book.imbalance()
        inten = self.intensity.ratio(ts)
        res = self.trend.score(imb, inten)
        self.state.last_score = res["score"]
        new = res["trend"]
        alerts: list[Alert] = []
        if new != self.state.last_trend and new != Trend.NEUTRAL:
            alerts.append(Alert(ts, "trend", "info",
                                f"Trend → {new.value} (score {res['score']:+.2f}, "
                                f"imb={imb if imb is None else round(imb,2)}, "
                                f"강도={inten if inten is None else round(inten,2)})",
                                data=res))
        self.state.last_trend = new
        return alerts
