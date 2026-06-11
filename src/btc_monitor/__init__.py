"""BTC real-time monitoring loop — volatility alerts + order-book trend fusion."""
from .alerts import AlertHub, console_sink, jsonl_sink
from .config import MonitorConfig
from .monitor import Monitor, MonitorState
from .types import Alert, BookLevel, BookSnapshot, Side, Trade, Trend

__all__ = [
    "Monitor", "MonitorState", "MonitorConfig", "AlertHub",
    "console_sink", "jsonl_sink",
    "Alert", "Trade", "BookSnapshot", "BookLevel", "Side", "Trend",
]
