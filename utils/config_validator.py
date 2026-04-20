#!/usr/bin/env python3
"""
CONFIG VALIDATOR
Validates config.yaml before system boot.
Checks:
  - Required fields present
  - IP addresses reachable (ping)
  - Serial port exists
  - Telegram token format
  - GPIO pin conflicts
  - Model file present

Usage:
  python3 config_validator.py              # Validate and print report
  python3 config_validator.py --fix        # Auto-fix common issues
  python3 config_validator.py --quiet      # Only print errors
"""

import sys
import os
import re
import socket
import subprocess
import argparse
import yaml
import logging
from pathlib import Path
from typing import List, Tuple

log = logging.getLogger("VALIDATOR")

GREEN  = "\033[32m"
RED    = "\033[31m"
YELLOW = "\033[33m"
CYAN   = "\033[36m"
BOLD   = "\033[1m"
RST    = "\033[0m"


class ValidationResult:
    def __init__(self, field: str, status: str, message: str,
                 fixable: bool = False, fix_val=None):
        self.field   = field
        self.status  = status   # "OK" | "WARN" | "ERROR"
        self.message = message
        self.fixable = fixable
        self.fix_val = fix_val

    def __str__(self):
        icons = {"OK": f"{GREEN}✔{RST}", "WARN": f"{YELLOW}⚠{RST}", "ERROR": f"{RED}✘{RST}"}
        fix = f"  {CYAN}[auto-fixable]{RST}" if self.fixable else ""
        return f"  {icons[self.status]} {self.field:<35} {self.message}{fix}"


def ping(ip: str, timeout: float = 1.0) -> bool:
    """Check if IP is reachable."""
    try:
        result = subprocess.run(
            ["ping", "-c", "1", "-W", str(int(timeout)), ip],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=timeout + 1
        )
        return result.returncode == 0
    except Exception:
        return False


def tcp_check(ip: str, port: int, timeout: float = 2.0) -> bool:
    """Check if TCP port is open."""
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except Exception:
        return False


