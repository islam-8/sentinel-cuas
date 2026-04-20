#!/usr/bin/env python3
"""
STREAM RECORDER MODULE
Records video clips and snapshots automatically:

  TRIGGER MODES:
    - Detection trigger: starts recording when drone detected, stops N sec after loss
    - Continuous: always record in rolling buffer (last 60s)
    - Manual: via Telegram /record command or Dashboard button

  OUTPUT:
    recordings/
      YYYYMMDD_HHMMSS_detection.mp4   — Detection clip
      YYYYMMDD_HHMMSS_snapshot.jpg    — Snapshot on detection
      YYYYMMDD_HHMMSS_manual.mp4      — Manual recording

  STORAGE MANAGEMENT:
    Auto-delete recordings older than 7 days to save disk space
"""

import cv2
import time
import logging
import threading
import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional
import numpy as np

log = logging.getLogger("RECORDER")

REC_DIR = Path("recordings")
REC_DIR.mkdir(exist_ok=True)

# Video codec — H264 needs libx264, fallback to XVID
CODEC_PRIORITY = ["mp4v", "XVID", "MJPG"]


def get_writer(path: str, fps: float, w: int, h: int) -> Optional[cv2.VideoWriter]:
    """Try codecs in priority order."""
    for codec in CODEC_PRIORITY:
        fourcc = cv2.VideoWriter_fourcc(*codec)
        ext = ".mp4" if codec == "mp4v" else ".avi"
        actual_path = path.replace(".mp4", ext)
        writer = cv2.VideoWriter(actual_path, fourcc, fps, (w, h))
        if writer.isOpened():
            log.info(f"[REC] Writer opened: {actual_path} ({codec})")
            return writer
        writer.release()
    log.error("[REC] No working codec found")
    return None


