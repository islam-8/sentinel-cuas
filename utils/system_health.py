#!/usr/bin/env python3
"""
SYSTEM HEALTH MONITOR
Tracks: CPU, RAM, Temperature, Disk, Network, Uptime
Watchdog: Alerts if any critical threshold exceeded
"""

import time
import logging
import threading
from datetime import datetime

log = logging.getLogger("HEALTH")

try:
    import psutil
    PSUTIL_OK = True
except ImportError:
    PSUTIL_OK = False
    log.warning("[HEALTH] psutil not installed — limited monitoring")

try:
    import subprocess
    def get_cpu_temp():
        try:
            result = subprocess.run(
                ['vcgencmd', 'measure_temp'],
                capture_output=True, text=True, timeout=2
            )
            temp_str = result.stdout.strip()  # "temp=45.0'C"
            return float(temp_str.replace("temp=", "").replace("'C", ""))
        except Exception:
            return 0.0
except Exception:
    def get_cpu_temp(): return 0.0


class HealthMonitor:
    def __init__(self, cfg: dict, state):
        self.cfg = cfg.get('health', {})
        self.state = state
        self._stop = threading.Event()
        self.interval = self.cfg.get('check_interval_sec', 5)
        self.cpu_warn = self.cfg.get('cpu_warn_threshold', 85)
        self.ram_warn = self.cfg.get('ram_warn_threshold', 90)
        self.temp_warn = self.cfg.get('temp_warn_celsius', 80)
        self.temp_crit = self.cfg.get('temp_critical_celsius', 90)
        self.disk_warn = self.cfg.get('disk_warn_percent', 90)

    def run(self):
        log.info("[HEALTH] Monitoring started")
        while not self._stop.is_set():
            try:
                vitals = self._collect_vitals()
                self.state.update(vitals=vitals)
                self._check_alerts(vitals)
            except Exception as e:
                log.error(f"[HEALTH] Collection error: {e}")
            time.sleep(self.interval)

    def _collect_vitals(self) -> dict:
        vitals = {"timestamp": datetime.now().isoformat()}

        if PSUTIL_OK:
            cpu = psutil.cpu_percent(interval=0.5)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage('/')
            net = psutil.net_io_counters()

            vitals.update({
                "cpu_percent": round(cpu, 1),
                "ram_percent": round(mem.percent, 1),
                "ram_used_mb": round(mem.used / 1e6, 1),
                "ram_total_mb": round(mem.total / 1e6, 1),
                "disk_percent": round(disk.percent, 1),
                "disk_free_gb": round(disk.free / 1e9, 2),
                "net_sent_mb": round(net.bytes_sent / 1e6, 2),
                "net_recv_mb": round(net.bytes_recv / 1e6, 2),
            })
        else:
            vitals.update({
                "cpu_percent": 0.0,
                "ram_percent": 0.0,
                "ram_used_mb": 0.0,
                "ram_total_mb": 0.0,
                "disk_percent": 0.0,
                "disk_free_gb": 0.0,
                "net_sent_mb": 0.0,
                "net_recv_mb": 0.0,
            })

        vitals["cpu_temp_c"] = round(get_cpu_temp(), 1)
        vitals["modules"] = {
            "rf":     self.state.rf_online,
            "camera": self.state.camera_online,
            "motors": self.state.motors_online,
        }
        vitals["jamming"] = self.state.jamming_active
        vitals["armed"]   = self.state.system_armed
        return vitals

    def _check_alerts(self, vitals: dict):
        cpu = vitals.get("cpu_percent", 0)
        ram = vitals.get("ram_percent", 0)
        temp = vitals.get("cpu_temp_c", 0)
        disk = vitals.get("disk_percent", 0)

        if cpu > self.cpu_warn:
            log.warning(f"[HEALTH] ⚠ CPU HIGH: {cpu}%")
            self.state.push_alert(f"⚠️ CPU High: {cpu}%")

        if ram > self.ram_warn:
            log.warning(f"[HEALTH] ⚠ RAM HIGH: {ram}%")
            self.state.push_alert(f"⚠️ RAM High: {ram}%")

        if temp >= self.temp_crit:
            log.critical(f"[HEALTH] 🔥 CRITICAL TEMP: {temp}°C")
            self.state.push_alert(f"🔥 CRITICAL TEMP: {temp}°C")
        elif temp > self.temp_warn:
            log.warning(f"[HEALTH] ⚠ Temp warning: {temp}°C")

        if disk > self.disk_warn:
            log.warning(f"[HEALTH] ⚠ Disk: {disk}%")

    def stop(self):
        self._stop.set()
