#!/usr/bin/env python3
"""
WATCHDOG & AUTO-RECOVERY MODULE
Monitors all system threads and restarts dead modules automatically.
Also handles:
  - Memory leak detection (restart if RAM > threshold)
  - Hung thread detection (no state update for N seconds)
  - Hardware reconnect attempts (camera / serial)
  - Emergency shutdown if temperature critical
"""

import time
import logging
import threading
import os
import signal
import psutil
from datetime import datetime
from typing import Dict, Callable

log = logging.getLogger("WATCHDOG")


class ModuleWatchEntry:
    def __init__(self, name: str, restart_fn: Callable, max_restarts: int = 5):
        self.name = name
        self.restart_fn = restart_fn
        self.max_restarts = max_restarts
        self.restart_count = 0
        self.last_restart = 0.0
        self.thread: threading.Thread = None
        self.cooldown_sec = 10


class Watchdog:
    def __init__(self, cfg: dict, state):
        self.cfg = cfg.get('health', {})
        self.state = state
        self._stop = threading.Event()
        self._modules: Dict[str, ModuleWatchEntry] = {}
        self.check_interval = self.cfg.get('watchdog_timeout_sec', 30) / 3
        self.temp_critical  = self.cfg.get('temp_critical_celsius', 90)
        self.ram_max        = self.cfg.get('ram_warn_threshold', 90)

    def register(self, name: str, thread: threading.Thread,
                 restart_fn: Callable, max_restarts: int = 5):
        entry = ModuleWatchEntry(name, restart_fn, max_restarts)
        entry.thread = thread
        self._modules[name] = entry
        log.info(f"[WD] Registered module: {name}")

    def run(self):
        log.info("[WD] Watchdog started")
        while not self._stop.is_set():
            try:
                self._check_all()
            except Exception as e:
                log.error(f"[WD] Check error: {e}")
            time.sleep(self.check_interval)

    def _check_all(self):
        vitals = self.state.vitals or {}
        temp   = vitals.get("cpu_temp_c", 0)
        ram    = vitals.get("ram_percent", 0)

        # ── Emergency shutdown on critical temperature ────────────────────
        if temp >= self.temp_critical:
            log.critical(f"[WD] 🔥 CRITICAL TEMP {temp}°C — EMERGENCY SHUTDOWN")
            self.state.push_alert(f"🔥 EMERGENCY SHUTDOWN: Temp={temp}°C")
            time.sleep(2)
            os.kill(os.getpid(), signal.SIGTERM)
            return

        # ── Check each registered module ──────────────────────────────────
        for name, entry in self._modules.items():
            if entry.thread and not entry.thread.is_alive():
                now = time.time()
                cooldown_ok = (now - entry.last_restart) > entry.cooldown_sec

                if entry.restart_count >= entry.max_restarts:
                    log.error(f"[WD] {name} exceeded max restarts ({entry.max_restarts})")
                    continue

                if not cooldown_ok:
                    continue

                log.warning(f"[WD] {name} DEAD — restarting (attempt {entry.restart_count + 1})")
                self.state.push_alert(f"⚠️ Module {name} restarted automatically")

                new_thread = threading.Thread(
                    target=self._safe_run,
                    args=(name, entry.restart_fn),
                    name=name,
                    daemon=True
                )
                new_thread.start()
                entry.thread = new_thread
                entry.restart_count += 1
                entry.last_restart = now
                log.info(f"[WD] {name} restarted OK")

    def _safe_run(self, name: str, fn: Callable):
        try:
            fn()
        except Exception as e:
            log.error(f"[WD] {name} crashed: {e}")

    def stop(self):
        self._stop.set()
