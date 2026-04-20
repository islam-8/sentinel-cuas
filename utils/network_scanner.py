#!/usr/bin/env python3
"""
NETWORK SCANNER MODULE
Auto-discovers Hikvision cameras and other devices on LAN.

Features:
  - ARP scan for all devices on subnet
  - Hikvision SADP protocol discovery (UDP 37020)
  - ONVIF WS-Discovery
  - Port scan for RTSP (554) and HTTP (80/8080)
  - Auto-update config.yaml with found camera IP

Usage:
  python3 network_scanner.py             # Scan and print results
  python3 network_scanner.py --update    # Update config.yaml with first found camera
  python3 network_scanner.py --subnet 192.168.0.0/24
"""

import socket
import struct
import time
import logging
import threading
import ipaddress
import subprocess
import argparse
import yaml
from typing import List, Optional
from pathlib import Path

log = logging.getLogger("NETSCAN")

GREEN = "\033[32m"; YELLOW = "\033[33m"; CYAN = "\033[36m"; RST = "\033[0m"; BOLD = "\033[1m"


class DeviceInfo:
    def __init__(self, ip: str):
        self.ip     = ip
        self.mac    = ""
        self.vendor = ""
        self.ports  = []
        self.is_hikvision = False
        self.rtsp_url = ""
        self.model  = ""

    def __str__(self):
        tag  = f" {GREEN}[HIKVISION]{RST}" if self.is_hikvision else ""
        rtsp = f"\n    RTSP: {CYAN}{self.rtsp_url}{RST}" if self.rtsp_url else ""
        ports_str = ", ".join(str(p) for p in self.ports) if self.ports else "—"
        return (f"  {BOLD}{self.ip}{RST}{tag}\n"
                f"    MAC: {self.mac}  Vendor: {self.vendor}\n"
                f"    Open ports: {ports_str}{rtsp}")


# ─── Hikvision SADP Discovery ─────────────────────────────────────────────────
SADP_DISCOVER_MSG = bytes.fromhex(
    "484b000000000000000001000000000000000000000000000000000000000000"
    "000000000000000000000000000000000000000000000000000000000000000000"
)


def sadp_discover(timeout: float = 3.0) -> List[dict]:
    """
    Broadcast Hikvision SADP discovery packet on UDP 37020.
    Returns list of found device dicts.
    """
    devices = []
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.settimeout(timeout)
        sock.bind(("", 37020))
        sock.sendto(SADP_DISCOVER_MSG, ("255.255.255.255", 37020))

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                data, addr = sock.recvfrom(4096)
                if data and addr[0] not in [d["ip"] for d in devices]:
                    dev = {
                        "ip": addr[0],
                        "protocol": "SADP",
                        "raw": data.hex()[:40]
                    }
                    # Try to extract device type from response
                    try:
                        txt = data.decode("utf-8", errors="ignore")
                        dev["info"] = txt[:100]
                    except Exception:
                        pass
                    devices.append(dev)
                    log.info(f"[SADP] Found device: {addr[0]}")
            except socket.timeout:
                break
    except Exception as e:
        log.debug(f"[SADP] Error: {e}")
    finally:
        try:
            sock.close()
        except Exception:
            pass
    return devices


# ─── Port Scanner ─────────────────────────────────────────────────────────────
CAMERA_PORTS = [80, 443, 554, 8080, 8000, 8443, 37777]


def scan_port(ip: str, port: int, timeout: float = 0.5) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except Exception:
        return False


def scan_host(ip: str) -> DeviceInfo:
    dev = DeviceInfo(ip)
    open_ports = []

    # Scan camera-relevant ports in parallel
    results = {}
    threads = []

    def check(p):
        results[p] = scan_port(ip, p)

    for port in CAMERA_PORTS:
        t = threading.Thread(target=check, args=(port,))
        threads.append(t)
        t.start()
    for t in threads:
        t.join(timeout=1.5)

    dev.ports = [p for p in CAMERA_PORTS if results.get(p)]

    # Hikvision heuristics
    if 8000 in dev.ports or 554 in dev.ports:
        dev.is_hikvision = True  # Very likely
    if 80 in dev.ports:
        try:
            import urllib.request
            resp = urllib.request.urlopen(
                f"http://{ip}/ISAPI/System/deviceInfo",
                timeout=2
            )
            body = resp.read().decode("utf-8", errors="ignore")
            if "Hikvision" in body or "HikvisionDS" in body or "IPC" in body:
                dev.is_hikvision = True
                import re
                m = re.search(r'<model>([^<]+)</model>', body)
                if m:
                    dev.model = m.group(1)
        except Exception:
            pass

    if dev.is_hikvision and 554 in dev.ports:
        dev.rtsp_url = f"rtsp://admin:YOURPASSWORD@{ip}:554/Streaming/Channels/101"

    return dev


