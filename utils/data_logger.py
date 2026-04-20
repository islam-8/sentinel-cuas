#!/usr/bin/env python3
"""
DATA LOGGER MODULE
Logs all system events to:
  - CSV  → detection_log_YYYYMMDD.csv   (human-readable)
  - JSON → events_YYYYMMDD.jsonl        (line-delimited JSON for analysis)
  - SQLite → c_uas.db                   (queryable database)

Event types:
  DETECTION   — RF/optical drone detection
  TRACKING    — Tracker lock/loss events
  JAM_START   — Jamming activated
  JAM_STOP    — Jamming deactivated
  HEALTH      — Vitals snapshot (every 30s)
  ALERT       — System alerts
  COMMAND     — User commands (Telegram/Dashboard)
  SYSTEM      — Boot/shutdown/module events
"""

import csv
import json
import time
import logging
import threading
import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Optional

log = logging.getLogger("LOGGER")


class DataLogger:
    def __init__(self, cfg: dict, state):
        self.cfg = cfg
        self.state = state
        self._stop = threading.Event()
        self._lock = threading.Lock()

        log_dir = Path(cfg.get('system', {}).get('log_dir', 'logs'))
        log_dir.mkdir(exist_ok=True)

        today = datetime.now().strftime('%Y%m%d')
        self.csv_path  = log_dir / f"detections_{today}.csv"
        self.json_path = log_dir / f"events_{today}.jsonl"
        self.db_path   = log_dir / "c_uas.db"

        self._init_csv()
        self._init_db()
        self.last_health_log = 0
        self.health_interval = 30  # seconds

    def _init_csv(self):
        """Create CSV with header if new file."""
        if not self.csv_path.exists():
            with open(self.csv_path, 'w', newline='') as f:
                w = csv.writer(f)
                w.writerow([
                    "timestamp", "event_type", "source",
                    "freq_mhz", "power_dbm",
                    "azimuth_deg", "elevation_deg", "range_m",
                    "confidence", "bbox",
                    "cpu_pct", "temp_c", "jamming",
                    "notes"
                ])

    def _init_db(self):
        """Initialize SQLite database."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS events (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp   TEXT NOT NULL,
                    event_type  TEXT,
                    source      TEXT,
                    freq_mhz    REAL,
                    power_dbm   REAL,
                    azimuth_deg REAL,
                    elevation_deg REAL,
                    range_m     REAL,
                    confidence  REAL,
                    bbox        TEXT,
                    cpu_pct     REAL,
                    temp_c      REAL,
                    jamming     INTEGER,
                    notes       TEXT
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_timestamp
                ON events(timestamp)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_event_type
                ON events(event_type)
            """)
            conn.commit()

    def run(self):
        log.info("[LOGGER] Data logger started")
        while not self._stop.is_set():
            try:
                # Log health vitals every 30s
                now = time.time()
                if now - self.last_health_log >= self.health_interval:
                    vitals = self.state.vitals or {}
                    self.log_event("HEALTH", notes=json.dumps(vitals))
                    self.last_health_log = now
            except Exception as e:
                log.debug(f"[LOGGER] Periodic log error: {e}")
            time.sleep(5)

    def log_detection(self, det: dict):
        """Log an RF or optical detection event."""
        self.log_event(
            "DETECTION",
            source=det.get("source", "?"),
            freq_mhz=det.get("freq_mhz"),
            power_dbm=det.get("power_dbm"),
            azimuth_deg=det.get("azimuth_deg"),
            elevation_deg=det.get("elevation_deg"),
            range_m=det.get("range_m"),
            confidence=det.get("confidence"),
            bbox=str(det.get("bbox")),
        )

    def log_event(self, event_type: str, source: str = None,
                  freq_mhz: float = None, power_dbm: float = None,
                  azimuth_deg: float = None, elevation_deg: float = None,
                  range_m: float = None, confidence: float = None,
                  bbox: str = None, notes: str = None):

        ts = datetime.now().isoformat()
        vitals = self.state.vitals or {}
        cpu    = vitals.get("cpu_percent")
        temp   = vitals.get("cpu_temp_c")
        jam    = int(self.state.jamming_active)

        row = {
            "timestamp":     ts,
            "event_type":    event_type,
            "source":        source,
            "freq_mhz":      freq_mhz,
            "power_dbm":     power_dbm,
            "azimuth_deg":   azimuth_deg,
            "elevation_deg": elevation_deg,
            "range_m":       range_m,
            "confidence":    confidence,
            "bbox":          bbox,
            "cpu_pct":       cpu,
            "temp_c":        temp,
            "jamming":       jam,
            "notes":         notes,
        }

        with self._lock:
            self._write_csv(row)
            self._write_json(row)
            self._write_db(row)

    def _write_csv(self, row: dict):
        try:
            with open(self.csv_path, 'a', newline='') as f:
                w = csv.DictWriter(f, fieldnames=list(row.keys()))
                w.writerow(row)
        except Exception as e:
            log.debug(f"[LOGGER] CSV write error: {e}")

    def _write_json(self, row: dict):
        try:
            with open(self.json_path, 'a') as f:
                f.write(json.dumps(row) + '\n')
        except Exception as e:
            log.debug(f"[LOGGER] JSON write error: {e}")

    def _write_db(self, row: dict):
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.execute("""
                    INSERT INTO events (
                        timestamp, event_type, source,
                        freq_mhz, power_dbm,
                        azimuth_deg, elevation_deg, range_m,
                        confidence, bbox, cpu_pct, temp_c, jamming, notes
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    row["timestamp"], row["event_type"], row["source"],
                    row["freq_mhz"], row["power_dbm"],
                    row["azimuth_deg"], row["elevation_deg"], row["range_m"],
                    row["confidence"], row["bbox"],
                    row["cpu_pct"], row["temp_c"], row["jamming"], row["notes"]
                ))
                conn.commit()
        except Exception as e:
            log.debug(f"[LOGGER] DB write error: {e}")

    def query_detections(self, limit: int = 50) -> list:
        """Query recent detections from DB."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                conn.row_factory = sqlite3.Row
                cur = conn.execute("""
                    SELECT * FROM events
                    WHERE event_type = 'DETECTION'
                    ORDER BY timestamp DESC LIMIT ?
                """, (limit,))
                return [dict(r) for r in cur.fetchall()]
        except Exception as e:
            log.debug(f"[LOGGER] Query error: {e}")
            return []

    def get_stats(self) -> dict:
        """Return summary statistics."""
        try:
            with sqlite3.connect(self.db_path) as conn:
                total = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE event_type='DETECTION'"
                ).fetchone()[0]
                today = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE event_type='DETECTION' "
                    "AND timestamp > date('now')"
                ).fetchone()[0]
                jams = conn.execute(
                    "SELECT COUNT(*) FROM events WHERE event_type='JAM_START'"
                ).fetchone()[0]
                return {"total_detections": total,
                        "detections_today": today,
                        "total_jams": jams}
        except Exception:
            return {}

    def stop(self):
        self._stop.set()
        log.info(f"[LOGGER] Logs saved to {self.csv_path.parent}")
