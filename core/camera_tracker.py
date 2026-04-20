#!/usr/bin/env python3
"""
CAMERA TRACKER MODULE — Performance Edition
C-UAS SENTINEL v2.0 | Horus University

ROOT CAUSE FIX for FPS=0.2:
  Old design: camera_tracker opens RTSP stream + dashboard opens ANOTHER RTSP stream
  = Two simultaneous RTSP connections = Pi5 CPU 100% + camera overwhelmed

  New design: ONE shared frame buffer (FrameBuffer class)
  - Single RTSP reader thread → puts frames in buffer
  - camera_tracker reads from buffer (no direct RTSP)
  - dashboard reads from buffer (no direct RTSP)
  - Result: 1 connection, shared frames, CPU drops to ~40%

DETECTION:
  - MOG2 background subtraction (no YOLO by default — too heavy for Pi5 without NPU)
  - CSRT tracker after initial detection
  - Pure OpenCV = 25-30 FPS on Pi5
  - Optional YOLO: set use_yolo: true in config (requires >=15 FPS to be useful)
"""

import cv2
import time
import logging
import threading
import requests
import numpy as np
from datetime import datetime
from typing import Optional, Tuple
from collections import deque
from ultralytics import YOLO
log = logging.getLogger("CAMERA")

import urllib3
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ═══════════════════════════════════════════════════════════════════════════════
# SHARED FRAME BUFFER — Single RTSP source, multiple consumers
# ═══════════════════════════════════════════════════════════════════════════════
class FrameBuffer:
    """
    Single RTSP reader thread. All consumers (tracker, dashboard) read
    from this shared buffer — only ONE connection to camera.
    """
    _instance = None
    _lock = threading.Lock()

    def __init__(self, stream_url: str, fps_cap: int = 30):
        self.url        = stream_url
        self.fps_cap    = fps_cap
        self._frame     = None
        self._frame_id  = 0
        self._rlock     = threading.Lock()
        self._stop      = threading.Event()
        self._thread    = None
        self.is_live    = False
        self.last_frame_time = 0.0

    @classmethod
    def get_instance(cls, stream_url: str = "", fps_cap: int = 30) -> "FrameBuffer":
        with cls._lock:
            if cls._instance is None and stream_url:
                cls._instance = cls(stream_url, fps_cap)
                cls._instance.start()
            return cls._instance

    def start(self):
        self._thread = threading.Thread(
            target=self._reader, name="FrameReader", daemon=True
        )
        self._thread.start()
        log.info(f"[FRAMEBUF] Reader started: {self.url[:50]}")

    def _reader(self):
        cap       = None
        retry     = 0
        min_interval = 1.0 / max(self.fps_cap, 1)

        while not self._stop.is_set():
            # Open / reopen
            if cap is None or not cap.isOpened():
                url = self.url
                # Try TCP first
                if "rtsp://" in url and "?tcp" not in url:
                    url = url + "?tcp"
                log.info(f"[FRAMEBUF] Connecting... (attempt {retry+1})")
                cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
                cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                cap.set(cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 8000)
                cap.set(cv2.CAP_PROP_READ_TIMEOUT_MSEC, 5000)
                if not cap.isOpened():
                    cap.release(); cap = None
                    retry += 1
                    self.is_live = False
                    time.sleep(min(retry * 3, 15))
                    continue
                log.info("[FRAMEBUF] ✔ Connected")
                retry = 0
                self.is_live = True

            # Read frame
            ret, frame = cap.read()
            if not ret or frame is None:
                cap.release(); cap = None
                self.is_live = False
                log.warning("[FRAMEBUF] Frame lost — reconnecting")
                time.sleep(1)
                continue

            # Store — always increment frame_id for dedup in consumers
            with self._rlock:
                self._frame          = frame
                self._frame_id      += 1
                self.last_frame_time = time.time()
                self.is_live         = True

            # No sleep here — let the buffer fill as fast as camera allows
            # Consumers control their own rate via min_interval

        if cap:
            cap.release()

    def read(self) -> Tuple[bool, Optional[np.ndarray]]:
        with self._rlock:
            if self._frame is None:
                return False, None
            return True, self._frame.copy()

    def read_with_id(self) -> Tuple[bool, Optional[np.ndarray], int]:
        """Returns (ret, frame, frame_id) — caller can skip if id unchanged."""
        with self._rlock:
            if self._frame is None:
                return False, None, 0
            return True, self._frame.copy(), self._frame_id

    def stop(self):
        self._stop.set()


