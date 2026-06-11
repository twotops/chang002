"""Configuration for the BTC monitoring loop.

All tunables live here so the simulation harness and the live runner share a
single source of truth. Defaults are deliberately conservative: the system
favours *suppressing* a signal over emitting a false one.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class MonitorConfig:
    # --- Volatility alert (the core ask: "5분간 1.5% 이상 급변동 시 알림") ---
    window_seconds: float = 300.0          # 5-minute rolling window
    pct_threshold: float = 1.5             # |Δ%| over the window that triggers an alert
    confirm_ticks: int = 3                 # consecutive confirming reads required (anti-spike)
    alert_cooldown_seconds: float = 60.0   # min gap between alerts of the same kind

    # --- Candle / ATR ---
    candle_seconds: float = 60.0           # aggregate ticks into 1-minute candles
    atr_period: int = 14                   # ATR over this many candles
    atr_spike_mult: float = 3.0            # a move > atr_spike_mult * ATR is "abnormal"

    # --- Moving averages (trend backbone) ---
    ema_fast: int = 12
    ema_slow: int = 26

    # --- Order book / 체결 강도 (trade intensity) ---
    book_depth: int = 10                   # top-N levels used for imbalance
    intensity_window_seconds: float = 60.0 # window for taker buy/sell pressure
    intensity_half_life_seconds: float = 20.0  # exp decay so old trades fade
    whale_cap_median_mult: float = 8.0     # cap a single trade to N x median trade size
    imbalance_strong: float = 0.20         # |imbalance| above this = strong book skew

    # --- Robustness / risk filters ---
    # A trade is validated against the order-book mid (an independent source that
    # moves WITH a real crash but NOT with a lone glitch print). MAD-on-recent
    # was dropped: it lags a trending price and rejected legitimate fast ticks.
    max_rel_jump: float = 0.05             # max |price - reference| / reference accepted
    max_consec_rejects: int = 5            # after N rejects in a row, resync (never go blind)
    flash_critical_mult: float = 2.0       # move >= mult * pct_threshold => critical even w/o ATR
    staleness_timeout_seconds: float = 5.0 # no data for this long -> SAFE mode
    max_spread_frac: float = 0.01          # spread > 1% of mid -> book considered unreliable

    # --- Cross-exchange premium (프리미엄) ---
    premium_window_seconds: float = 600.0
    premium_zscore_alert: float = 3.0      # deviation from rolling-mean premium

    # --- Trend decision weights (sum need not be 1; we normalise) ---
    w_price_slope: float = 0.45
    w_book_imbalance: float = 0.30
    w_trade_intensity: float = 0.25
    trend_enter: float = 0.35              # |score| above this => directional call
    trend_strong: float = 0.65
    trend_eval_interval_seconds: float = 1.0  # throttle trend recompute (cost + realism)

    symbols: tuple[str, ...] = field(default_factory=lambda: ("BTCUSDT",))
