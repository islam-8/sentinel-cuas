#!/usr/bin/env python3
"""
╔══════════════════════════════════════════════════════════════════════════════╗
║           C-UAS SENTINEL v2.0 — Counter-UAS Detection & Neutralization      ║
║        Horus University | ECE Dept | Graduation Project 2025-2026           ║
║              Author: Islam Ismail | Team Leader | ID: 1211108               ║
║    Supervisors: Prof. Dr. Amr Hussein | Assoc. Prof. Dr. Mervat Elseddek    ║
╚══════════════════════════════════════════════════════════════════════════════╝

MODULE MAP:
  system_health.py      → CPU/RAM/Temp watchdog
  alert_manager.py      → Unified alerts (Telegram + Dashboard + Log)
  rf_monitor.py         → HTOOL-SA 6G spectrum scan (2.4 / 5.8 GHz) + jamming
  camera_tracker.py     → Hikvision PTZ + YOLOv8-nano + CSRT tracker
  motor_controller.py   → Stepper motors 360° pan/tilt
  stream_recorder.py    → Auto-record clips + snapshots on detection
  telegram_bot.py       → Remote control + real-time alerts
  dashboard.py          → Military live UI (Flask + WebSocket)
  data_logger.py        → CSV / JSON / SQLite event logging
  watchdog_recovery.py  → Auto-restart dead modules
  cli_interface.py      → Local terminal control

FAULT TOLERANCE:
  Every module in its own daemon thread.
  Import failure → logged + skipped → system continues on remaining modules.
  watchdog_recovery.py  → auto-restarts crashed threads.
  systemd c_uas.service → auto-restarts process on any crash.
"""

import sys
import os
import time
import signal
import logging
import threading
import yaml
from pathlib import Path
from datetime import datetime

# ─── Logging Setup ────────────────────────────────────────────────────────────
LOG_DIR = Path("logs")
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(
            LOG_DIR / f"c_uas_{datetime.now().strftime('%Y%m%d_%H%M%S')}.log"
        )
    ]
)
log = logging.getLogger("MAIN")


# ─── Config Loader ────────────────────────────────────────────────────────────
def load_config() -> dict:
    # Search order: script dir, /sentinel-cuas, /sentinel-cuas/core
    search = [
        Path(__file__).parent / "config.yaml",
        Path("/sentinel-cuas/config.yaml"),
        Path("/sentinel-cuas/core/config.yaml"),
        Path("config.yaml"),
    ]
    for cfg_path in search:
        if cfg_path.exists():
            log.info(f"[MAIN] Config found: {cfg_path}")
            with open(cfg_path) as f:
                return yaml.safe_load(f)
    log.critical("config.yaml not found in any search path!")
    log.critical(f"Searched: {[str(p) for p in search]}")
    sys.exit(1)


# ─── Shared State Bus ─────────────────────────────────────────────────────────
class SystemState:
    """Thread-safe shared memory for all modules."""

    def __init__(self):
        self._lock           = threading.Lock()
        self.rf_detections   = []
        self.active_target   = None
        self.camera_online   = False
        self.rf_online       = False
        self.motors_online   = False
        self.jamming_active  = False
        self.system_armed    = True
        self.vitals          = {}
        self.alert_queue     = []
        self.frame_count     = 0
        self.start_time      = time.time()
        self._data_logger    = None   # injected after DataLogger init

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                setattr(self, k, v)

    def add_detection(self, event: dict):
        with self._lock:
            self.rf_detections.append(event)
            if len(self.rf_detections) > 100:
                self.rf_detections.pop(0)

    def push_alert(self, message: str):
        with self._lock:
            self.alert_queue.append({
                "time": datetime.now().isoformat(),
                "message": message
            })

    def pop_alerts(self) -> list:
        with self._lock:
            alerts = list(self.alert_queue)
            self.alert_queue.clear()
            return alerts

    def to_dict(self) -> dict:
        with self._lock:
            uptime = time.time() - self.start_time
            return {
                "rf_detections":  self.rf_detections[-10:],
                "active_target":  self.active_target,
                "camera_online":  self.camera_online,
                "rf_online":      self.rf_online,
                "motors_online":  self.motors_online,
                "jamming_active": self.jamming_active,
                "system_armed":   self.system_armed,
                "vitals":         dict(self.vitals),
                "frame_count":    self.frame_count,
                "uptime_sec":     int(uptime),
                "fps":            round(self.frame_count / max(uptime, 1), 1),
            }


# ─── Safe Module Loader ───────────────────────────────────────────────────────
_threads: list[threading.Thread] = []
_module_fns: dict = {}   # name → restart fn (for watchdog)


def safe_start(name: str, target_fn, args: tuple = ()) -> threading.Thread:
    """Launch a module in a daemon thread. Logs failure but never crashes main."""
    def wrapper():
        try:
            log.info(f"[{name}] ▶ Starting")
            target_fn(*args)
            log.info(f"[{name}] ■ Finished")
        except Exception as e:
            log.error(f"[{name}] ✘ CRASHED: {e} — system continues without it")

    t = threading.Thread(target=wrapper, name=name, daemon=True)
    t.start()
    _threads.append(t)
    _module_fns[name] = lambda: target_fn(*args)
    return t