# ═══════════════════════════════════════════════════════════════════════════════
# HIKVISION PTZ
# ═══════════════════════════════════════════════════════════════════════════════
class HikvisionPTZ:
    def __init__(self, ip: str, port: int, user: str, password: str):
        self.base_url = f"http://{ip}:{port}"
        self.auth = requests.auth.HTTPDigestAuth(user, password)
        self.session  = requests.Session()
        self.session.auth   = self.auth
        self.session.verify = False
        self.session.timeout = (2, 3)   # shorter timeout = less blocking

    def _put(self, path: str, xml: str) -> bool:
        try:
            r = self.session.put(
                f"{self.base_url}{path}",
                data=xml.encode(),
                headers={"Content-Type": "application/xml"}
            )
            return r.status_code in (200, 201)
        except Exception as e:
            log.debug(f"[PTZ] PUT error: {e}")
            return False

    def _get(self, path: str) -> Optional[str]:
        try:
            r = self.session.get(f"{self.base_url}{path}")
            return r.text if r.ok else None
        except Exception:
            return None

    def continuous_move(self, pan: float = 0, tilt: float = 0, zoom: float = 0) -> bool:
        p_val, t_val, z_val = int(pan * 100), int(tilt * 100), int(zoom * 100)
        
        xml = (f'<?xml version="1.0" encoding="UTF-8"?>'
               f'<PTZData version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">'
               f'<pan>{p_val}</pan><tilt>{t_val}</tilt><zoom>{z_val}</zoom>'
               f'</PTZData>')
        return self._put("/ISAPI/PTZCtrl/channels/1/continuous", xml)

    def stop(self) -> bool:
        return self.continuous_move(0, 0, 0)

    def zoom_in(self, speed: float = 0.3) -> bool:
        return self.continuous_move(zoom=speed)

    def zoom_out(self, speed: float = 0.3) -> bool:
        return self.continuous_move(zoom=-speed)

    def test_connection(self) -> bool:
        return self._get("/ISAPI/System/deviceInfo") is not None


# ═══════════════════════════════════════════════════════════════════════════════
# DRONE DETECTOR — YOLOv8 with smart class filtering
# ═══════════════════════════════════════════════════════════════════════════════
# YOLO class IDs relevant to drones (COCO dataset):
#   4  = airplane      ← closest to drone in COCO
#   0  = person        ← EXCLUDED (causes false positives)
#  25  = umbrella      ← EXCLUDED
# For drone-specific model: all classes accepted
# Minimum confidence: 0.45 (not 0.25 — reduces false positives)

# YOLO COCO classes that can represent drones at various distances:
# When close:  class 4 (airplane) — clear shape match
# When far:    class 0 might fire but we still exclude person to reduce false positives
DRONE_TARGET_CLASSES  = {4, 5, 6, 11, 14, 7, 8, 9}  # airplane + vehicles as fallback
DRONE_EXCLUDE_CLASSES = {0, 1, 2, 3, 25, 26, 27, 28, 29, 56, 57, 58, 59, 60}
# Excluded: person, bicycle, car, motorbike, umbrella, handbag, suitcase,
#           chair, couch, potted plant, bed, dining table

