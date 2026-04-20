# C-UAS SENTINEL — Patch Report
## Session: April 16, 2026 | Engineer: Islam Ismail

---

## ❌ Problems Found → ✅ Fixes Applied

### 1. RF Simulation Spam → Telegram Flooding
**Problem:** When HTOOL-SA hardware not connected, simulation mode was
generating fake detections every ~20 seconds and sending them to Telegram.

**Fix in `rf_monitor.py`:**
- Added `simulation_silent: true` flag in config
- Silent mode returns pure noise floor (−98 dBm ± 1.5) — NEVER crosses threshold
- No fake detections, no fake Telegram alerts
- Hardware connected → real scans as normal
- Config key: `rf.simulation_silent: true`

**Config addition:**
```yaml
rf:
  simulation_silent: true   # true = silent fallback, false = active sim for lab
```

---

### 2. FPS Dropping to 2-8 (Pi 5 Overload)
**Problem:** Requesting 120 FPS from 1920×1080 main stream while running
YOLO inference on every frame — Pi 5 CPU hit 96%+, thermal throttle.

**Fixes applied:**

**`config.yaml`:**
```yaml
camera:
  channel: 102               # Sub-stream instead of 101
  stream_url: rtsp://...Channels/102   # 640x480
  fps: 30                    # Realistic target
  frame_skip: 2              # ML only on every 2nd frame
  buffer_size: 2             # Minimal latency buffer
system:
  fps_target: 30             # Honest target
```

**`camera_tracker.py`:**
- `_open_stream()` now sets `CAP_PROP_FRAME_WIDTH=640, HEIGHT=480`
- Added `do_ml = (frame_count % frame_skip == 0)` gate
- YOLO inference and Phase 1/2 detection only runs when `do_ml=True`
- Every frame still reads/displays — only ML skips

**Expected improvement:** 8 FPS → 25-35 FPS on Pi 5

---

### 3. Telegram Bot (1/10 → 8/10)
**Problem:** Basic text-only bot with no interactivity, broken snapshot,
menu linked to old project commands, no rate limiting.

**Complete rewrite of `telegram_bot.py`:**

| Feature | Old | New |
|---------|-----|-----|
| Interface | Text commands only | Inline keyboard buttons |
| Snapshot | "Snapshot requested (stub)" | Real RTSP frame + OSD overlay |
| Detection alert | Plain text | Rich threat card with photo + data |
| Vitals display | Plain numbers | ASCII progress bars + icons |
| Rate limiting | None (flooded) | Per-type cooldown (15s default) |
| Menu persistence | None | Persistent menu on every response |
| RF info | None | Last 5 detections with timestamp |
| Position | None | Azimuth + elevation + range |
| Jam confirmation | Direct | Confirm prompt before activating |
| Boot message | None | Startup notification with menu |

**New inline keyboard layout:**
```
[📊 Status]    [❤️ Health  ]
[📷 Snapshot]  [📡 RF Info ]
[🔒 ARM    ]   [🔓 DISARM  ]
[⚡ JAM ON ]   [🛑 JAM OFF ]
[🔄 360°Sweep] [📋 Logs    ]
[🎯 Detections][🗺️ Position]
```

---

### 4. Config Path Conflict (config.yaml not found)
**Problem:** `main.py` only looked for config in `Path(__file__).parent`,
but real deployment at `/sentinel-cuas/core/main.py` needed config at
`/sentinel-cuas/config.yaml` OR `/sentinel-cuas/core/config.yaml`.

**Fix in `main.py` `load_config()`:**
```python
search = [
    Path(__file__).parent / "config.yaml",   # beside main.py
    Path("/sentinel-cuas/config.yaml"),        # project root
    Path("/sentinel-cuas/core/config.yaml"),   # core subfolder
    Path("config.yaml"),                       # cwd
]
```
Now finds config wherever it is — no more CRITICAL errors.

---

### 5. Real Credentials Updated in config.yaml
```yaml
camera:
  ip: "10.10.10.64"          # Real IP (was 192.168.1.64)
  password: "es6543456"      # Real password (was Admin1234)
  stream_url: ...Channels/102 # Sub-stream (was 101)

telegram:
  bot_token: "8247659793:AAF..."   # Real token
  allowed_users: [5022244123]      # Real user ID

dashboard:
  pi_ip: "192.168.1.30"     # Pi static IP for display
```

---

## 🚀 First Boot After These Fixes

```bash
cd /sentinel-cuas
sudo pkill -9 python3 2>/dev/null   # Kill any lingering processes

# Copy config to both locations (belt-and-suspenders)
sudo cp config.yaml core/config.yaml

# Run
sudo venv/bin/python3 core/main.py
```

Dashboard: http://192.168.1.30:5000

---

## 📊 Expected Performance After Fixes

| Metric         | Before  | After   |
|----------------|---------|---------|
| FPS            | 2–8     | 25–35   |
| CPU usage      | 90–96%  | 50–65%  |
| Telegram spam  | Every 20s | Silent until real detection |
| Snapshot       | Broken  | Real RTSP frame + OSD |
| Temp (°C)      | 59+     | 52–58   |
| Alert flood    | None    | 15s cooldown per type |

---

## ⚠️ Still Needs Manual Steps on Pi

1. **Verify camera reachability:**
   ```bash
   ping 10.10.10.64
   venv/bin/python3 -c "
   import cv2
   cap = cv2.VideoCapture('rtsp://admin:es6543456@10.10.10.64:554/Streaming/Channels/102')
   ret, f = cap.read(); print('OK' if ret else 'FAIL'); cap.release()
   "
   ```

2. **Set Telegram token in environment (optional, config has it):**
   ```bash
   export TELEGRAM_BOT_TOKEN="8247659793:AAFWZoyq9MPr0O-_L99U9XXbh9BLA7mKDvs"
   ```

3. **Download YOLO model:**
   ```bash
   venv/bin/python3 models/download_model.py
   ```

4. **GPIO wiring check for motors:**
   Pan: GPIO 17, 18, 27, 22
   Tilt: GPIO 23, 24, 25, 8
