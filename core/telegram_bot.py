#!/usr/bin/env python3
"""
TELEGRAM BOT — C-UAS SENTINEL v2.0
Built on the working base version — expanded with full features.
"""

import time
import logging
import threading
import os
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

log = logging.getLogger("TELEGRAM")

try:
    import requests as _req
    REQ_OK = True
except ImportError:
    REQ_OK = False

try:
    import cv2
    CV2_OK = True
except ImportError:
    CV2_OK = False


# ─── Keyboards ────────────────────────────────────────────────────────────────
KB_MAIN = {
    "inline_keyboard": [
        [{"text": "📊 Status",      "callback_data": "status"},
         {"text": "❤️ Health",      "callback_data": "health"}],
        [{"text": "📷 Snapshot",    "callback_data": "snapshot"},
         {"text": "📡 RF Info",     "callback_data": "rf_info"}],
        [{"text": "🔒 ARM",         "callback_data": "arm"},
         {"text": "🔓 DISARM",      "callback_data": "disarm"}],
        [{"text": "⚡ JAM ON",      "callback_data": "jam_on"},
         {"text": "🛑 JAM OFF",     "callback_data": "jam_off"}],
        [{"text": "🔄 360° Sweep",  "callback_data": "sweep"},
         {"text": "📋 Logs",        "callback_data": "logs"}],
        [{"text": "🎯 Detections",  "callback_data": "detections"},
         {"text": "🗺️ Position",    "callback_data": "position"}],
    ]
}
KB_CONFIRM_JAM = {
    "inline_keyboard": [[
        {"text": "✅ Yes, JAM NOW", "callback_data": "jam_confirm"},
        {"text": "❌ Cancel",       "callback_data": "jam_cancel"},
    ]]
}
KB_BACK = {
    "inline_keyboard": [[
        {"text": "◀ Back to Menu", "callback_data": "menu"},
    ]]
}


# ─── Helpers ──────────────────────────────────────────────────────────────────
def _bar(value: float, max_val: float = 100, width: int = 10,
         warn: float = 70, crit: float = 90) -> str:
    pct    = min(value / max(max_val, 1) * 100, 100)
    filled = int(pct / 100 * width)
    bar    = "█" * filled + "░" * (width - filled)
    icon   = "🔴" if pct >= crit else "🟡" if pct >= warn else "🟢"
    return f"{icon} [{bar}] {pct:.0f}%"

def _uptime_str(seconds: int) -> str:
    td = timedelta(seconds=int(seconds))
    return str(td).split(".")[0]