class ConfigValidator:
    def __init__(self, cfg_path: str = "config.yaml"):
        self.cfg_path = Path(cfg_path)
        self.cfg      = {}
        self.results: List[ValidationResult] = []

    def load(self) -> bool:
        if not self.cfg_path.exists():
            print(f"{RED}✘ Config file not found: {self.cfg_path}{RST}")
            return False
        try:
            with open(self.cfg_path) as f:
                self.cfg = yaml.safe_load(f)
            return True
        except yaml.YAMLError as e:
            print(f"{RED}✘ YAML parse error: {e}{RST}")
            return False

    def validate(self) -> bool:
        """Run all checks. Returns True if no ERRORs."""
        self._check_system()
        self._check_rf()
        self._check_camera()
        self._check_motors()
        self._check_telegram()
        self._check_dashboard()
        self._check_health()
        self._check_files()
        self._check_gpio_conflicts()
        return all(r.status != "ERROR" for r in self.results)

    def _ok(self, field, msg):
        self.results.append(ValidationResult(field, "OK", msg))

    def _warn(self, field, msg, fixable=False, fix_val=None):
        self.results.append(ValidationResult(field, "WARN", msg, fixable, fix_val))

    def _err(self, field, msg, fixable=False, fix_val=None):
        self.results.append(ValidationResult(field, "ERROR", msg, fixable, fix_val))

    def _check_system(self):
        s = self.cfg.get("system", {})
        if not s:
            self._err("system", "Section missing")
            return
        self._ok("system.name", s.get("name", "?"))

        fps = s.get("fps_target", 0)
        if fps <= 0:
            self._err("system.fps_target", "Must be > 0", fixable=True, fix_val=120)
        elif fps > 120:
            self._warn("system.fps_target", f"{fps} > 120 — may exceed Pi 5 capability")
        else:
            self._ok("system.fps_target", str(fps))

        log_dir = Path(s.get("log_dir", "logs"))
        if not log_dir.exists():
            try:
                log_dir.mkdir(parents=True)
                self._ok("system.log_dir", f"Created {log_dir}")
            except Exception as e:
                self._err("system.log_dir", f"Cannot create: {e}")
        else:
            self._ok("system.log_dir", str(log_dir))

    def _check_rf(self):
        rf = self.cfg.get("rf", {})
        if not rf:
            self._warn("rf", "Section missing — RF disabled")
            return

        port = rf.get("serial_port", "/dev/ttyUSB0")
        if Path(port).exists():
            self._ok("rf.serial_port", f"{port} ← device found")
        else:
            self._warn("rf.serial_port",
                       f"{port} not found — will use simulation mode")

        bands = rf.get("scan_bands", [])
        if not bands:
            self._err("rf.scan_bands", "No bands defined")
        else:
            self._ok("rf.scan_bands", f"{len(bands)} bands configured")

        thresh = rf.get("detection_confirm_count", 3)
        if thresh < 2:
            self._warn("rf.detection_confirm_count",
                       "< 2 may cause false positives", fixable=True, fix_val=3)
        else:
            self._ok("rf.detection_confirm_count", str(thresh))

    def _check_camera(self):
        cam = self.cfg.get("camera", {})
        if not cam:
            self._warn("camera", "Section missing — camera disabled")
            return

        ip   = cam.get("ip", "")
        port = cam.get("port", 80)

        # Validate IP format
        if not re.match(r'^\d{1,3}(\.\d{1,3}){3}$', ip):
            self._err("camera.ip", f"Invalid IP: {ip}")
        else:
            # Check reachability
            if tcp_check(ip, port, timeout=2.0):
                self._ok("camera.ip", f"{ip}:{port} ← reachable")
            else:
                self._warn("camera.ip", f"{ip}:{port} not reachable — check network")

        # Check credentials present
        user = cam.get("username", "")
        pwd  = cam.get("password", "")
        if not user or not pwd:
            self._err("camera.credentials", "username or password missing")
        elif pwd in ("Admin1234", "admin123", "password", "12345"):
            self._warn("camera.password", "Default/weak password — change before deployment!")
        else:
            self._ok("camera.credentials", "Set")

        fps = cam.get("fps", 0)
        if fps > 120:
            self._warn("camera.fps", f"{fps} fps may exceed stream capability")
        else:
            self._ok("camera.fps", str(fps))

        stream = cam.get("stream_url", "")
        if not stream:
            self._err("camera.stream_url", "stream_url missing")
        elif "YOUR" in stream or "CHANGE" in stream:
            self._err("camera.stream_url", "Placeholder value — set real stream URL")
        else:
            self._ok("camera.stream_url", stream[:50] + "...")

    def _check_motors(self):
        m = self.cfg.get("motors", {})
        if not m:
            self._warn("motors", "Section missing")
            return
        if not m.get("enabled", True):
            self._warn("motors.enabled", "Motors disabled")
            return

        pan_pins  = m.get("pan_gpio_pins", [])
        tilt_pins = m.get("tilt_gpio_pins", [])
        if len(pan_pins) != 4:
            self._err("motors.pan_gpio_pins", f"Need 4 pins, got {len(pan_pins)}")
        else:
            self._ok("motors.pan_gpio_pins", str(pan_pins))
        if len(tilt_pins) != 4:
            self._err("motors.tilt_gpio_pins", f"Need 4 pins, got {len(tilt_pins)}")
        else:
            self._ok("motors.tilt_gpio_pins", str(tilt_pins))

    def _check_gpio_conflicts(self):
        """Check for pin number conflicts between pan and tilt."""
        m = self.cfg.get("motors", {})
        pan  = set(m.get("pan_gpio_pins", []))
        tilt = set(m.get("tilt_gpio_pins", []))
        conflict = pan & tilt
        if conflict:
            self._err("motors.gpio_conflict",
                      f"Pins {conflict} shared between pan and tilt motors!")
        else:
            self._ok("motors.gpio_conflict", "No pin conflicts")

    def _check_telegram(self):
        tg = self.cfg.get("telegram", {})
        if not tg.get("enabled", True):
            self._warn("telegram.enabled", "Telegram disabled")
            return

        token = os.environ.get("TELEGRAM_BOT_TOKEN") or tg.get("bot_token", "")
        if not token or token in ("YOUR_BOT_TOKEN_HERE", ""):
            self._warn("telegram.bot_token",
                       "Not set — set TELEGRAM_BOT_TOKEN env var")
        elif re.match(r'^\d+:[A-Za-z0-9_-]{35,}$', token):
            self._ok("telegram.bot_token", f"Valid format (***{token[-6:]})")
        else:
            self._warn("telegram.bot_token", "Unusual format — verify token")

        users = tg.get("allowed_users", [])
        if not users:
            self._warn("telegram.allowed_users",
                       "Empty — ALL users can control system! Add your user ID.")
        else:
            self._ok("telegram.allowed_users", f"{len(users)} user(s) whitelisted")

    def _check_dashboard(self):
        d = self.cfg.get("dashboard", {})
        if not d:
            self._warn("dashboard", "Section missing")
            return
        port = d.get("port", 5000)
        if port < 1024 or port > 65535:
            self._err("dashboard.port", f"Invalid port: {port}")
        else:
            self._ok("dashboard.port", str(port))

        key = d.get("secret_key", "")
        if key in ("c_uas_sentinel_2026", "secret", ""):
            self._warn("dashboard.secret_key",
                       "Default secret key — change for production")
        else:
            self._ok("dashboard.secret_key", "Custom key set")

    def _check_health(self):
        h = self.cfg.get("health", {})
        if not h:
            self._warn("health", "Section missing — using defaults")
            return
        temp_crit = h.get("temp_critical_celsius", 90)
        if temp_crit > 90:
            self._warn("health.temp_critical_celsius",
                       f"{temp_crit}°C is too high for Pi 5 (max safe ~85°C)",
                       fixable=True, fix_val=85)
        else:
            self._ok("health.temp_critical_celsius", f"{temp_crit}°C")

    def _check_files(self):
        """Check for expected files and model."""
        required_modules = [
            "main.py", "rf_monitor.py", "camera_tracker.py",
            "motor_controller.py", "dashboard.py", "telegram_bot.py",
            "system_health.py", "yolo_detector.py", "triangulation.py",
            "data_logger.py", "watchdog_recovery.py", "stream_recorder.py",
            "alert_manager.py",
        ]
        base = Path(__file__).parent
        missing = [m for m in required_modules if not (base / m).exists()]
        if missing:
            self._err("modules", f"Missing: {', '.join(missing)}")
        else:
            self._ok("modules", f"All {len(required_modules)} modules present")

        model_dir = base / "models"
        model_files = list(model_dir.glob("*.pt")) + list(model_dir.glob("*.onnx"))
        if not model_files:
            self._warn("models/yolov8n.pt",
                       "No model file — run: python3 models/download_model.py")
        else:
            self._ok("models", f"{len(model_files)} model file(s) found")

    def print_report(self, quiet: bool = False):
        errors   = [r for r in self.results if r.status == "ERROR"]
        warnings = [r for r in self.results if r.status == "WARN"]
        oks      = [r for r in self.results if r.status == "OK"]

        print(f"\n{BOLD}{'─'*60}{RST}")
        print(f"  C-UAS SENTINEL — Configuration Validation Report")
        print(f"{'─'*60}{RST}")

        if not quiet:
            for r in self.results:
                print(r)

        print(f"\n{'─'*60}")
        print(f"  {GREEN}✔ {len(oks)} OK{RST}   "
              f"{YELLOW}⚠ {len(warnings)} WARN{RST}   "
              f"{RED}✘ {len(errors)} ERROR{RST}")

        if errors:
            print(f"\n{RED}{BOLD}System cannot start — fix ERRORs above{RST}")
        elif warnings:
            print(f"\n{YELLOW}System can start with warnings — review above{RST}")
        else:
            print(f"\n{GREEN}{BOLD}✔ Config valid — ready to start{RST}")
        print()

    def apply_fixes(self):
        """Apply auto-fixable corrections to config."""
        changed = False
        for r in self.results:
            if r.fixable and r.fix_val is not None and r.status != "OK":
                # Navigate nested config
                parts = r.field.split(".")
                node  = self.cfg
                for p in parts[:-1]:
                    node = node.setdefault(p, {})
                old_val = node.get(parts[-1])
                node[parts[-1]] = r.fix_val
                print(f"  {CYAN}Fixed{RST} {r.field}: {old_val} → {r.fix_val}")
                changed = True
        if changed:
            with open(self.cfg_path, 'w') as f:
                yaml.dump(self.cfg, f, default_flow_style=False, sort_keys=False)
            print(f"\n{GREEN}Config saved: {self.cfg_path}{RST}")
        else:
            print(f"{YELLOW}Nothing to auto-fix{RST}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="C-UAS Config Validator")
    parser.add_argument("--fix",   action="store_true", help="Auto-fix issues")
    parser.add_argument("--quiet", action="store_true", help="Only print errors")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    v = ConfigValidator(args.config)
    if not v.load():
        sys.exit(1)

    ok = v.validate()
    v.print_report(quiet=args.quiet)

    if args.fix:
        print(f"\n{BOLD}Applying auto-fixes...{RST}")
        v.apply_fixes()

    sys.exit(0 if ok else 1)