# ─── Boot Sequence ────────────────────────────────────────────────────────────
def main():
    log.info("=" * 70)
    log.info("  C-UAS SENTINEL v2.0 — BOOT SEQUENCE")
    log.info(f"  {datetime.now().strftime('%Y-%m-%d %H:%M:%S UTC')}")
    log.info("=" * 70)

    cfg   = load_config()
    state = SystemState()

    # ── 0. Config Validation ───────────────────────────────────────────────
    try:
        from config_validator import ConfigValidator
        v = ConfigValidator()
        if v.load():
            ok = v.validate()
            v.print_report(quiet=True)
            if not ok:
                log.warning("[MAIN] Config has errors — continuing anyway (fault-tolerant)")
    except Exception as e:
        log.warning(f"[MAIN] Config validator skipped: {e}")

    # ── 1. Health Monitor — first so we always have vitals ─────────────────
    try:
        from system_health import HealthMonitor
        hm = HealthMonitor(cfg, state)
        safe_start("HEALTH", hm.run)
        time.sleep(0.3)
    except ImportError as e:
        log.warning(f"[HEALTH] {e}")

    # ── 2. Alert Manager ───────────────────────────────────────────────────
    alert_mgr = None
    try:
        from alert_manager import AlertManager
        alert_mgr = AlertManager(cfg, state)
        safe_start("ALERTS", alert_mgr.run)
        time.sleep(0.2)
    except ImportError as e:
        log.warning(f"[ALERTS] {e}")

    # ── 3. Data Logger ─────────────────────────────────────────────────────
    data_logger = None
    try:
        from data_logger import DataLogger
        data_logger = DataLogger(cfg, state)
        state._data_logger = data_logger   # Inject reference
        safe_start("LOGGER", data_logger.run)
        time.sleep(0.2)
    except ImportError as e:
        log.warning(f"[LOGGER] {e}")

    # ── 4. RF Monitor + Jammer ─────────────────────────────────────────────
    try:
        from rf_monitor import RFMonitor
        rf = RFMonitor(cfg, state)
        safe_start("RF", rf.run)
        time.sleep(0.5)
    except ImportError as e:
        log.warning(f"[RF] {e}")

    # ── 5. Camera Tracker (YOLO + PTZ) ────────────────────────────────────
    try:
        from camera_tracker import CameraTracker
        cam = CameraTracker(cfg, state)
        safe_start("CAMERA", cam.run)
        time.sleep(0.5)
    except ImportError as e:
        log.warning(f"[CAMERA] {e}")

    # ── 6. Motor Controller ────────────────────────────────────────────────
    try:
        from motor_controller import MotorController
        motors = MotorController(cfg, state)
        safe_start("MOTORS", motors.run)
        time.sleep(0.3)
    except ImportError as e:
        log.warning(f"[MOTORS] {e}")

    # ── 7. Stream Recorder ─────────────────────────────────────────────────
    try:
        from stream_recorder import StreamRecorder
        stream_url = cfg.get('camera', {}).get('stream_url', '')
        rec = StreamRecorder(cfg, state, stream_url)
        safe_start("RECORDER", rec.run)
        time.sleep(0.3)
    except ImportError as e:
        log.warning(f"[RECORDER] {e}")

    # ── 8. Telegram Bot ────────────────────────────────────────────────────
    try:
        from telegram_bot import TelegramBot
        bot = TelegramBot(cfg, state)
        safe_start("TELEGRAM", bot.run)
        time.sleep(0.3)
    except ImportError as e:
        log.warning(f"[TELEGRAM] {e}")

    # ── 9. Dashboard (Flask + WebSocket) ───────────────────────────────────
    try:
        from dashboard import Dashboard
        dash = Dashboard(cfg, state)
        safe_start("DASHBOARD", dash.run)
        time.sleep(0.5)
    except ImportError as e:
        log.warning(f"[DASHBOARD] {e}")

    # ── 10. Watchdog ───────────────────────────────────────────────────────
    try:
        from watchdog_recovery import Watchdog
        wd = Watchdog(cfg, state)
        # Register all active threads
        for t in _threads:
            fn = _module_fns.get(t.name)
            if fn:
                wd.register(t.name, t, fn, max_restarts=5)
        safe_start("WATCHDOG", wd.run)
        time.sleep(0.2)
    except ImportError as e:
        log.warning(f"[WATCHDOG] {e}")

    # ── 11. CLI Interface ─────────────────────────────────────────────────
    try:
        from cli_interface import CLIInterface
        cli = CLIInterface(cfg, state, data_logger)
        safe_start("CLI", cli.run)
    except ImportError as e:
        log.warning(f"[CLI] {e}")

    # ── Summary ────────────────────────────────────────────────────────────
    alive = sum(1 for t in _threads if t.is_alive())
    log.info("─" * 70)
    log.info(f"  BOOT COMPLETE — {alive}/{len(_threads)} modules active")
    log.info(f"  Dashboard → http://0.0.0.0:{cfg.get('dashboard',{}).get('port',5000)}")
    log.info(f"  System ARMED: {state.system_armed}")
    log.info("─" * 70)

    #if alert_mgr:
     #   alert_mgr.info("C-UAS Sentinel Online",
      #                  f"{alive} modules active", "MAIN")

    # ── Graceful Shutdown Handler ──────────────────────────────────────────
    def shutdown(sig, frame):
        log.info("[MAIN] Shutdown signal received")
        state.update(system_armed=False, jamming_active=False)
        if data_logger:
            data_logger.log_event("SYSTEM", notes="shutdown")
        time.sleep(1)
        sys.exit(0)

    signal.signal(signal.SIGINT,  shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    # ── Main Watchdog Loop ────────────────────────────────────────────────
    while True:
        alive = sum(1 for t in _threads if t.is_alive())
        v = state.vitals
        temp = v.get("cpu_temp_c", 0) if v else 0
        log.debug(
            f"[MAIN] threads={alive}/{len(_threads)} | "
            f"target={'YES' if state.active_target else 'no'} | "
            f"RF={state.rf_online} | cam={state.camera_online} | "
            f"jam={state.jamming_active} | temp={temp}°C"
        )
        time.sleep(15)


if __name__ == "__main__":
    main()
