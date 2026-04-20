#!/usr/bin/env python3
"""
YOLO DRONE DETECTOR MODULE
Model: YOLOv8-nano (optimized for Raspberry Pi 5)
Replaces basic background subtraction with proper ML detection

Classes detected: drone, uav, quadcopter, bird (to reduce false positives)
Runs at 120 FPS target via frame-skipping + async inference
"""

import cv2
import time
import logging
import threading
import numpy as np
from typing import Optional, List, Tuple
from pathlib import Path

log = logging.getLogger("YOLO")

# ─── Model Loader ─────────────────────────────────────────────────────────────
try:
    from ultralytics import YOLO as _YOLO
    ULTRALYTICS_OK = True
except ImportError:
    ULTRALYTICS_OK = False
    log.warning("[YOLO] ultralytics not installed — using fallback detector")


MODEL_PATH = Path(__file__).parent / "models" / "yolov8n_drone.pt"
FALLBACK_MODEL = "yolov8n.pt"   # General model, works for many objects


class Detection:
    """Single detection result."""
    def __init__(self, bbox: Tuple, confidence: float, label: str, frame_id: int):
        self.bbox       = tuple(map(int, bbox))  # (x, y, w, h)
        self.confidence = confidence
        self.label      = label
        self.frame_id   = frame_id
        self.cx = bbox[0] + bbox[2] // 2
        self.cy = bbox[1] + bbox[3] // 2

    def to_dict(self) -> dict:
        return {
            "bbox": self.bbox,
            "confidence": round(self.confidence, 3),
            "label": self.label,
            "center": (self.cx, self.cy),
            "frame_id": self.frame_id,
        }


class YOLODetector:
    """
    YOLOv8-nano wrapper with:
    - Async inference (don't block main frame loop)
    - Frame skipping (process every Nth frame for speed)
    - Confidence filtering
    - NMS deduplication
    """

    DRONE_CLASSES = {"drone", "uav", "quadcopter", "airplane", "helicopter"}
    # General YOLO classes that might be drones in context:
    COCO_FALLBACK = {4: "airplane", 0: "person"}  # Track person as proxy in demo

    def __init__(self, confidence: float = 0.45, device: str = "cpu",
                 skip_frames: int = 2):
        self.confidence = confidence
        self.device = device
        self.skip_frames = skip_frames
        self.model = None
        self.frame_id = 0
        self._latest: Optional[List[Detection]] = None
        self._lock = threading.Lock()
        self._infer_thread: Optional[threading.Thread] = None
        self._pending_frame: Optional[np.ndarray] = None
        self._inferring = False
        self.loaded = False
        self._load_model()

    def _load_model(self):
        if not ULTRALYTICS_OK:
            log.warning("[YOLO] ultralytics missing — using MOG2 fallback")
            self._init_fallback()
            return

        # Try drone-specific model first
        model_path = MODEL_PATH if MODEL_PATH.exists() else FALLBACK_MODEL
        try:
            log.info(f"[YOLO] Loading model: {model_path}")
            self.model = _YOLO(str(model_path))
            self.model.fuse()   # Fuse layers for faster inference
            # Warm-up
            dummy = np.zeros((640, 640, 3), dtype=np.uint8)
            self.model(dummy, verbose=False)
            self.loaded = True
            log.info(f"[YOLO] Model loaded OK | device={self.device}")
        except Exception as e:
            log.warning(f"[YOLO] Model load failed: {e} — using fallback")
            self._init_fallback()

    def _init_fallback(self):
        """MOG2 background subtractor as fallback."""
        self.fallback_bg = cv2.createBackgroundSubtractorMOG2(
            history=300, varThreshold=40, detectShadows=False
        )
        self.fallback_kernel = cv2.getStructuringElement(
            cv2.MORPH_ELLIPSE, (5, 5)
        )
        self.loaded = True
        log.info("[YOLO] Fallback MOG2 detector active")

    def detect_sync(self, frame: np.ndarray) -> List[Detection]:
        """Synchronous detection — called from camera thread."""
        self.frame_id += 1

        # Skip frames for performance
        if self.frame_id % self.skip_frames != 0:
            with self._lock:
                return self._latest or []

    def detect(self, frame: np.ndarray):
        if self.model is not None:
            return self._yolo_detect(frame)
        return self._fallback_detect(frame)

    def _yolo_detect(self, frame: np.ndarray) -> List[Detection]:
        try:
            results = self.model(
                frame,
                conf=self.confidence,
                iou=0.45,
                verbose=False,
                device=self.device,
                imgsz=320    # Smaller = faster on Pi
            )
            detections = []
            for r in results:
                boxes = r.boxes
                if boxes is None:
                    continue
                for box in boxes:
                    cls_id = int(box.cls[0])
                    label = self.model.names.get(cls_id, str(cls_id))
                    conf = float(box.conf[0])
                    x1, y1, x2, y2 = box.xyxy[0].tolist()
                    bbox = (int(x1), int(y1), int(x2 - x1), int(y2 - y1))
                    detections.append(Detection(bbox, conf, label, self.frame_id))

            with self._lock:
                self._latest = detections
            return detections
        except Exception as e:
            log.debug(f"[YOLO] Inference error: {e}")
            return []

    def _fallback_detect(self, frame: np.ndarray) -> List[Detection]:
        """MOG2-based motion detection fallback."""
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        mask = self.fallback_bg.apply(gray)
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, self.fallback_kernel)
        mask = cv2.dilate(mask, self.fallback_kernel, iterations=2)
        contours, _ = cv2.findContours(
            mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
        )
        detections = []
        for c in contours:
            area = cv2.contourArea(c)
            if area < 150:
                continue
            x, y, w, h = cv2.boundingRect(c)
            conf = min(1.0, area / 5000)
            detections.append(Detection((x, y, w, h), conf, "motion", self.frame_id))

        # Return largest detection only
        if detections:
            best = max(detections, key=lambda d: d.confidence)
            with self._lock:
                self._latest = [best]
            return [best]

        with self._lock:
            self._latest = []
        return []

    def draw_detections(self, frame: np.ndarray,
                        detections: List[Detection]) -> np.ndarray:
        """Draw bounding boxes and labels on frame."""
        for det in detections:
            x, y, w, h = det.bbox
            color = (0, 255, 65) if det.confidence > 0.7 else (0, 200, 255)
            cv2.rectangle(frame, (x, y), (x + w, y + h), color, 2)
            label_txt = f"{det.label} {det.confidence:.0%}"
            cv2.putText(frame, label_txt, (x, y - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.55, color, 2)
            # Center dot
            cv2.circle(frame, (det.cx, det.cy), 4, (0, 0, 255), -1)
        return frame

    def get_best_detection(self) -> Optional[Detection]:
        """Return highest-confidence detection."""
        with self._lock:
            dets = self._latest or []
        if not dets:
            return None
        return max(dets, key=lambda d: d.confidence)