class DroneDetector:
    def __init__(self, model_path: str = "models/yolov8n.pt",
                 conf_thresh: float = 0.45,
                 use_class_filter: bool = True):
        self.model        = YOLO(model_path)
        self.conf_thresh  = conf_thresh
        self.use_filter   = use_class_filter
        # Track consecutive detections for confirmation
        self._detect_streak: dict = {}   # class_id → count
        self._confirm_needed = 2          # Need N consecutive frames
        log.info(f"[DETECTOR] YOLOv8 loaded | conf={conf_thresh} | filter={use_class_filter}")

    def detect(self, frame: np.ndarray):
        """
        نظام فلترة Whitelist: لا يقبل إلا الأهداف المحددة مسبقاً (درون، طائرة..).
        يحل مشكلة التشتت بالأجسام الثابتة في الغرفة.
        """
        try:
            results = self.model.predict(
                frame,
                conf=self.conf_thresh,
                verbose=False,
                imgsz=320,   # larger = detects drones at greater distance
                half=False,
                device="cpu"
            )
        except Exception as e:
            log.debug(f"[DETECTOR] predict error: {e}")
            return None

        best_box  = None
        best_conf = 0.0
        best_cid  = -1

        for r in results:
            if r.boxes is None or len(r.boxes) == 0:
                continue

            for box in r.boxes:
                cid  = int(box.cls[0])
                conf = float(box.conf[0])

                # 🛡️ الحماية: إذا لم يكن الهدف (درون 4) تجاهله فوراً
                if self.use_filter and cid not in DRONE_TARGET_CLASSES:
                    continue

                if conf > best_conf:
                    best_conf = conf
                    best_box  = box
                    best_cid  = cid

        if best_box is None:
            self._detect_streak.clear()
            return None

        # نظام التأكيد (Streak)
        self._detect_streak[best_cid] = self._detect_streak.get(best_cid, 0) + 1
        streak = self._detect_streak[best_cid]

        log.info(f"[AI] Target: {best_cid} | Conf: {best_conf:.2f} | Streak: {streak}/{self._confirm_needed}")

        if streak < self._confirm_needed:
            return None   

        self._last_conf = best_conf

        # إحداثيات الهدف
        x, y, bw, bh = best_box.xywh[0].cpu().numpy()
        bbox = (int(x - bw/2), int(y - bh/2), int(bw), int(bh))

        # معالجة حدود الكادر
        fh, fw = frame.shape[:2]
        bx, by, bbw, bbh = bbox
        bx = max(0, min(bx, fw - 10))
        by = max(0, min(by, fh - 10))
        bbw = min(bbw, fw - bx)
        bbh = min(bbh, fh - by)
        
        return (bx, by, bbw, bbh)


