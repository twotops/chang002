"""Alert dispatch with per-kind cooldown (anti-spam)."""
from __future__ import annotations

import json
import sys

from .types import Alert


class AlertHub:
    def __init__(self, cooldown_seconds: float, sinks=None):
        self.cooldown = cooldown_seconds
        self._last: dict[str, float] = {}
        self.sinks = sinks or [console_sink]
        self.history: list[Alert] = []

    def emit(self, alert: Alert) -> bool:
        # Cooldown is keyed by (kind, severity) so an escalation — e.g. a
        # warning-level volatility move that worsens into a critical flash crash
        # — is NOT swallowed by the cooldown of the milder alert.
        key = (alert.kind, alert.severity)
        last = self._last.get(key)
        if last is not None and (alert.ts - last) < self.cooldown:
            return False  # suppressed by cooldown
        self._last[key] = alert.ts
        self.history.append(alert)
        for sink in self.sinks:
            try:
                sink(alert)
            except Exception as e:  # a broken sink must not kill the loop
                print(f"[alert-sink-error] {e}", file=sys.stderr)
        return True


def console_sink(alert: Alert) -> None:
    icon = {"info": "ℹ️", "warning": "⚠️", "critical": "🚨"}.get(alert.severity, "•")
    print(f"{icon} [{alert.kind}] {alert.message}")


def jsonl_sink(path: str):
    def _sink(alert: Alert) -> None:
        with open(path, "a") as f:
            f.write(json.dumps({
                "ts": alert.ts, "kind": alert.kind,
                "severity": alert.severity, "message": alert.message,
                "data": alert.data,
            }) + "\n")
    return _sink
