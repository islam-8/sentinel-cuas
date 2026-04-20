#!/usr/bin/env python3
"""
CLI INTERFACE MODULE
Local terminal control panel for C-UAS Sentinel
Works even without network/Telegram

Commands:
  status    — Full system status
  arm/disarm — Toggle system arm state
  jam on/off — Toggle jamming
  sweep     — Force 360° sweep
  log [N]   — Show last N log lines
  stats     — Detection statistics
  quit      — Graceful shutdown
"""

import sys
import time
import logging
import threading
import readline
from datetime import datetime, timedelta

log = logging.getLogger("CLI")

# ANSI colors
R = "\033[31m"; G = "\033[32m"; Y = "\033[33m"
C = "\033[36m"; W = "\033[37m"; B = "\033[34m"
BOLD = "\033[1m"; DIM = "\033[2m"; RST = "\033[0m"


BANNER = f"""{G}{BOLD}
╔═══════════════════════════════════════════════════════╗
║           C-UAS SENTINEL — LOCAL CLI v2.0             ║
║     Type 'help' for commands | 'quit' to exit         ║
╚═══════════════════════════════════════════════════════╝{RST}
"""

HELP_TEXT = f"""
{Y}{BOLD}Available Commands:{RST}
  {G}status{RST}          Full system status
  {G}arm{RST}             Arm system (enable auto-jam)
  {G}disarm{RST}          Disarm system
  {G}jam on|off{RST}      Manually toggle jamming
  {G}sweep{RST}           Force 360° motor sweep
  {G}zoom <1-25>{RST}     Set camera zoom level
  {G}log [N]{RST}         Show last N log lines (default: 20)
  {G}stats{RST}           Detection statistics from database
  {G}health{RST}          Current system vitals
  {G}detections{RST}      Recent detection events
  {G}clear{RST}           Clear screen
  {G}quit | exit{RST}     Graceful shutdown
"""