# ─── ARP Ping Sweep ───────────────────────────────────────────────────────────
def get_local_subnet() -> str:
    """Detect local subnet (e.g. 192.168.1.0/24)."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        local_ip = s.getsockname()[0]
        s.close()
        # Assume /24
        parts = local_ip.rsplit(".", 1)
        return f"{parts[0]}.0/24"
    except Exception:
        return "192.168.1.0/24"


def arp_scan(subnet: str) -> List[str]:
    """
    Fast host discovery via arp-scan or ping sweep fallback.
    Returns list of live IP addresses.
    """
    live = []

    # Try arp-scan first (fastest)
    try:
        result = subprocess.run(
            ["arp-scan", "--localnet", "--quiet"],
            capture_output=True, text=True, timeout=15
        )
        for line in result.stdout.splitlines():
            parts = line.split()
            if parts and re.match(r'\d+\.\d+\.\d+\.\d+', parts[0]):
                live.append(parts[0])
        if live:
            return live
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    # Fallback: parallel ping sweep
    import re
    net = ipaddress.IPv4Network(subnet, strict=False)
    hosts = list(net.hosts())
    log.info(f"[SCAN] Pinging {len(hosts)} hosts in {subnet}...")

    found_lock = threading.Lock()
    sem = threading.Semaphore(50)  # Max 50 concurrent pings

    def ping_host(ip_str):
        with sem:
            try:
                r = subprocess.run(
                    ["ping", "-c", "1", "-W", "1", ip_str],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2
                )
                if r.returncode == 0:
                    with found_lock:
                        live.append(ip_str)
            except Exception:
                pass

    threads = [threading.Thread(target=ping_host, args=(str(h),)) for h in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)

    return live


# ─── Main Scanner ─────────────────────────────────────────────────────────────
class NetworkScanner:
    def __init__(self, subnet: str = ""):
        self.subnet = subnet or get_local_subnet()
        self.devices: List[DeviceInfo] = []
        self.cameras: List[DeviceInfo] = []

    def scan(self):
        print(f"\n{BOLD}Scanning subnet: {self.subnet}{RST}")

        # 1. SADP discovery (fastest for Hikvision)
        print(f"  {CYAN}→ Hikvision SADP broadcast...{RST}", end=" ", flush=True)
        sadp_found = sadp_discover(timeout=3.0)
        sadp_ips = {d["ip"] for d in sadp_found}
        print(f"{GREEN}{len(sadp_found)} found{RST}")

        # 2. ARP/ping sweep
        print(f"  {CYAN}→ Host discovery (arp/ping)...{RST}", end=" ", flush=True)
        live_ips = arp_scan(self.subnet)
        print(f"{GREEN}{len(live_ips)} hosts alive{RST}")

        # Merge
        all_ips = list(set(live_ips) | sadp_ips)
        print(f"  {CYAN}→ Port scanning {len(all_ips)} hosts...{RST}", end=" ", flush=True)

        # 3. Port scan each host (parallel)
        scan_lock = threading.Lock()
        self.devices = []

        def scan_one(ip):
            dev = scan_host(ip)
            with scan_lock:
                self.devices.append(dev)

        threads = [threading.Thread(target=scan_one, args=(ip,)) for ip in all_ips]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        self.cameras = [d for d in self.devices if d.is_hikvision or 554 in d.ports]
        print(f"{GREEN}done{RST}")

    def print_results(self):
        print(f"\n{'─'*60}")
        print(f"  {BOLD}Scan Results{RST}")
        print(f"{'─'*60}")

        if not self.devices:
            print(f"  {YELLOW}No devices found{RST}")
            return

        print(f"\n  {BOLD}All devices ({len(self.devices)}):{RST}")
        for d in sorted(self.devices, key=lambda x: x.ip):
            print(d)

        print(f"\n  {BOLD}Cameras found ({len(self.cameras)}):{RST}")
        if self.cameras:
            for c in self.cameras:
                print(c)
        else:
            print(f"  {YELLOW}No cameras detected{RST}")
        print()

    def update_config(self, cfg_path: str = "config.yaml"):
        """Update config.yaml with the first Hikvision camera found."""
        if not self.cameras:
            print(f"{YELLOW}No camera to update config with{RST}")
            return False

        cam = self.cameras[0]
        cfg_file = Path(cfg_path)
        if not cfg_file.exists():
            print(f"{YELLOW}Config not found: {cfg_path}{RST}")
            return False

        with open(cfg_file) as f:
            cfg = yaml.safe_load(f)

        old_ip = cfg.get("camera", {}).get("ip", "")
        cfg.setdefault("camera", {})["ip"] = cam.ip

        # Update stream URL too
        user = cfg["camera"].get("username", "admin")
        pwd  = cfg["camera"].get("password", "Admin1234")
        cfg["camera"]["stream_url"] = (
            f"rtsp://{user}:{pwd}@{cam.ip}:554/Streaming/Channels/101"
        )

        with open(cfg_file, "w") as f:
            yaml.dump(cfg, f, default_flow_style=False, sort_keys=False)

        print(f"{GREEN}✔ Config updated: camera IP {old_ip} → {cam.ip}{RST}")
        return True

    def get_first_camera_ip(self) -> Optional[str]:
        return self.cameras[0].ip if self.cameras else None


if __name__ == "__main__":
    import re
    parser = argparse.ArgumentParser(description="C-UAS Network Scanner")
    parser.add_argument("--subnet", default="", help="e.g. 192.168.1.0/24")
    parser.add_argument("--update", action="store_true",
                        help="Update config.yaml with found camera IP")
    parser.add_argument("--config", default="config.yaml")
    args = parser.parse_args()

    scanner = NetworkScanner(subnet=args.subnet)
    scanner.scan()
    scanner.print_results()

    if args.update:
        scanner.update_config(args.config)
