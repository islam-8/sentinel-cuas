#!/usr/bin/env python3
"""
RF MONITOR & JAMMER MODULE  —  C-UAS SENTINEL v2.0
Device: HTOOL-SA 6G Spectrum Analyzer (35 MHz – 6200 MHz)
Targets: 2.4 GHz (2400–2483 MHz) and 5.8 GHz (5725–5850 MHz)

KEY FIX: simulation mode is now SILENT by default.
  - Hardware present  → real scan + real alerts
  - Hardware missing  → silent fallback, NO fake detections sent to Telegram
  - force_simulation  → only for lab testing, still silent unless explicitly enabled
"""

import time
import logging
import threading
import struct
import numpy as np
from datetime import datetime
from typing import Optional, List, Dict

log = logging.getLogger("RF_MONITOR")

try:
    import serial
    SERIAL_OK = True
except ImportError:
    SERIAL_OK = False
    log.warning("[RF] pyserial not installed")


# ─── HTOOL-SA 6G Protocol ────────────────────────────────────────────────────
CMD_START_SCAN  = b'\x55\xAA\x01\x00\x00\x00\xFF'
CMD_STOP_SCAN   = b'\x55\xAA\x02\x00\x00\x00\xFF'
CMD_SET_FREQ    = b'\x55\xAA\x03'
CMD_START_JAM   = b'\x55\xAA\x10'
CMD_STOP_JAM    = b'\x55\xAA\x11\x00\x00\x00\xFF'
CMD_QUERY_POWER = b'\x55\xAA\x20\x00\x00\x00\xFF'


class SpectrumAnalyzer:
    """HTOOL-SA 6G interface. Falls back to SILENT mode if hardware absent."""

    def __init__(self, port: str, baud: int, silent_sim: bool = True):
        self.port        = port
        self.baud        = baud
        self.ser         = None
        self.connected   = False
        self.simulation_mode = False
        self.silent_sim  = silent_sim   # ← KEY: silent sim = no fake detections

    def connect(self) -> bool:
        if not SERIAL_OK:
            log.warning("[SA] pyserial missing → silent simulation mode")
            self.simulation_mode = True
            return False
        try:
            self.ser = serial.Serial(self.port, self.baud, timeout=1.0, write_timeout=1.0)
            time.sleep(0.3)
            self.ser.flushInput()
            self.connected = True
            log.info(f"[SA] ✔ Connected to {self.port} @ {self.baud} baud")
            return True
        except Exception as e:
            log.warning(f"[SA] {self.port} unavailable: {e}")
            log.warning(f"[SA] → {'SILENT simulation' if self.silent_sim else 'Active simulation'} mode")
            self.simulation_mode = True
            return False

    def read_power_dbm(self, freq_mhz: float) -> float:
        """
        Returns power at freq.
        In SILENT simulation: always returns noise floor (never triggers detection).
        """
        if self.simulation_mode:
            if self.silent_sim:
                # Pure noise — never exceeds detection threshold
                return -98.0 + np.random.normal(0, 1.5)
            else:
                # Active simulation (for lab testing only — set silent_sim=false in config)
                base = -96.0 + np.random.normal(0, 2)
                t = time.time()
                if 2400 <= freq_mhz <= 2483 and (int(t) % 30) < 4:
                    return -62.0 + np.random.normal(0, 1.5)
                if 5725 <= freq_mhz <= 5850 and (int(t) % 35) < 3:
                    return -60.0 + np.random.normal(0, 1.5)
                return base

        try:
            cmd = CMD_QUERY_POWER + struct.pack('<I', int(freq_mhz * 1000)) + b'\xFF'
            self.ser.write(cmd)
            resp = self.ser.read(8)
            if len(resp) >= 6:
                return float(struct.unpack('<f', resp[2:6])[0])
        except Exception as e:
            log.debug(f"[SA] read error: {e}")
        return -100.0

    def scan_band(self, start_mhz: float, stop_mhz: float,
                  steps: int = 20) -> np.ndarray:
        """Reduced steps (20 vs 50) for better Pi5 performance."""
        freqs  = np.linspace(start_mhz, stop_mhz, steps)
        powers = np.array([self.read_power_dbm(f) for f in freqs])
        return np.column_stack([freqs, powers])

    def start_jamming(self, freq_mhz: float,
                      bandwidth_mhz: float = 20.0, power_dbm: float = 20.0) -> bool:
        if self.simulation_mode:
            if not self.silent_sim:
                log.info(f"[SA-SIM] JAM ON @ {freq_mhz:.1f} MHz")
            return True
        try:
            start = int((freq_mhz - bandwidth_mhz / 2) * 1000)
            stop  = int((freq_mhz + bandwidth_mhz / 2) * 1000)
            pwr   = int(power_dbm * 10)
            self.ser.write(CMD_START_JAM + struct.pack('<IIH', start, stop, pwr) + b'\xFF')
            log.info(f"[SA] ⚡ JAMMING @ {freq_mhz:.1f} MHz")
            return True
        except Exception as e:
            log.error(f"[SA] jam error: {e}")
            return False

    def stop_jamming(self) -> bool:
        if self.simulation_mode:
            return True
        try:
            self.ser.write(CMD_STOP_JAM)
            log.info("[SA] Jamming stopped")
            return True
        except Exception as e:
            log.error(f"[SA] stop_jam: {e}")
            return False

    def disconnect(self):
        if self.ser and self.ser.is_open:
            self.ser.close()
        self.connected = False