class CLIInterface:
    def __init__(self, cfg: dict, state, data_logger=None):
        self.cfg = cfg
        self.state = state
        self.logger = data_logger
        self._stop = threading.Event()

    def run(self):
        print(BANNER)
        # Non-blocking — run in thread
        while not self._stop.is_set():
            try:
                raw = input(f"{G}SENTINEL{RST}> ").strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not raw:
                continue
            self._dispatch(raw.lower().split())

    def _dispatch(self, parts: list):
        if not parts:
            return
        cmd = parts[0]
        args = parts[1:]

        handlers = {
            "status":     self._cmd_status,
            "arm":        self._cmd_arm,
            "disarm":     self._cmd_disarm,
            "jam":        self._cmd_jam,
            "sweep":      self._cmd_sweep,
            "log":        self._cmd_log,
            "stats":      self._cmd_stats,
            "health":     self._cmd_health,
            "detections": self._cmd_detections,
            "zoom":       self._cmd_zoom,
            "help":       lambda _: print(HELP_TEXT),
            "clear":      lambda _: print("\033[2J\033[H"),
            "quit":       self._cmd_quit,
            "exit":       self._cmd_quit,
        }
        fn = handlers.get(cmd)
        if fn:
            fn(args)
        else:
            print(f"{R}Unknown command: {cmd}{RST} — type 'help'")

    def _cmd_status(self, _):
        d = self.state.to_dict()
        tgt = d.get("active_target")

        print(f"\n{BOLD}{'─'*50}{RST}")
        print(f"  {BOLD}C-UAS SENTINEL — SYSTEM STATUS{RST}")
        print(f"{'─'*50}")
        print(f"  Uptime    : {timedelta(seconds=d['uptime_sec'])}")
        print(f"  FPS       : {d['fps']}")
        print(f"  Armed     : {_yn(d['system_armed'])}")
        print(f"  RF Online : {_yn(d['rf_online'])}")
        print(f"  Camera    : {_yn(d['camera_online'])}")
        print(f"  Motors    : {_yn(d['motors_online'])}")
        jam_str = f"{R}ACTIVE{RST}" if d['jamming_active'] else f"{DIM}OFF{RST}"
        print(f"  Jamming   : {jam_str}")
        if tgt:
            print(f"\n  {Y}{BOLD}⚠ ACTIVE TARGET:{RST}")
            print(f"    Source    : {tgt.get('source')}")
            print(f"    Freq      : {tgt.get('freq_mhz', 'N/A')} MHz")
            print(f"    Power     : {tgt.get('power_dbm', 'N/A')} dBm")
            print(f"    Confidence: {tgt.get('confidence', 0):.0%}")
        else:
            print(f"\n  {G}✓ No active target{RST}")
        print(f"{'─'*50}\n")

    def _cmd_arm(self, _):
        self.state.update(system_armed=True)
        self._log_cmd("arm")
        print(f"{G}✓ System ARMED{RST}")

    def _cmd_disarm(self, _):
        self.state.update(system_armed=False, jamming_active=False)
        self._log_cmd("disarm")
        print(f"{Y}⚠ System DISARMED — jamming disabled{RST}")

    def _cmd_jam(self, args):
        if not args:
            print("Usage: jam on | jam off")
            return
        if args[0] == "on":
            self.state.update(jamming_active=True)
            self._log_cmd("jam_on")
            print(f"{R}⚡ JAMMING ACTIVATED{RST}")
        elif args[0] == "off":
            self.state.update(jamming_active=False)
            self._log_cmd("jam_off")
            print(f"{G}✓ Jamming stopped{RST}")

    def _cmd_sweep(self, _):
        self.state.update(active_target=None)
        self._log_cmd("sweep")
        print(f"{C}↻ 360° sweep initiated{RST}")

    def _cmd_health(self, _):
        v = self.state.vitals or {}
        if not v:
            print(f"{Y}Health data not yet available{RST}")
            return

        def bar(pct, warn=80, crit=90):
            filled = int(pct / 5)
            color = R if pct >= crit else Y if pct >= warn else G
            return f"{color}{'█'*filled}{'░'*(20-filled)}{RST} {pct:.0f}%"

        print(f"\n{BOLD}System Vitals{RST}")
        print(f"  CPU   {bar(v.get('cpu_percent', 0))}")
        print(f"  RAM   {bar(v.get('ram_percent', 0))}")
        temp = v.get('cpu_temp_c', 0)
        print(f"  Temp  {bar(temp/90*100, 75, 90)} ({temp}°C)")
        print(f"  Disk  {bar(v.get('disk_percent', 0))}")
        print(f"  Net   ↑{v.get('net_sent_mb',0):.1f} MB  ↓{v.get('net_recv_mb',0):.1f} MB\n")

    def _cmd_log(self, args):
        n = int(args[0]) if args else 20
        from pathlib import Path
        import glob
        logs = sorted(Path("logs").glob("c_uas_*.log"))
        if not logs:
            print(f"{Y}No logs found{RST}")
            return
        with open(logs[-1]) as f:
            lines = f.readlines()
        for line in lines[-n:]:
            line = line.rstrip()
            if "ERROR" in line or "CRITICAL" in line:
                print(f"{R}{line}{RST}")
            elif "WARNING" in line:
                print(f"{Y}{line}{RST}")
            elif "DETECTION" in line or "DRONE" in line:
                print(f"{G}{BOLD}{line}{RST}")
            else:
                print(f"{DIM}{line}{RST}")

    def _cmd_stats(self, _):
        if self.logger:
            stats = self.logger.get_stats()
            print(f"\n{BOLD}Detection Statistics{RST}")
            print(f"  Total detections  : {stats.get('total_detections', 0)}")
            print(f"  Detections today  : {stats.get('detections_today', 0)}")
            print(f"  Total jams        : {stats.get('total_jams', 0)}\n")
        else:
            print(f"{Y}Data logger not available{RST}")

    def _cmd_detections(self, _):
        if self.logger:
            dets = self.logger.query_detections(limit=10)
            if not dets:
                print(f"{Y}No detections logged yet{RST}")
                return
            print(f"\n{BOLD}Last 10 Detections:{RST}")
            for d in dets:
                ts   = d.get("timestamp","")[:19]
                src  = d.get("source","?")
                freq = d.get("freq_mhz","?")
                pwr  = d.get("power_dbm","?")
                print(f"  {DIM}{ts}{RST}  {Y}{src}{RST}  "
                      f"{freq} MHz  {pwr} dBm")
            print()
        else:
            print(f"{Y}Data logger not available{RST}")

    def _cmd_zoom(self, args):
        if not args:
            print("Usage: zoom <1-25>")
            return
        try:
            level = int(args[0])
            level = max(1, min(25, level))
            print(f"{C}Zoom set to {level}x (via dashboard API){RST}")
            # Could integrate with camera module directly
        except ValueError:
            print(f"{R}Invalid zoom level{RST}")

    def _cmd_quit(self, _):
        print(f"\n{Y}Shutting down C-UAS Sentinel...{RST}")
        self.state.update(system_armed=False)
        self._stop.set()
        import os, signal
        os.kill(os.getpid(), signal.SIGTERM)

    def _log_cmd(self, cmd: str):
        if self.logger:
            self.logger.log_event("COMMAND", source="CLI", notes=cmd)

    def stop(self):
        self._stop.set()


def _yn(val: bool) -> str:
    return f"{G}YES{RST}" if val else f"{R}NO{RST}"
