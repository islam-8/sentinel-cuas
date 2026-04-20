#!/usr/bin/env python3
"""
YOLO MODEL DOWNLOADER
Downloads YOLOv8-nano and optionally exports to NCNN/ONNX for Pi 5 acceleration

Usage:
  python3 download_model.py            # Download yolov8n.pt (general)
  python3 download_model.py --export   # Also export to ONNX for faster inference
"""

import argparse
import logging
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("MODEL_DL")

MODELS_DIR = Path(__file__).parent / "models"
MODELS_DIR.mkdir(exist_ok=True)


def download_base_model():
    """Download YOLOv8-nano (general purpose, ~6MB)."""
    try:
        from ultralytics import YOLO
        log.info("Downloading YOLOv8n (general)...")
        model = YOLO("yolov8n.pt")
        dst = MODELS_DIR / "yolov8n.pt"
        import shutil
        import os
        # YOLOv8 downloads to ~/.cache — copy to models/
        cached = Path.home() / ".cache" / "ultralytics" / "yolov8n.pt"
        if cached.exists():
            shutil.copy(cached, dst)
        log.info(f"Model saved: {dst}")
        return model
    except ImportError:
        log.error("ultralytics not installed. Run: pip install ultralytics")
        return None


def export_to_onnx(model):
    """Export to ONNX for faster inference on Pi 5."""
    try:
        log.info("Exporting to ONNX (imgsz=320 for Pi 5)...")
        path = model.export(format="onnx", imgsz=320, simplify=True)
        log.info(f"ONNX model: {path}")

        import shutil
        dst = MODELS_DIR / "yolov8n.onnx"
        shutil.copy(path, dst)
        log.info(f"Copied to: {dst}")
    except Exception as e:
        log.error(f"ONNX export failed: {e}")


def create_drone_class_filter():
    """
    Write a class filter config — tells YOLO which classes to report.
    For general model: report class 4 (airplane) + 0 (person) as proxy.
    For drone-specific model: all classes.
    """
    cfg = {
        "filter_classes": [0, 4, 5],  # person, airplane, bus (helicopter-like)
        "min_confidence": 0.45,
        "notes": (
            "General YOLOv8n proxies: class 4=airplane, 0=person for demo. "
            "Replace with drone-specific model for production."
        )
    }
    import json
    p = MODELS_DIR / "class_filter.json"
    with open(p, "w") as f:
        json.dump(cfg, f, indent=2)
    log.info(f"Class filter saved: {p}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--export", action="store_true",
                        help="Export to ONNX after download")
    args = parser.parse_args()

    model = download_base_model()
    if model is None:
        exit(1)

    if args.export:
        export_to_onnx(model)

    create_drone_class_filter()

    log.info("\n✔ Model ready. The system will auto-load from models/")
    log.info("  To use drone-specific model: place yolov8n_drone.pt in models/")