# ─── Bot ──────────────────────────────────────────────────────────────────────
class TelegramBot:
    def __init__(self, cfg: dict, state):
        self.state  = state
        self._stop  = threading.Event()
        
        self.token         = "8247659793:AAFWZoYg9MPrOO-_L99U9XXbh9GLA7mKDvs"
        self.api           = f"https://api.telegram.org/bot{self.token}"
        self.allowed_users = [5022244123, 1124839220]
        self.enabled       = True
        self._last_update_id = 0

        self.alert_cooldown = 15 
        self._last_alert: dict[str, float] = {}
        
        self.stream_url = cfg.get("camera", {}).get("stream_url", "")
        
        log.info(f"[TELEGRAM] Bot Manual-Init Ready | users={self.allowed_users}")

    # ─── Startup ──────────────────────────────────────────────────────────────
    def _register_commands(self):
        commands = [
            {"command": "start",       "description": "🛡 Main menu"},
            {"command": "status",      "description": "📊 System status"},
            {"command": "health",      "description": "❤️ Vitals"},
            {"command": "snapshot",    "description": "📷 Camera snapshot"},
            {"command": "rf_info",     "description": "📡 RF spectrum"},
            {"command": "arm",         "description": "🔒 Arm system"},
            {"command": "disarm",      "description": "🔓 Disarm system"},
            {"command": "sweep",       "description": "🔄 360° sweep"},
            {"command": "logs",        "description": "📋 Recent logs"},
            {"command": "detections",  "description": "🎯 Detection history"},
        ]
        try:
            _req.post(f"{self.api}/setMyCommands",
                      json={"commands": commands}, timeout=10,
                      proxies={"http": None, "https": None})
        except Exception:
            pass

    # ─── Main Loop ────────────────────────────────────────────────────────────
    def run(self):
        if not self.enabled:
            log.info("[TELEGRAM] Not enabled — skipping")
            return

        log.info("[TELEGRAM] Starting...")

        # Quick connectivity test
        try:
            r = _req.get(f"{self.api}/getMe", timeout=8,
                         proxies={"http": None, "https": None})
            if r.ok:
                info = r.json().get("result", {})
                log.info(f"[TELEGRAM] ✔ @{info.get('username','?')}")
            else:
                log.error(f"[TELEGRAM] HTTP {r.status_code} — check token")
        except Exception as e:
            log.warning(f"[TELEGRAM] No connection: {e}")

        self._register_commands()

        # Boot message - Official Project Title
        self._send_to_all(
            "🛡 *Advanced System for Drone Detection, Tracking, and Neutralization*\n"
            "━━━━━━━━━━━━━━━━━━━━\n"
            "Horus University - ECE Dept.",
            reply_markup=KB_MAIN,
            parse_mode="Markdown"
        )

        last_alert_flush = time.time()

        while not self._stop.is_set():
            try:
                # Poll commands
                updates = self._get_updates()
                for upd in updates:
                    if "message" in upd:
                        self._handle_message(upd["message"])
                    elif "callback_query" in upd:
                        self._handle_callback(upd["callback_query"])

                # Flush alerts (every 3s)
                now = time.time()
                if now - last_alert_flush >= 3.0:
                    self._flush_alerts()
                    last_alert_flush = now

                time.sleep(0.8)

            except Exception as e:
                log.error(f"[TELEGRAM] Loop: {e}")
                time.sleep(5)

    # ─── Updates ──────────────────────────────────────────────────────────────
    def _get_updates(self) -> list:
        try:
            r = _req.get(
                f"{self.api}/getUpdates",
                params={"offset": self._last_update_id + 1, "timeout": 5},
                timeout=10,
                proxies={"http": None, "https": None}
            )
            if r.ok:
                res = r.json().get("result", [])
                if res:
                    self._last_update_id = res[-1]["update_id"]
                return res
            elif r.status_code == 409:
                log.warning("[TELEGRAM] 409 — another instance running")
                time.sleep(5)
            elif r.status_code == 401:
                log.error("[TELEGRAM] 401 — invalid token")
        except _req.exceptions.ConnectionError:
            log.debug("[TELEGRAM] No internet — WiFi ok?")
        except Exception as e:
            log.debug(f"[TELEGRAM] getUpdates: {e}")
        return []

    # ─── Message / Callback ───────────────────────────────────────────────────
    def _handle_message(self, msg: dict):
        chat_id = msg.get("chat", {}).get("id")
        user_id = msg.get("from", {}).get("id")
        text    = msg.get("text", "").strip().lower()

        if not chat_id:
            return
        if self.allowed_users and user_id not in self.allowed_users:
            self._send(chat_id, "⛔ Access denied.")
            return

        cmd_map = {
            "/start":      lambda: self._send_menu(chat_id),
            "/menu":       lambda: self._send_menu(chat_id),
            "/status":     lambda: self._action_status(chat_id),
            "/health":     lambda: self._action_health(chat_id),
            "/snapshot":   lambda: self._action_snapshot(chat_id),
            "/rf_info":    lambda: self._action_rf_info(chat_id),
            "/arm":        lambda: self._action_arm(chat_id),
            "/disarm":     lambda: self._action_disarm(chat_id),
            "/sweep":      lambda: self._action_sweep(chat_id),
            "/logs":       lambda: self._action_logs(chat_id),
            "/detections": lambda: self._action_detections(chat_id),
        }
        fn = cmd_map.get(text.split()[0] if text else "")
        if fn:
            fn()
        else:
            self._send_menu(chat_id)

    def _handle_callback(self, cb: dict):
        chat_id = cb.get("message", {}).get("chat", {}).get("id")
        user_id = cb.get("from", {}).get("id")
        data    = cb.get("data", "")
        cb_id   = cb.get("id")

        # Answer immediately to remove spinner
        try:
            _req.post(f"{self.api}/answerCallbackQuery",
                      json={"callback_query_id": cb_id},
                      timeout=5,
                      proxies={"http": None, "https": None})
        except Exception:
            pass

        if self.allowed_users and user_id not in self.allowed_users:
            return

        actions = {
            "menu":        lambda: self._send_menu(chat_id),
            "status":      lambda: self._action_status(chat_id),
            "health":      lambda: self._action_health(chat_id),
            "snapshot":    lambda: self._action_snapshot(chat_id),
            "rf_info":     lambda: self._action_rf_info(chat_id),
            "arm":         lambda: self._action_arm(chat_id),
            "disarm":      lambda: self._action_disarm(chat_id),
            "jam_on":      lambda: self._action_jam_prompt(chat_id),
            "jam_confirm": lambda: self._action_jam_on(chat_id),
            "jam_cancel":  lambda: self._send_menu(chat_id, "❌ Cancelled."),
            "jam_off":     lambda: self._action_jam_off(chat_id),
            "sweep":       lambda: self._action_sweep(chat_id),
            "logs":        lambda: self._action_logs(chat_id),
            "detections":  lambda: self._action_detections(chat_id),
            "position":    lambda: self._action_position(chat_id),
        }
        fn = actions.get(data)
        if fn:
            fn()

    # ─── Alert Flusher ────────────────────────────────────────────────────────
    def _flush_alerts(self):
        alerts = self.state.pop_alerts()
        for alert in alerts:
            msg = alert.get("message", "")
            if not msg:
                continue

            alert_type = (
                "DETECT" if "DRONE DETECTED" in msg else
                "JAM"    if "JAMMING" in msg else
                "LOST"   if "lost" in msg.lower() else
                "OTHER"
            )

            now  = time.time()
            last = self._last_alert.get(alert_type, 0)
            if now - last < self.alert_cooldown:
                continue
            self._last_alert[alert_type] = now

            # Drone detection → send threat card with snapshot
            if "DRONE DETECTED" in msg:
                self._send_threat_card()
            else:
                self._send_to_all(f"🔔 {msg}")

    # ─── Actions ─────────────────────────────────────────────────────────────
    def _send_menu(self, chat_id: int, extra: str = ""):
        d   = self.state.to_dict()
        tgt = d.get("active_target")
        threat = (f"🎯 THREAT IDENTIFIED: {tgt['source']} @ {tgt.get('freq_mhz',0):.0f}MHz"
                  if tgt else "✅ SCANNING: NO ACTIVE THREATS")
        arm_str = "🔒 SYSTEM ARMED" if d.get("system_armed") else "🔓 SYSTEM DISARMED"
        jam_str = "  |  ⚡ JAMMING ACTIVE" if d.get("jamming_active") else ""

        text = (
            f"📡 *SENTINEL COMMAND & CONTROL INTERFACE*\n"
            f"{'━'*22}\n"
            f"{threat}\n"
            f"{arm_str}{jam_str}\n"
            f"🎞 FEED: {d['fps']:.0f} FPS  |  ⏱ UPTIME: {_uptime_str(d['uptime_sec'])}"
        )
        if extra:
            text += f"\n\n_{extra}_"
        self._send(chat_id, text, reply_markup=KB_MAIN, parse_mode="Markdown")

    def _action_status(self, chat_id: int):
        d   = self.state.to_dict()
        v   = d.get("vitals", {})
        tgt = d.get("active_target")

        rf_  = "🟢" if d["rf_online"]     else "🔴"
        cam_ = "🟢" if d["camera_online"] else "🔴"
        mot_ = "🟢" if d["motors_online"] else "🔴"

        tgt_block = ""
        if tgt:
            tgt_block = (
                f"\n━━━━━━━━━━━━━━━━━━\n"
                f"🚨 *ACTIVE THREAT*\n"
                f"  Source:  `{tgt.get('source','?')}`\n"
                f"  Band:    `{tgt.get('band','?')}`\n"
                f"  Freq:    `{tgt.get('freq_mhz',0):.1f} MHz`\n"
                f"  Signal:  `{tgt.get('power_dbm',0):.1f} dBm`\n"
                f"  Conf:    `{tgt.get('confidence',0)*100:.0f}%`\n"
            )
            if tgt.get("range_m"):
                tgt_block += f"  Range:   `~{tgt['range_m']:.0f} m`\n"
        else:
            tgt_block = "\n✅ *No Active Threats*\n"

        msg = (
            f"📊 *SYSTEM STATUS*\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"⏱ Uptime: `{_uptime_str(d['uptime_sec'])}`\n"
            f"🎞 FPS:   `{d['fps']:.1f}`\n"
            f"\n📡 *Modules*\n"
            f"  {rf_} RF Analyzer\n"
            f"  {cam_} Optical (25x)\n"
            f"  {mot_} Motors\n"
            f"\n🛡 *State*\n"
            f"  {'🔒 ARMED' if d['system_armed'] else '🔓 DISARMED'}\n"
            f"  {'⚡ JAMMING' if d['jamming_active'] else '🛑 Jammer Standby'}\n"
            f"\n💻 *Vitals*\n"
            f"  CPU `{v.get('cpu_percent',0):.0f}%`  "
            f"RAM `{v.get('ram_percent',0):.0f}%`  "
            f"Temp `{v.get('cpu_temp_c',0):.1f}°C`\n"
            f"{tgt_block}"
        )
        self._send(chat_id, msg, reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_health(self, chat_id: int):
        v = self.state.vitals or {}
        if not v:
            self._send(chat_id, "⚠️ Vitals not ready yet", reply_markup=KB_BACK)
            return
        cpu  = v.get("cpu_percent", 0)
        ram  = v.get("ram_percent", 0)
        temp = v.get("cpu_temp_c", 0)
        disk = v.get("disk_percent", 0)
        msg = (
            f"❤️ *SYSTEM HEALTH*\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"🖥 CPU\n  {_bar(cpu)}\n\n"
            f"🧠 RAM  `{v.get('ram_used_mb',0):.0f}/{v.get('ram_total_mb',8192):.0f} MB`\n"
            f"  {_bar(ram)}\n\n"
            f"🌡 Temp  `{temp:.1f}°C` {'⚠️' if temp>70 else '✅'}\n"
            f"  {_bar(temp, 90, warn=65, crit=80)}\n\n"
            f"💾 Disk\n  {_bar(disk)}\n\n"
            f"🌐 Net ↑`{v.get('net_sent_mb',0):.1f}`MB "
            f"↓`{v.get('net_recv_mb',0):.1f}`MB"
        )
        self._send(chat_id, msg, reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_snapshot(self, chat_id: int):
        self._send(chat_id, "📷 Capturing...")
        img = self._capture_frame()
        if img:
            self._send_photo(chat_id, img, "📷 Live Tactical View — Counter-UAS System")
            self._send_menu(chat_id)
        else:
            self._send(chat_id, "❌ Camera offline or stream unavailable",
                       reply_markup=KB_BACK)

    def _action_rf_info(self, chat_id: int):
        d    = self.state.to_dict()
        dets = d.get("rf_detections", [])
        status = "🟢 Online" if d["rf_online"] else "🔴 Offline"
        if not dets:
            msg = (f"📡 *RF MONITOR*\n━━━━━━━━━━━━━━━━━━\n"
                   f"Status: {status}\nBands: 2.4GHz + 5.8GHz\n\nNo detections yet.")
        else:
            lines = []
            for det in reversed(dets[-5:]):
                ts   = det.get("timestamp","")[-8:]
                band = det.get("band","?").replace("DRONE_","")
                freq = det.get("freq_mhz",0)
                pwr  = det.get("power_dbm",0)
                lines.append(f"  `{ts}` {band} `{freq:.0f}MHz` `{pwr:.1f}dBm`")
            msg = (f"📡 *RF MONITOR*\n━━━━━━━━━━━━━━━━━━\n"
                   f"Status: {status}\nTotal: `{len(dets)}`\n\n"
                   f"*Last detections:*\n" + "\n".join(lines))
        self._send(chat_id, msg, reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_arm(self, chat_id: int):
        self.state.update(system_armed=True)
        self._send(chat_id, "🔒 *ARMED* — Auto-jam enabled on detection.",
                   reply_markup=KB_MAIN, parse_mode="Markdown")

    def _action_disarm(self, chat_id: int):
        self.state.update(system_armed=False, jamming_active=False)
        self._send(chat_id, "🔓 *DISARMED* — Monitoring continues.",
                   reply_markup=KB_MAIN, parse_mode="Markdown")

    def _action_jam_prompt(self, chat_id: int):
        self._send(chat_id,
                   "⚡ *Confirm Jamming?*\n⚠️ Ensure legal clearance first.",
                   reply_markup=KB_CONFIRM_JAM, parse_mode="Markdown")

    def _action_jam_on(self, chat_id: int):
        self.state.update(jamming_active=True)
        tgt  = self.state.active_target
        freq = f" @ {tgt['freq_mhz']:.1f} MHz" if tgt and tgt.get("freq_mhz") else ""
        self._send(chat_id, f"⚡ *JAMMING ACTIVE*{freq}",
                   reply_markup=KB_MAIN, parse_mode="Markdown")

    def _action_jam_off(self, chat_id: int):
        self.state.update(jamming_active=False)
        self._send(chat_id, "🛑 Jamming stopped.", reply_markup=KB_MAIN)

    def _action_sweep(self, chat_id: int):
        self.state.update(active_target=None)
        self._send(chat_id, "🔄 *360° Sweep initiated*",
                   reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_logs(self, chat_id: int):
        log_dir = Path("logs")
        logs = sorted(log_dir.glob("c_uas_*.log"),
                      key=lambda f: f.stat().st_mtime, reverse=True)
        if not logs:
            self._send(chat_id, "📋 No logs found.", reply_markup=KB_BACK)
            return
        with open(logs[0]) as f:
            lines = f.readlines()[-20:]
        important = [l.rstrip() for l in lines
                     if any(kw in l for kw in ["ERROR","WARNING","DRONE","JAM","DETECT"])]
        display = important[-8:] if important else [l.rstrip() for l in lines[-8:]]
        text = "📋 *Recent Logs*\n```\n" + "\n".join(display) + "\n```"
        self._send(chat_id, text[:4090], reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_detections(self, chat_id: int):
        dets = self.state.to_dict().get("rf_detections", [])
        if not dets:
            self._send(chat_id, "🎯 No detections logged yet.", reply_markup=KB_BACK)
            return
        lines = []
        for i, det in enumerate(reversed(dets[-8:]), 1):
            ts   = det.get("timestamp","")[-8:] if det.get("timestamp") else "--"
            band = det.get("band","?").replace("DRONE_","")
            freq = det.get("freq_mhz",0)
            pwr  = det.get("power_dbm",0)
            lines.append(f"`{i}.` `{ts}` {band} `{freq:.0f}MHz` `{pwr:.0f}dBm`")
        msg = (f"🎯 *Detection Log* ({len(dets)} total)\n━━━━━━━━━━━━━━━━━━\n"
               + "\n".join(lines))
        self._send(chat_id, msg, reply_markup=KB_BACK, parse_mode="Markdown")

    def _action_position(self, chat_id: int):
        tgt = self.state.active_target
        if not tgt:
            self._send(chat_id, "🗺️ No active target.", reply_markup=KB_BACK)
            return
        lines = [f"Source: `{tgt.get('source','?')}`"]
        if tgt.get("azimuth_deg")   is not None: lines.append(f"Azimuth:   `{tgt['azimuth_deg']:.1f}°`")
        if tgt.get("elevation_deg") is not None: lines.append(f"Elevation: `{tgt['elevation_deg']:.1f}°`")
        if tgt.get("range_m")       is not None: lines.append(f"Range:     `~{tgt['range_m']:.0f} m`")
        msg = "🗺️ *Target Position*\n━━━━━━━━━━━━━━━━━━\n" + "\n".join(lines)
        self._send(chat_id, msg, reply_markup=KB_BACK, parse_mode="Markdown")

    # ─── Threat Card (on detection) ───────────────────────────────────────────
    def _send_threat_card(self):
        tgt = self.state.active_target
        if not tgt:
            return
        d   = self.state.to_dict()
        v   = d.get("vitals", {})
        freq = tgt.get("freq_mhz", 0)
        pwr  = tgt.get("power_dbm", 0)
        conf = tgt.get("confidence", 0)
        rng  = tgt.get("range_m")
        rng_line = f"\n📏 Range: `~{rng:.0f}m`" if rng else ""
        level = "🔴 HIGH" if pwr > -65 else "🟡 MEDIUM" if pwr > -78 else "🟢 LOW"

        msg = (
            f"🚨 *DRONE DETECTED*\n"
            f"{'═'*22}\n"
            f"📡 Band:   `{tgt.get('band','?')}`\n"
            f"📶 Freq:   `{freq:.1f} MHz`\n"
            f"💪 Signal: `{pwr:.1f} dBm`\n"
            f"🎯 Conf:   `{conf*100:.0f}%`{rng_line}\n"
            f"⚠️ Level:  {level}\n"
            f"{'─'*22}\n"
            f"🖥 CPU `{v.get('cpu_percent',0):.0f}%`  "
            f"🌡 `{v.get('cpu_temp_c',0):.1f}°C`\n"
            f"⚡ Jammer: {'ACTIVE' if d['jamming_active'] else 'STANDBY'}"
        )
        img = self._capture_frame()
        if img:
            self._send_photo_to_all(img, caption=msg, parse_mode="Markdown")
        else:
            self._send_to_all(msg, reply_markup=KB_MAIN, parse_mode="Markdown")

    # ─── Camera Capture ───────────────────────────────────────────────────────
    def _capture_frame(self) -> Optional[bytes]:
        try:
            from camera_tracker import FrameBuffer
            buf = FrameBuffer.get_instance()
            if buf is None: return None
            
            ret, frame = buf.read() 
            if ret and frame is not None:
            
                ts = datetime.now().strftime("%H:%M:%S")
                cv2.putText(frame, f"SENTINEL SNAP | {ts}", (10, 30), 
                            cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 255, 0), 2)
                _, enc = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                return enc.tobytes()
        except Exception as e:
            log.debug(f"[TELEGRAM] capture error: {e}")
        return None

    # ─── API Helpers ──────────────────────────────────────────────────────────
    def _send(self, chat_id: int, text: str,
              reply_markup=None, parse_mode: str = None):
        try:
            payload = {"chat_id": chat_id, "text": text}
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if reply_markup:
                payload["reply_markup"] = json.dumps(reply_markup)
            r = _req.post(f"{self.api}/sendMessage", json=payload,
                          timeout=12,
                          proxies={"http": None, "https": None})
            if r.status_code == 401:
                log.error("[TELEGRAM] 401 — Invalid token")
            elif r.status_code == 403:
                log.warning(f"[TELEGRAM] 403 — Bot blocked by {chat_id}")
        except Exception as e:
            log.debug(f"[TELEGRAM] send: {e}")

    def _send_photo(self, chat_id: int, img_bytes: bytes,
                    caption: str = "", parse_mode: str = None):
        try:
            data = {"chat_id": chat_id, "caption": caption}
            if parse_mode:
                data["parse_mode"] = parse_mode
            _req.post(f"{self.api}/sendPhoto",
                      data=data,
                      files={"photo": ("snap.jpg", img_bytes, "image/jpeg")},
                      timeout=20,
                      proxies={"http": None, "https": None})
        except Exception as e:
            log.debug(f"[TELEGRAM] sendPhoto: {e}")

    def _send_to_all(self, text: str, reply_markup=None, parse_mode: str = None):
        for uid in self.allowed_users:
            self._send(uid, text, reply_markup=reply_markup, parse_mode=parse_mode)

    def _send_photo_to_all(self, img_bytes: bytes,
                           caption: str = "", parse_mode: str = None):
        for uid in self.allowed_users:
            self._send_photo(uid, img_bytes, caption, parse_mode)

    def stop(self):
        self._stop.set()