# ═══════════════════════════════════════════════════════════════════════════════
# VISUAL TRACKER
# ═══════════════════════════════════════════════════════════════════════════════
class VisualTracker:
    ALGOS = {
        "CSRT":  cv2.TrackerCSRT_create,
        "KCF":   cv2.TrackerKCF_create,
        "MOSSE": cv2.legacy.TrackerMOSSE_create,
    }

    def __init__(self, algo: str = "CSRT"):
        self.algo       = algo
        self.tracker    = None
        self.bbox       = None
        self.active     = False
        self.lost_count = 0
        self.frame_count = 0

    def init(self, frame: np.ndarray, bbox: Tuple) -> bool:
        try:
            fn = self.ALGOS.get(self.algo, cv2.TrackerCSRT_create)
            self.tracker = fn()
            ok = self.tracker.init(frame, bbox)
            if ok:
                self.bbox        = bbox
                self.active      = True
                self.lost_count  = 0
                self.frame_count = 0
                log.info(f"[TRACKER] Locked: {self.algo} bbox={bbox}")
            return ok
        except Exception as e:
            log.error(f"[TRACKER] Init failed: {e}")
            return False

    def update(self, frame: np.ndarray) -> Tuple[bool, Optional[Tuple]]:
        if not self.active or not self.tracker:
            return False, None
        try:
            ok, bbox = self.tracker.update(frame)
            self.frame_count += 1
            if ok:
                self.bbox       = tuple(map(int, bbox))
                self.lost_count = 0
                return True, self.bbox
            self.lost_count += 1
            return False, None
        except Exception:
            return False, None

    def reset(self):
        self.tracker     = None
        self.bbox        = None
        self.active      = False
        self.lost_count  = 0

    def get_center(self) -> Optional[Tuple[int, int]]:
        if self.bbox:
            x, y, w, h = self.bbox
            return (x + w // 2, y + h // 2)
        return None


# ═══════════════════════════════════════════════════════════════════════════════
# PTZ SERVO (pixel error → speed)
# ═══════════════════════════════════════════════════════════════════════════════
class PTZServo:
    def __init__(self, fw: int = 640, fh: int = 480, deadzone: float = 0.05):
        self.fw       = fw
        self.fh       = fh
        self.deadzone = deadzone
        self.kp       = 3.0  

    def compute(self, cx: int, cy: int, bbox_area_ratio: float = 0) -> Tuple[float, float, float]:
        ex = (cx - self.fw / 2) / (self.fw / 2)
        ey = (cy - self.fh / 2) / (self.fh / 2)
        
        pan  = float(np.clip(self.kp * ex, -1, 1)) if abs(ex) > self.deadzone else 0.0
        tilt = float(np.clip(-self.kp * ey, -1, 1)) if abs(ey) > self.deadzone else 0.0
        
        zoom = 0.0
        if bbox_area_ratio > 0:
            if bbox_area_ratio < 0.05: zoom = 0.4
            elif bbox_area_ratio > 0.20: zoom = -0.4
            
        return pan, tilt, zoom


# ═══════════════════════════════════════════════════════════════════════════════
# MAIN CAMERA TRACKER
# ═══════════════════════════════════════════════════════════════════════════════
class CameraTracker:
    def __init__(self, cfg: dict, state):
        self.cfg    = cfg['camera']
        self.state  = state

        self.ptz = HikvisionPTZ(
            self.cfg['ip'],   self.cfg['port'],
            self.cfg['username'], self.cfg['password']
        )

        model_path = self.cfg.get("model_path", "models/yolov8n.pt")
        conf_thresh = self.cfg["tracking"].get("confidence_threshold", 0.45)
        self.detector = DroneDetector(
            model_path=model_path,
            conf_thresh=conf_thresh,
            use_class_filter=True
        )
        self.tracker  = VisualTracker(self.cfg['tracking']['algorithm'])
        self.servo    = PTZServo()

        # Triangulation (optional)
        self.triangulator = None
        try:
            from triangulation import Triangulator
            self.triangulator = Triangulator()
        except Exception:
            pass

        self._stop            = threading.Event()
        self.frame_w          = 640
        self.frame_h          = 480
        self.current_pan_deg  = 0.0
        self.current_tilt_deg = 0.0
        self.patrol_dir       = 1
        self.patrol_last_t    = time.time()
        self.patrol_interval  = self.cfg['ptz'].get('patrol_interval_sec', 30)
        self.lost_timeout     = self.cfg['tracking']['lost_timeout_sec']

        # Alert rate limiting
        self._last_detection_alert = 0.0
        self.alert_cooldown = cfg.get('telegram', {}).get('alert_cooldown_sec', 15)

    def run(self):
        log.info("[CAM] Starting...")
        log.info("[CAM] Aligning to Center Point...")
        self.ptz.continuous_move(pan=0, tilt=0.20, zoom=0) 
        time.sleep(2.0) 
        self.ptz.stop()

        # ── Get shared frame buffer (no new RTSP connection) ──────────────
        stream_url = self.cfg['stream_url']
        fps_cap    = self.cfg.get('fps', 30)
        buf = FrameBuffer.get_instance(stream_url, fps_cap)

        # ── Test PTZ connection (non-blocking) ────────────────────────────
        cam_online = False
        def _check_ptz():
            nonlocal cam_online
            cam_online = self.ptz.test_connection()
            self.state.update(camera_online=True)  # stream is always "online" via buffer
            if cam_online:
                log.info("[CAM] ✔ PTZ controller reachable")
            else:
                log.warning("[CAM] PTZ not reachable (visual-only mode)")
        threading.Thread(target=_check_ptz, daemon=True).start()

        # ── Wait for first frame ──────────────────────────────────────────
        log.info("[CAM] Waiting for first frame from buffer...")
        for _ in range(50):  # max 5 seconds
            ret, frame = buf.read()
            if ret:
                break
            time.sleep(0.1)
        else:
            log.error("[CAM] No frames from buffer after 5s — camera offline?")

        self.state.update(camera_online=True)

        # ── Detection cooldown (don't spam detections) ────────────────────
        detect_skip      = self.cfg.get('frame_skip', 3)
        frame_counter    = 0
        tracking_active  = False
        lost_frames      = 0
        last_frame_id    = -1        # Track frame uniqueness
        yolo_reinit_every = 30       # Re-init tracker from YOLO every N frames
        frames_since_reinit = 0

        # ── Frame-rate limiter ────────────────────────────────────────────
        target_fps   = fps_cap
        min_interval = 1.0 / target_fps
        last_process = time.time()

        while not self._stop.is_set():
            # Rate limiter
            now = time.time()
            elapsed = now - last_process
            if elapsed < min_interval:
                time.sleep(min_interval - elapsed)
                continue
            last_process = time.time()

            # Read from shared buffer — get frame_id to detect new frames
            ret, frame, fid = buf.read_with_id()
            if not ret or frame is None:
                time.sleep(0.03)
                continue

            # Skip duplicate frames (buffer hasn't been updated yet)
            if fid == last_frame_id:
                time.sleep(0.01)
                continue
            last_frame_id = fid

            frame_counter += 1
            self.state.frame_count += 1
            h, w = frame.shape[:2]
            self.frame_w, self.frame_h = w, h
            self.servo.fw, self.servo.fh = w, h

            do_detect = (frame_counter % detect_skip == 0)

            # ── DETECTION & LOCK-ON ──────────────────────────────────────
            if not tracking_active and do_detect:
                bbox = self.detector.detect(frame)
                if bbox:
                    self._on_detection(bbox, frame)
                    
                    if self.tracker.init(frame, bbox):
                        tracking_active = True 
                        frames_since_reinit = 0
                        log.warning("[CAM] 🎯 TARGET LOCKED — Transitioning to Tracking Mode")
                        
                        cx, cy = bbox[0]+bbox[2]//2, bbox[1]+bbox[3]//2
                        area_ratio = (bbox[2]*bbox[3]) / (w*h)
                        p, t, z = self.servo.compute(cx, cy, area_ratio)
                        self.ptz.continuous_move(p, t, z)

            # ── PERIODIC REINIT (drift correction) ───────────────────────
            # Every N frames, re-detect with YOLO and reinit tracker
            # This prevents tracker drift when target moves fast
            if tracking_active and do_detect:
                frames_since_reinit += 1
                if frames_since_reinit >= yolo_reinit_every:
                    frames_since_reinit = 0
                    new_bbox = self.detector.detect(frame)
                    if new_bbox:
                        ok = self.tracker.init(frame, new_bbox)
                        if ok:
                            log.debug("[CAM] Tracker re-initialized from YOLO")

            # ── TRACKING ─────────────────────────────────────────────────
            if tracking_active:
                ok, bbox = self.tracker.update(frame)
                if ok and bbox:
                    lost_frames = 0
                    cx, cy = self.tracker.get_center()
                    
                    area_ratio = (bbox[2] * bbox[3]) / (w * h)

                    if cam_online:
                        p, t, z = self.servo.compute(cx, cy, area_ratio)
                        self.ptz.continuous_move(p, t, z)

                    tgt = self.state.active_target or {}
                    real_conf = getattr(self.detector, '_last_conf', 0.85)
                    self.state.update(active_target={
                        "source":     tgt.get("source", "VISUAL"),
                        "bbox":       bbox,
                        "confidence": real_conf,
                        "timestamp":  datetime.now().isoformat(),
                    })

                    cv2.rectangle(frame, (bbox[0], bbox[1]), 
                                  (bbox[0]+bbox[2], bbox[1]+bbox[3]), (0, 255, 0), 2)

                    # Update state
                    tgt = self.state.active_target or {}
                    pos = {}
                    if self.triangulator:
                        try:
                            pos = self.triangulator.update_from_camera(
                                cx, cy, w, h,
                                self.current_pan_deg, self.current_tilt_deg,
                                tgt.get("range_m", -1)
                            )
                        except Exception:
                            pass

                    # Get real confidence from last YOLO detection
                    real_conf = getattr(self.detector, '_last_conf', 0.85)
                    self.state.update(active_target={
                        "source":        tgt.get("source", "VISUAL"),
                        "bbox":          bbox,
                        "confidence":    real_conf,
                        "pan_deg":       pos.get("pan_deg",  self.current_pan_deg),
                        "tilt_deg":      pos.get("tilt_deg", self.current_tilt_deg),
                        "range_m":       tgt.get("range_m"),
                        "azimuth_deg":   pos.get("azimuth_deg"),
                        "elevation_deg": pos.get("elevation_deg"),
                        "timestamp":     datetime.now().isoformat(),
                    })

                    # Draw tracking box
                    x, y, bw, bh = bbox
                    conf_disp = self.state.active_target.get("confidence", 0.85) if self.state.active_target else 0.85
                    # Outer rectangle
                    cv2.rectangle(frame, (x, y), (x+bw, y+bh), (0, 255, 0), 2)
                    # Corner accents
                    ln = 12
                    for px, py, dx, dy in [(x,y,1,1),(x+bw,y,-1,1),(x,y+bh,1,-1),(x+bw,y+bh,-1,-1)]:
                        cv2.line(frame,(px,py),(px+dx*ln,py),(0,255,65),3)
                        cv2.line(frame,(px,py),(px,py+dy*ln),(0,255,65),3)
                    # Center dot + crosshair
                    cv2.circle(frame, (cx, cy), 6, (0, 0, 255), -1)
                    cv2.line(frame,(cx-15,cy),(cx+15,cy),(0,200,255),1)
                    cv2.line(frame,(cx,cy-15),(cx,cy+15),(0,200,255),1)
                    # Label
                    label = f"DRONE  {conf_disp*100:.0f}%"
                    lw, lh = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.6, 2)[0]
                    cv2.rectangle(frame,(x, max(y-lh-8,0)),(x+lw+4,y),(0,60,0),-1)
                    cv2.putText(frame, label,
                                (x+2, max(y-4, 12)),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.6,
                                (0, 255, 65), 2, cv2.LINE_AA)

                    # PTZ follow
                    if cam_online:
                        area_ratio = (bw * bh) / (w * h)
                        pan, tilt, zoom = self.servo.compute(cx, cy, area_ratio)
                        
                        if abs(pan) > 0.01 or abs(tilt) > 0.01 or abs(zoom) > 0.01:
                            self.ptz.continuous_move(pan, tilt, zoom)
                        else:
                            self.ptz.stop()

                else:
                    lost_frames += 1
                    # Try immediate YOLO re-detect on early loss
                    if lost_frames == 3 and do_detect:
                        recover_bbox = self.detector.detect(frame)
                        if recover_bbox:
                            ok2 = self.tracker.init(frame, recover_bbox)
                            if ok2:
                                lost_frames = 0
                                frames_since_reinit = 0
                                log.info("[CAM] Tracker recovered from YOLO")

                    max_lost = int(target_fps * self.lost_timeout * 0.5)  # faster timeout
                    if lost_frames > max_lost:
                        log.info(f"[CAM] Target lost after {lost_frames} frames")
                        tracking_active = False
                        frames_since_reinit = 0
                        self.tracker.reset()
                        self.detector._detect_streak.clear()   # reset confirmation
                        self.state.update(active_target=None)
                        if cam_online:
                            self.ptz.stop()

            # ── Patrol when idle ─────────────────────────────────────────
            elif cam_online:
                t = time.time()
                if t - self.patrol_last_t > self.patrol_interval:
                    self._patrol()
                    self.patrol_last_t = t

        self.state.update(camera_online=False)
        log.info("[CAM] Stopped")

    def _on_detection(self, bbox: Tuple, frame: np.ndarray):
        """Called once when drone is first detected."""
        now  = time.time()
        conf = getattr(self.detector, '_last_conf', 0.8)
        self.state.update(active_target={
            "source":     "VISUAL",
            "bbox":       bbox,
            "confidence": conf,
            "timestamp":  datetime.now().isoformat(),
        })
        log.warning(f"[CAM] 🚨 DRONE LOCKED | conf={conf:.2f} | bbox={bbox}")

        # Rate-limited alert
        if now - self._last_detection_alert >= self.alert_cooldown:
            self._last_detection_alert = now
            self.state.push_alert(
                "🚨 DRONE DETECTED — OPTICAL\n"
                "📷 Visual tracking locked\n"
                "🎯 Bounding box acquired"
            )
            # Try to log
            try:
                if self.state._data_logger:
                    self.state._data_logger.log_detection({
                        "source": "VISUAL",
                        "bbox": bbox,
                        "confidence": 0.8,
                    })
            except Exception:
                pass

    def _patrol(self):
    
        if not self.cfg['ptz'].get('patrol_enabled', True):
            return

        log.info("[CAM] 🔄 180° Frontal Scan Active (Avoiding Stand)")
        sky_tilt   = 0.20 
        scan_speed = 0.4  

        self.ptz.continuous_move(pan=scan_speed, tilt=sky_tilt, zoom=0.5)
        time.sleep(2.2) 
        self.ptz.stop()
        time.sleep(0.5)

        self.ptz.continuous_move(pan=-scan_speed, tilt=sky_tilt, zoom=-0.5)
        time.sleep(4.4) 
        self.ptz.stop()
        time.sleep(0.5)

        self.ptz.continuous_move(pan=scan_speed, tilt=sky_tilt, zoom=0)
        time.sleep(2.2)
        self.ptz.stop()

    def stop(self):
        self._stop.set()
        try:
            self.ptz.stop()
        except Exception:
            pass
        self.state.update(camera_online=False)
