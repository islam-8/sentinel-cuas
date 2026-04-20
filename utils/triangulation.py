#!/usr/bin/env python3
"""
TRIANGULATION & POSITION ESTIMATOR
Estimates drone position from:
  1. RF signal strength (RSSI-based range estimate)
  2. Camera PTZ angles (pan/tilt → azimuth/elevation)
  3. Pixel position in frame → bearing angle

Output: (azimuth_deg, elevation_deg, estimated_range_m)
        → fed to motor controller for assembly orientation
        → shown on dashboard

NOTE: Single-sensor AoA is approximate.
      Accuracy improves significantly with 2+ antennas (TDOA/AoA fusion).
      This module uses best-effort single-point estimation.
"""

import math
import logging
import time
from typing import Optional, Tuple
from collections import deque
import numpy as np

log = logging.getLogger("TRIANGULATION")


# ─── RSSI → Range Model ───────────────────────────────────────────────────────
# Free-space path loss: RSSI = TxPower - 20*log10(d) - 20*log10(f) - 32.4
# Rearranged: d = 10^((TxPower - RSSI - 20*log10(f) - 32.4) / 20)

FREQ_2G_MHZ  = 2442.0
FREQ_5G_MHZ  = 5800.0
TX_POWER_DBM = 20.0   # Typical drone transmitter power (dBm)


def rssi_to_range(rssi_dbm: float, freq_mhz: float = FREQ_2G_MHZ,
                  tx_power_dbm: float = TX_POWER_DBM) -> float:
    """
    Estimate range from RSSI using Free-Space Path Loss model.
    Returns estimated range in meters (capped at 500m).
    """
    try:
        path_loss = tx_power_dbm - rssi_dbm
        freq_ghz  = freq_mhz / 1000.0
        # FSPL = 20*log10(d) + 20*log10(f_GHz) + 92.4
        range_m = 10 ** ((path_loss - 20 * math.log10(freq_ghz) - 92.4) / 20)
        return float(np.clip(range_m, 1.0, 500.0))
    except Exception:
        return -1.0


# ─── Camera Angle → World Bearing ────────────────────────────────────────────
def ptz_to_bearing(pan_deg: float, tilt_deg: float,
                   assembly_pan_deg: float = 0.0) -> Tuple[float, float]:
    """
    Convert PTZ pan/tilt to absolute azimuth/elevation.
    assembly_pan_deg: current motor pan position (0° = North reference)
    Returns: (azimuth_deg, elevation_deg)
    """
    azimuth   = (assembly_pan_deg + pan_deg) % 360
    elevation = tilt_deg   # Tilt up = positive elevation
    return azimuth, elevation


def pixel_to_bearing(cx: int, cy: int, frame_w: int, frame_h: int,
                     fov_h_deg: float = 60.0, fov_v_deg: float = 34.0,
                     camera_pan_deg: float = 0.0,
                     camera_tilt_deg: float = 0.0) -> Tuple[float, float]:
    """
    Convert pixel position to relative bearing angle.
    fov_h_deg / fov_v_deg: camera field of view (degrees)
    Returns: (azimuth_offset_deg, elevation_offset_deg)
    """
    # Normalized offset from center (-0.5 to +0.5)
    nx = (cx - frame_w / 2) / frame_w
    ny = (cy - frame_h / 2) / frame_h

    az_offset  = nx * fov_h_deg
    el_offset  = -ny * fov_v_deg   # Pixel Y inverted

    azimuth   = (camera_pan_deg  + az_offset) % 360
    elevation = camera_tilt_deg + el_offset
    return azimuth, elevation


# ─── Kalman Filter for Position Smoothing ─────────────────────────────────────
class PositionKalman:
    """Simple 2D Kalman filter for (azimuth, elevation) smoothing."""

    def __init__(self, process_noise: float = 0.1, meas_noise: float = 5.0):
        self.kf = None
        self._init_kf(process_noise, meas_noise)

    def _init_kf(self, q: float, r: float):
        self.kf = cv2_kalman_fallback(q, r)

    def update(self, az: float, el: float) -> Tuple[float, float]:
        if self.kf is None:
            return az, el
        try:
            meas = np.array([[az], [el]], dtype=np.float32)
            self.kf.correct(meas)
            pred = self.kf.predict()
            return float(pred[0]), float(pred[1])
        except Exception:
            return az, el


def cv2_kalman_fallback(q: float, r: float):
    """Create OpenCV Kalman filter for 2D state."""
    import cv2
    kf = cv2.KalmanFilter(4, 2)  # 4 states (az, el, d_az, d_el), 2 measurements
    kf.measurementMatrix  = np.array([[1,0,0,0],[0,1,0,0]], np.float32)
    kf.transitionMatrix   = np.array([[1,0,1,0],[0,1,0,1],[0,0,1,0],[0,0,0,1]], np.float32)
    kf.processNoiseCov    = np.eye(4, dtype=np.float32) * q
    kf.measurementNoiseCov = np.eye(2, dtype=np.float32) * r
    kf.errorCovPost        = np.eye(4, dtype=np.float32)
    return kf


# ─── Main Triangulator ────────────────────────────────────────────────────────
class Triangulator:
    """
    Fuses RF + optical data to estimate drone position.
    Maintains rolling history for smoothing.
    """

    def __init__(self):
        self.kalman = PositionKalman()
        self.range_history = deque(maxlen=10)
        self.az_history    = deque(maxlen=10)
        self.el_history    = deque(maxlen=10)
        self.last_estimate = None

    def update_from_rf(self, power_dbm: float, freq_mhz: float,
                       assembly_pan_deg: float = 0.0) -> dict:
        """Update position estimate from RF reading."""
        range_m = rssi_to_range(power_dbm, freq_mhz)
        self.range_history.append(range_m)
        avg_range = float(np.median(self.range_history))

        # Without directional antenna, assume target is in camera direction
        az = assembly_pan_deg
        el = 5.0   # Slight upward elevation assumption

        return self._emit(az, el, avg_range, source="RF")

    def update_from_camera(self, cx: int, cy: int,
                           frame_w: int, frame_h: int,
                           camera_pan_deg: float = 0.0,
                           camera_tilt_deg: float = 0.0,
                           rf_range_m: float = -1) -> dict:
        """Update position estimate from camera pixel position."""
        az, el = pixel_to_bearing(cx, cy, frame_w, frame_h,
                                  camera_pan_deg=camera_pan_deg,
                                  camera_tilt_deg=camera_tilt_deg)
        range_m = rf_range_m if rf_range_m > 0 else (
            float(np.median(self.range_history)) if self.range_history else -1
        )
        return self._emit(az, el, range_m, source="OPTICAL")

    def _emit(self, az: float, el: float, range_m: float, source: str) -> dict:
        self.az_history.append(az)
        self.el_history.append(el)
        smooth_az, smooth_el = self.kalman.update(az, el)

        result = {
            "azimuth_deg":   round(smooth_az, 1),
            "elevation_deg": round(smooth_el, 1),
            "range_m":       round(range_m, 1) if range_m > 0 else None,
            "source":        source,
            "pan_deg":       round(smooth_az, 1),   # For motor controller
            "tilt_deg":      round(max(0, smooth_el), 1),
            "timestamp":     time.time(),
        }
        self.last_estimate = result
        return result

    def get_motor_command(self) -> Optional[dict]:
        """Return latest position as motor pan/tilt target."""
        return self.last_estimate
