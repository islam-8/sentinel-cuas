#!/usr/bin/env python3
"""
MOTOR CONTROLLER MODULE
Controls stepper motors for 360° pan + tilt of the entire assembly
(camera + spectrum analyzer mounted on L-Bracket on KINGJOY VT-2100L)

GPIO Stepper Control (4-phase half-step) for:
  - Pan motor  (horizontal 360°)
  - Tilt motor (vertical 0°–90°)

Auto-sweep behavior:
  - When idle: sweep 360° to scan for targets
  - On target acquired: orient assembly toward target direction
  - If target behind assembly: rapid 180° flip
"""

import time
import logging
import threading
import math
from typing import Optional

log = logging.getLogger("MOTORS")

# ─── GPIO Setup ───────────────────────────────────────────────────────────────
try:
    from gpiozero import OutputDevice
    GPIO_AVAILABLE = True
except (ImportError, RuntimeError):
    GPIO_AVAILABLE = False
    log.warning("[MOTORS] RPi.GPIO not available — simulation mode")

# Half-step sequence for 4-phase stepper motor
HALF_STEP_SEQ = [
    [1, 0, 0, 0],
    [1, 1, 0, 0],
    [0, 1, 0, 0],
    [0, 1, 1, 0],
    [0, 0, 1, 0],
    [0, 0, 1, 1],
    [0, 0, 0, 1],
    [1, 0, 0, 1],
]


class StepperMotor:
    """4-phase stepper motor controller via GPIO."""

    def __init__(self, pins: list, step_angle: float = 1.8, gear_ratio: float = 1.0):
        self.pins = pins
        self.step_angle = step_angle      # Degrees per full step
        self.gear_ratio = gear_ratio
        self.current_pos_deg = 0.0
        self.seq_index = 0
        self._lock = threading.Lock()

        if GPIO_AVAILABLE:
            self.devices = [OutputDevice(pin) for pin in self.pins]
            for dev in self.devices:
                dev.off()

    def _set_step(self, step: list):
        if GPIO_AVAILABLE:
            for i in range(len(self.devices)):
                if step[i]:
                    self.devices[i].on()
                else:
                    self.devices[i].off()
        # else: simulated

    def step(self, direction: int = 1):
        """direction: +1 = CW, -1 = CCW"""
        with self._lock:
            self.seq_index = (self.seq_index + direction) % len(HALF_STEP_SEQ)
            self._set_step(HALF_STEP_SEQ[self.seq_index])
            self.current_pos_deg += direction * (self.step_angle / self.gear_ratio / 2)  # Half-step

    def rotate_degrees(self, degrees: float, speed_rpm: float = 60):
        """Rotate by given degrees at speed_rpm."""
        steps_per_rev = 360 / (self.step_angle / self.gear_ratio)
        steps_needed = abs(int(degrees / (self.step_angle / self.gear_ratio / 2)))
        direction = 1 if degrees > 0 else -1

        # Step delay from RPM
        step_delay = 60 / (speed_rpm * steps_per_rev * 2)  # Half-step
        step_delay = max(step_delay, 0.001)  # Min 1ms

        for _ in range(steps_needed):
            self.step(direction)
            time.sleep(step_delay)

    def go_to_angle(self, target_deg: float, speed_rpm: float = 60):
        """Rotate to absolute angle."""
        current = self.current_pos_deg % 360
        diff = (target_deg - current + 180) % 360 - 180  # Shortest path
        self.rotate_degrees(diff, speed_rpm)

    def release(self):
        """De-energize motor."""
        if GPIO_AVAILABLE:
            for dev in self.devices:
                dev.off()


# ─── Motor Controller Main Class ──────────────────────────────────────────────
class MotorController:
    def __init__(self, cfg: dict, state):
        self.cfg = cfg.get('motors', {})
        self.state = state
        self._stop = threading.Event()

        pan_pins  = self.cfg.get('pan_gpio_pins',  [17, 18, 27, 22])
        tilt_pins = self.cfg.get('tilt_gpio_pins', [23, 24, 25, 8])
        step_angle = self.cfg.get('pan_step_angle', 1.8)
        speed_rpm  = self.cfg.get('speed_rpm', 60)

        self.pan_motor  = StepperMotor(pan_pins,  step_angle)
        self.tilt_motor = StepperMotor(tilt_pins, step_angle)
        self.speed_rpm  = speed_rpm
        self.auto_sweep = self.cfg.get('auto_sweep_on_idle', True)
        self.sweep_angle = 45   # Degrees per sweep step
        self.last_target_angle = None
        self.idle_timer = time.time()
        self.sim_mode = not GPIO_AVAILABLE

    def run(self):
        log.info(f"[MOTORS] Starting | GPIO={'ON' if GPIO_AVAILABLE else 'SIM'}")
        self.state.update(motors_online=True)

        # Home position
        log.info("[MOTORS] Homing to 0°...")
        if not self.sim_mode:
            self.pan_motor.go_to_angle(0, self.speed_rpm)
            self.tilt_motor.go_to_angle(0, self.speed_rpm)

        sweep_pos = 0
        sweep_dir = 1

        while not self._stop.is_set():
            try:
                target = self.state.active_target

                if target:
                    # ── Target acquired: orient toward it ───────────────────
                    self.idle_timer = time.time()
                    # If we have pan angle info (from triangulation or manual)
                    target_pan = target.get('pan_deg')
                    target_tilt = target.get('tilt_deg', 0)

                    if target_pan is not None:
                        current_pan = self.pan_motor.current_pos_deg % 360
                        diff = abs(target_pan - current_pan)

                        # If target behind assembly (>90° off) → rapid flip
                        if diff > 90:
                            log.info(f"[MOTORS] Target behind! Rotating {diff:.0f}°")
                            self.pan_motor.go_to_angle(target_pan, self.speed_rpm * 1.5)
                        else:
                            # Fine adjustment
                            self.pan_motor.go_to_angle(target_pan, self.speed_rpm)

                        if target_tilt != 0:
                            tilt_clamped = max(0, min(90, target_tilt))
                            self.tilt_motor.go_to_angle(tilt_clamped, self.speed_rpm)

                        self.last_target_angle = target_pan
                    time.sleep(0.2)

                else:
                    # ── Idle: auto-sweep 360° ────────────────────────────────
                    idle_sec = time.time() - self.idle_timer
                    if self.auto_sweep and idle_sec > 5:
                        sweep_pos += self.sweep_angle * sweep_dir
                        if sweep_pos >= 360:
                            sweep_pos = 0
                            sweep_dir = 1
                        elif sweep_pos <= 0:
                            sweep_dir = 1
                            sweep_pos = 0

                        if not self.sim_mode:
                            self.pan_motor.go_to_angle(sweep_pos, self.speed_rpm // 2)
                        else:
                            log.debug(f"[MOTORS-SIM] Sweep pan={sweep_pos}°")
                        time.sleep(1.0)
                    else:
                        time.sleep(0.5)

            except Exception as e:
                log.error(f"[MOTORS] Error: {e}")
                time.sleep(1.0)

        # Release on stop
        self.pan_motor.release()
        self.tilt_motor.release()
        if GPIO_AVAILABLE:
            GPIO.cleanup()
        self.state.update(motors_online=False)
        log.info("[MOTORS] Stopped")

    def stop(self):
        self._stop.set()