# ─── Detection Event ──────────────────────────────────────────────────────────
class DetectionEvent:
    def __init__(self, band: str, freq_mhz: float, power_dbm: float):
        self.band          = band
        self.freq_mhz      = freq_mhz
        self.power_dbm     = power_dbm
        self.timestamp     = datetime.now().isoformat()
        self.confirmed     = False
        self.confirm_count = 0

    def to_dict(self) -> dict:
        return {
            "band":      self.band,
            "freq_mhz":  round(self.freq_mhz, 2),
            "power_dbm": round(self.power_dbm, 1),
            "timestamp": self.timestamp,
            "confirmed": self.confirmed,
        }


# ─── RF Monitor ───────────────────────────────────────────────────────────────
class RFMonitor:
    def __init__(self, cfg: dict, state):
        rf_cfg = cfg['rf']
        self.cfg   = rf_cfg
        self.state = state

        # jamming config — safe access
        self.jam_cfg = rf_cfg.get('jamming', {})

        # Silent simulation flag from config
        silent = rf_cfg.get('simulation_silent', True)

        self.sa = SpectrumAnalyzer(
            rf_cfg.get('serial_port', '/dev/ttyUSB0'),
            rf_cfg.get('baud_rate', 115200),
            silent_sim=silent,
        )

        self.bands             = rf_cfg.get('scan_bands', [])
        self.confirm_threshold = rf_cfg.get('detection_confirm_count', 5)
        self.pending:          Dict[str, DetectionEvent] = {}
        self._stop             = threading.Event()
        self.scan_interval     = rf_cfg.get('scan_interval_ms', 200) / 1000.0
        self._last_alert_time: Dict[str, float] = {}
        self.alert_cooldown    = cfg.get('telegram', {}).get('alert_cooldown_sec', 15)

    def run(self):
        log.info("[RF] Initializing...")
        self.sa.connect()
        self.state.update(rf_online=True)

        mode = "SILENT SIM" if (self.sa.simulation_mode and self.sa.silent_sim) \
               else "ACTIVE SIM" if self.sa.simulation_mode \
               else "HARDWARE"
        log.info(f"[RF] Mode={mode} | Bands={len(self.bands)} | "
                 f"Confirm={self.confirm_threshold}x | "
                 f"Interval={self.scan_interval*1000:.0f}ms")

        while not self._stop.is_set():
            try:
                self._scan_cycle()
                time.sleep(self.scan_interval)
            except Exception as e:
                log.error(f"[RF] Cycle error: {e}")
                time.sleep(2.0)

    def _scan_cycle(self):
        detections_now = []

        for band in self.bands:
            name    = band['name']
            f_start = band['freq_start_mhz']
            f_stop  = band['freq_stop_mhz']
            thresh  = band['threshold_dbm']

            # Skip full scan when locked on target (save CPU)
            if name == "FULL_SCAN" and self.state.active_target:
                continue

            scan      = self.sa.scan_band(f_start, f_stop, steps=20)
            peak_idx  = int(np.argmax(scan[:, 1]))
            peak_freq = float(scan[peak_idx, 0])
            peak_pwr  = float(scan[peak_idx, 1])

            if peak_pwr > thresh:
                detections_now.append(DetectionEvent(name, peak_freq, peak_pwr))

        # ── Confirmation logic ────────────────────────────────────────────
        for det in detections_now:
            key = det.band
            if key not in self.pending:
                self.pending[key] = det
                self.pending[key].confirm_count = 1
            else:
                self.pending[key].confirm_count += 1
                self.pending[key].power_dbm = det.power_dbm
                self.pending[key].freq_mhz  = det.freq_mhz

                if (self.pending[key].confirm_count >= self.confirm_threshold
                        and not self.pending[key].confirmed):
                    self.pending[key].confirmed = True
                    self._on_confirmed(self.pending[key])

        # ── Clear lost detections ─────────────────────────────────────────
        active_bands = {d.band for d in detections_now}
        for key in list(self.pending.keys()):
            if key not in active_bands:
                if self.pending[key].confirmed:
                    self._on_lost(key)
                del self.pending[key]

        # ── Auto-jam control ──────────────────────────────────────────────
        has_target = self.state.active_target is not None
        jam_enabled = (self.jam_cfg.get('auto_jam_on_detect', False)
                       and self.jam_cfg.get('enabled', False)
                       and self.state.system_armed)

        if has_target and not self.state.jamming_active and jam_enabled:
            freq = self.state.active_target.get('freq_mhz', 2442)
            if self.sa.start_jamming(freq):
                self.state.update(jamming_active=True)

        elif not has_target and self.state.jamming_active:
            self.sa.stop_jamming()
            self.state.update(jamming_active=False)

    def _on_confirmed(self, det: DetectionEvent):
        log.warning(f"[RF] ⚠ DRONE | {det.band} | "
                    f"{det.freq_mhz:.1f} MHz | {det.power_dbm:.1f} dBm")

        # RSSI range estimate
        range_m = None
        try:
            from triangulation import rssi_to_range
            range_m = rssi_to_range(det.power_dbm, det.freq_mhz)
        except Exception:
            pass

        target = {
            "source":     "RF",
            "band":       det.band,
            "freq_mhz":   det.freq_mhz,
            "power_dbm":  det.power_dbm,
            "timestamp":  det.timestamp,
            "confidence": min(1.0, det.confirm_count / self.confirm_threshold),
            "range_m":    round(range_m, 1) if range_m else None,
        }
        self.state.update(active_target=target)
        self.state.add_detection(det.to_dict())

        # Data logger
        try:
            if self.state._data_logger:
                self.state._data_logger.log_detection(target)
        except Exception:
            pass

        # Rate-limited alert
        now = time.time()
        last = self._last_alert_time.get(det.band, 0)
        if now - last >= self.alert_cooldown:
            self._last_alert_time[det.band] = now
            rng_str = f"\n📏 Range: ~{range_m:.0f}m" if range_m else ""
            self.state.push_alert(
                f"🚨 DRONE DETECTED\n"
                f"📡 Band: {det.band}\n"
                f"📶 Freq: {det.freq_mhz:.1f} MHz\n"
                f"💪 Power: {det.power_dbm:.1f} dBm{rng_str}"
            )

    def _on_lost(self, band: str):
        log.info(f"[RF] Signal lost: {band}")
        # Only push alert if RF was the original detection source
        # (camera may still be tracking — don't clear active_target)
        now = time.time()
        last = self._last_alert_time.get(f"lost_{band}", 0)
        if now - last >= self.alert_cooldown:
            self._last_alert_time[f"lost_{band}"] = now
            self.state.push_alert(f"📡 RF signal lost: {band}")

    def stop(self):
        self._stop.set()
        self.sa.stop_jamming()
        self.sa.disconnect()
        self.state.update(rf_online=False)
