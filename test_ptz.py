#!/usr/bin/env python3
"""
PTZ TEST — Run this on Pi before starting main system
Tests: camera reachability, PTZ movement, zoom
Usage: python3 test_ptz.py
"""
import time, requests, sys
requests.packages.urllib3.disable_warnings()

IP   = "192.168.1.64"
USER = "admin"
PASS = "es6543456"
BASE = f"http://{IP}"

auth    = requests.auth.HTTPDigestAuth(USER, PASS)
session = requests.Session()
session.auth   = auth
session.verify = False

def put(path, xml):
    try:
        r = session.put(f"{BASE}{path}", data=xml.encode(),
                        headers={"Content-Type":"application/xml"}, timeout=4)
        return r.status_code, r.text[:80]
    except Exception as e:
        return 0, str(e)

def move(pan=0.0, tilt=0.0, zoom=0.0):
    xml = (f'<?xml version="1.0" encoding="UTF-8"?>'
           f'<PTZData version="2.0" xmlns="http://www.isapi.org/ver20/XMLSchema">'
           f'<pan>{int(pan * 100)}</pan>'  # تحويل الـ Speed لـ Integer من -100 لـ 100
           f'<tilt>{int(tilt * 100)}</tilt>'
           f'<zoom>{int(zoom * 100)}</zoom>'
           f'</PTZData>')
    return put("/ISAPI/PTZCtrl/channels/1/continuous", xml)

print("\n=== PTZ DIAGNOSTIC ===\n")

# 1. Ping camera
print(f"[1] Camera at {IP}...")
try:
    r = session.get(f"{BASE}/ISAPI/System/deviceInfo", timeout=4)
    if r.ok:
        import re
        m = re.search(r'<model>([^<]+)</model>', r.text)
        print(f"    ✔ Online | Model: {m.group(1) if m else 'unknown'}")
    else:
        print(f"    ✘ HTTP {r.status_code} — check IP/password")
        sys.exit(1)
except Exception as e:
    print(f"    ✘ Cannot reach camera: {e}")
    sys.exit(1)

# 2. Test PTZ right
print("\n[2] PTZ: pan RIGHT for 1s...")
code, resp = move(pan=0.3)
print(f"    HTTP {code} | {resp}")
time.sleep(1.0)

# 3. Stop
print("[3] PTZ: STOP...")
code, resp = move(pan=0.0)
print(f"    HTTP {code} | {resp}")
time.sleep(0.5)

# 4. PTZ left
print("[4] PTZ: pan LEFT for 1s...")
code, resp = move(pan=-0.3)
print(f"    HTTP {code} | {resp}")
time.sleep(1.0)
move(0,0,0)

# 5. Tilt up
print("\n[5] PTZ: tilt UP for 0.5s...")
code, resp = move(tilt=0.3)
print(f"    HTTP {code} | {resp}")
time.sleep(0.5)
move(0,0,0)

# 6. Zoom in
print("\n[6] PTZ: ZOOM IN 0.5s...")
code, resp = move(zoom=0.5)
print(f"    HTTP {code} | {resp}")
time.sleep(0.5)
move(0,0,0)
time.sleep(0.3)

# 7. Zoom out
print("[7] PTZ: ZOOM OUT 0.5s...")
code, resp = move(zoom=-0.5)
print(f"    HTTP {code} | {resp}")
time.sleep(0.5)
move(0,0,0)

print("\n=== RESULT ===")
print("✔ If camera moved → PTZ working, system will track correctly")
print("✘ If camera did NOT move → check:")
print("   1. Camera PTZ enabled in settings")
print("   2. Login correct (admin / es6543456)")
print("   3. Try ONVIF: http://192.168.1.64/onvif/device_service")
