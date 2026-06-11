"""Lightweight event/value types shared across modules (stdlib only)."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Side(str, Enum):
    BUY = "buy"     # taker bought (aggressor lifted the ask)
    SELL = "sell"   # taker sold (aggressor hit the bid)


class Trend(str, Enum):
    STRONG_UP = "strong_up"
    UP = "up"
    NEUTRAL = "neutral"
    DOWN = "down"
    STRONG_DOWN = "strong_down"


@dataclass(frozen=True)
class Trade:
    ts: float          # epoch seconds
    price: float
    qty: float
    side: Side
    exchange: str = "primary"


@dataclass(frozen=True)
class BookLevel:
    price: float
    qty: float


@dataclass(frozen=True)
class BookSnapshot:
    ts: float
    bids: tuple[BookLevel, ...]   # sorted high -> low
    asks: tuple[BookLevel, ...]   # sorted low -> high
    exchange: str = "primary"


@dataclass(frozen=True)
class Alert:
    ts: float
    kind: str          # "volatility" | "premium" | "feed" | "trend"
    severity: str      # "info" | "warning" | "critical"
    message: str
    data: dict = field(default_factory=dict)
