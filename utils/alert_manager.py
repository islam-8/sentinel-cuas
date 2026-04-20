#!/usr/bin/env python3
"""
ALERT MANAGER MODULE
Unified alerting system — single entry point for all alerts.
Channels: Telegram, Dashboard WebSocket, Log file, Sound (optional)

Alert levels:
  INFO    — Status updates, module events
  WARNING — Signal threshold exceeded, module restart
  DANGER  — Confirmed drone detection, jamming active
  CRITICAL— Temperature/hardware emergency
"""

import time
import logging
import threading
from datetime import datetime
from typing import Optional
from enum import Enum

log = logging.getLogger("ALERTS")


class AlertLevel(Enum):
    INFO     = "INFO"
    WARNING  = "WARNING"
    DANGER   = "DANGER"
    CRITICAL = "CRITICAL"


# Emoji map for Telegram
EMOJI = {
    AlertLevel.INFO:     "ℹ️",
    AlertLevel.WARNING:  "⚠️",
    AlertLevel.DANGER:   "🚨",
    AlertLevel.CRITICAL: "🔥",
}

# Cooldown per alert type (seconds) — prevents flooding
COOLDOWN = {
    AlertLevel.INFO:     30,
    AlertLevel.WARNING:  15,
    AlertLevel.DANGER:   5,
    AlertLevel.CRITICAL: 2,
}


class Alert:
    def __init__(self, level: AlertLevel, title: str, body: str = "",
                 source: str = "SYSTEM"):
        self.level    = level
        self.title    = title
        self.body     = body
        self.source   = source
        self.ts       = datetime.now().isoformat()
        self.sent_channels = []

    def format_telegram(self) -> str:
        emoji = EMOJI.get(self.level, "")
        lines = [f"{emoji} *{self.level.value}* — {self.title}"]
        if self.body:
            lines.append(self.body)
        lines.append(f"_{self.ts[:19]}_")
        return "\n".join(lines)

    def format_log(self) -> str:
        return f"[{self.level.value}] {self.source} | {self.title} | {self.body}"

    def to_dict(self) -> dict:
        return {
            "level":  self.level.value,
            "title":  self.title,
            "body":   self.body,
            "source": self.source,
            "ts":     self.ts,
        }


class AlertManager:
    """
    Central hub for all system alerts.
    Deduplicates, rate-limits, and routes to all channels.
    """

    def __init__(self, cfg: dict, state):
        self.cfg   = cfg
        self.state = state
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._queue: list[Alert] = []
        self._last_sent: dict[str, float] = {}   # key → last sent time
        self._history: list[Alert] = []           # last 200 alerts

    def run(self):
        log.info("[ALERTS] Alert manager started")
        while not self._stop.is_set():
            self._flush()
            time.sleep(0.5)

    def _flush(self):
        with self._lock:
            pending = list(self._queue)
            self._queue.clear()

        for alert in pending:
            self._dispatch(alert)

    def _dispatch(self, alert: Alert):
        # Rate-limit check
        key = f"{alert.level.value}:{alert.title}"
        now = time.time()
        cooldown = COOLDOWN.get(alert.level, 10)
        if now - self._last_sent.get(key, 0) < cooldown:
            return
        self._last_sent[key] = now

        # Log
        getattr(log, alert.level.value.lower(),
                log.info)(alert.format_log())

        # Push to state (for Dashboard)
        self.state.push_alert(alert.format_telegram())

        # Store in history
        self._history.append(alert)
        if len(self._history) > 200:
            self._history.pop(0)

    def fire(self, level: AlertLevel, title: str, body: str = "",
             source: str = "SYSTEM") -> Alert:
        """Create and queue an alert. Thread-safe."""
        alert = Alert(level, title, body, source)
        with self._lock:
            self._queue.append(alert)
        return alert

    # ── Convenience methods ───────────────────────────────────────────────────
    def info(self, title: str, body: str = "", source: str = "SYSTEM"):
        return self.fire(AlertLevel.INFO, title, body, source)

    def warning(self, title: str, body: str = "", source: str = "SYSTEM"):
        return self.fire(AlertLevel.WARNING, title, body, source)

    def danger(self, title: str, body: str = "", source: str = "SYSTEM"):
        return self.fire(AlertLevel.DANGER, title, body, source)

    def critical(self, title: str, body: str = "", source: str = "SYSTEM"):
        return self.fire(AlertLevel.CRITICAL, title, body, source)

    def drone_detected(self, freq_mhz: float, power_dbm: float,
                       band: str, range_m: Optional[float] = None,
                       source: str = "RF"):
        body_parts = [
            f"Band: {band}",
            f"Freq: {freq_mhz:.1f} MHz",
            f"Power: {power_dbm:.1f} dBm",
        ]
        if range_m:
            body_parts.append(f"Range: ~{range_m:.0f}m")
        return self.fire(
            AlertLevel.DANGER,
            "DRONE DETECTED",
            "\n".join(body_parts),
            source
        )

    def jamming_started(self, freq_mhz: float):
        return self.fire(
            AlertLevel.DANGER,
            "JAMMING ACTIVE",
            f"Target freq: {freq_mhz:.1f} MHz",
            "RF"
        )

    def module_restarted(self, module: str, attempt: int):
        return self.fire(
            AlertLevel.WARNING,
            f"Module {module} restarted",
            f"Attempt {attempt}",
            "WATCHDOG"
        )

    def temp_warning(self, temp_c: float):
        level = AlertLevel.CRITICAL if temp_c >= 90 else AlertLevel.WARNING
        return self.fire(level, f"CPU Temperature: {temp_c}°C",
                         source="HEALTH")

    def get_recent(self, n: int = 20) -> list:
        return [a.to_dict() for a in self._history[-n:]]

    def stop(self):
        self._stop.set()