class StreamRecorder:
    def __init__(self, cfg: dict, state, stream_url: str = ""):
        self.cfg        = cfg
        self.state      = state
        self.stream_url = stream_url or cfg.get('camera', {}).get('stream_url', '')
        self._stop      = threading.Event()

        # Recording state
        self._writer:      Optional[cv2.VideoWriter] = None
        self._recording    = False
        self._rec_path     = ""
        self._rec_start    = 0.0
        self._post_delay   = 10.0   # Keep recording N sec after target lost
        self._last_target  = 0.0
        self._frame_w      = 1920
        self._frame_h      = 1080
        self._fps          = 25.0

        # Rolling buffer (last 30 sec for pre-event recording)
        self._buffer_sec   = 30
        self._buffer:      list = []
        self._buffer_lock  = threading.Lock()

        # Storage management
        self._max_age_days = 7
        self._cleanup_interval = 3600  # 1 hour

    def run(self):
        log.info("[REC] Stream recorder started")
        cap = None
        retry = 0
        last_cleanup = time.time()

        while not self._stop.is_set():
            # ── Open stream ───────────────────────────────────────────────
            if cap is None or not cap.isOpened():
                if self.stream_url:
                    cap = cv2.VideoCapture(self.stream_url, cv2.CAP_FFMPEG)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
                    if cap.isOpened():
                        self._frame_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
                        self._frame_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
                        self._fps     = cap.get(cv2.CAP_PROP_FPS) or 25.0
                        log.info(f"[REC] Stream opened {self._frame_w}x{self._frame_h}@{self._fps:.0f}fps")
                        retry = 0
                    else:
                        retry += 1
                        time.sleep(min(retry * 2, 30))
                        continue
                else:
                    time.sleep(5)
                    continue

            ret, frame = cap.read()
            if not ret:
                cap.release(); cap = None
                time.sleep(2)
                continue

            # ── Rolling buffer ─────────────────────────────────────────────
            ts = time.time()
            with self._buffer_lock:
                self._buffer.append((ts, frame.copy()))
                # Trim buffer to last N seconds
                cutoff = ts - self._buffer_sec
                self._buffer = [(t, f) for t, f in self._buffer if t > cutoff]

            # ── Auto-record on detection ───────────────────────────────────
            has_target = self.state.active_target is not None
            if has_target:
                self._last_target = ts
                if not self._recording:
                    self._start_recording("detection")

            elif self._recording:
                # Keep recording N sec after target lost
                if ts - self._last_target > self._post_delay:
                    self._stop_recording()

            # ── Write frame ────────────────────────────────────────────────
            if self._recording and self._writer:
                # Overlay OSD
                frame_out = self._draw_osd(frame.copy())
                self._writer.write(frame_out)

            # ── Periodic cleanup ───────────────────────────────────────────
            if ts - last_cleanup > self._cleanup_interval:
                self._cleanup_old_files()
                last_cleanup = ts

        self._stop_recording()
        if cap:
            cap.release()

    def _start_recording(self, trigger: str = "detection"):
        ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = str(REC_DIR / f"{ts_str}_{trigger}.mp4")

        # First: save pre-event buffer frames
        self._flush_buffer_to_file(ts_str, trigger)

        self._writer = get_writer(path, self._fps, self._frame_w, self._frame_h)
        if self._writer:
            self._recording  = True
            self._rec_path   = path
            self._rec_start  = time.time()
            log.info(f"[REC] Recording started: {path}")
            # Save snapshot immediately
            self._save_snapshot(ts_str)

    def _stop_recording(self):
        if self._writer:
            self._writer.release()
            self._writer = None
            duration = time.time() - self._rec_start
            log.info(f"[REC] Recording saved: {self._rec_path} ({duration:.1f}s)")
        self._recording = False

    def _flush_buffer_to_file(self, ts_str: str, trigger: str):
        """Write rolling buffer to a pre-event file."""
        with self._buffer_lock:
            frames = list(self._buffer)

        if not frames:
            return
        path = str(REC_DIR / f"{ts_str}_{trigger}_pre.mp4")
        w = get_writer(path, self._fps, self._frame_w, self._frame_h)
        if w:
            for _, fr in frames:
                w.write(fr)
            w.release()
            log.info(f"[REC] Pre-event buffer saved: {path} ({len(frames)} frames)")

    def _save_snapshot(self, ts_str: str = None):
        """Save current frame as JPEG snapshot."""
        with self._buffer_lock:
            if not self._buffer:
                return
            _, frame = self._buffer[-1]

        if ts_str is None:
            ts_str = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = str(REC_DIR / f"{ts_str}_snapshot.jpg")
        frame_osd = self._draw_osd(frame.copy())
        cv2.imwrite(path, frame_osd, [cv2.IMWRITE_JPEG_QUALITY, 92])
        log.info(f"[REC] Snapshot saved: {path}")
        return path

    def get_snapshot_bytes(self) -> Optional[bytes]:
        """Return latest frame as JPEG bytes (for Telegram)."""
        with self._buffer_lock:
            if not self._buffer:
                return None
            _, frame = self._buffer[-1]
        frame_osd = self._draw_osd(frame.copy())
        _, buf = cv2.imencode('.jpg', frame_osd,
                              [cv2.IMWRITE_JPEG_QUALITY, 85])
        return buf.tobytes()

    def _draw_osd(self, frame: np.ndarray) -> np.ndarray:
        """Draw On-Screen Display overlay (timestamp, status, target info)."""
        ts   = datetime.now().strftime("%Y-%m-%d %H:%M:%S UTC")
        d    = self.state.to_dict()
        tgt  = d.get("active_target")
        jam  = "JAMMING ACTIVE" if d.get("jamming_active") else ""
        fps  = d.get("fps", 0)

        h, w = frame.shape[:2]

        # Dark bottom bar
        overlay = frame.copy()
        cv2.rectangle(overlay, (0, h-50), (w, h), (0, 0, 0), -1)
        cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)

        # Timestamp
        cv2.putText(frame, ts, (10, h-30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 255, 65), 1)
        # FPS
        cv2.putText(frame, f"{fps:.0f} FPS",
                    (10, h-10), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 200, 200), 1)
        # System name
        cv2.putText(frame, "C-UAS SENTINEL v2.0",
                    (w - 250, h-30), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                    (0, 255, 65), 1)
        # Jam warning
        if jam:
            cv2.putText(frame, jam, (w//2 - 100, 35),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.9, (0, 0, 255), 2)
        # Target info
        if tgt:
            src  = tgt.get("source", "?")
            freq = tgt.get("freq_mhz")
            rng  = tgt.get("range_m")
            info = f"TARGET: {src}"
            if freq:
                info += f" | {freq:.0f}MHz"
            if rng:
                info += f" | ~{rng:.0f}m"
            cv2.putText(frame, info, (10, 30),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 100, 255), 2)

        return frame

    def _cleanup_old_files(self):
        """Delete recording files older than max_age_days."""
        cutoff = datetime.now() - timedelta(days=self._max_age_days)
        deleted = 0
        for f in REC_DIR.glob("*.mp4"):
            if datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                f.unlink()
                deleted += 1
        for f in REC_DIR.glob("*.jpg"):
            if datetime.fromtimestamp(f.stat().st_mtime) < cutoff:
                f.unlink()
                deleted += 1
        if deleted:
            log.info(f"[REC] Cleanup: deleted {deleted} old files")

    def manual_record(self, duration_sec: float = 30.0):
        """Start a manual N-second recording."""
        if self._recording:
            log.info("[REC] Already recording")
            return
        self._start_recording("manual")
        threading.Timer(duration_sec, self._stop_recording).start()

    def stop(self):
        self._stop.set()
        self._stop_recording()
