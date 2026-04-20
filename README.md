# C-UAS SENTINEL v2.0
## Advanced Counter-UAS Detection, Tracking & Neutralization System

> **Horus University — Faculty of Engineering, ECE Department**
> Graduation Project 2025–2026 | Team Leader: Islam Ismail (1211108)
> Supervisor: Prof. Dr. Amr Hussein | Co-Supervisor: Assoc. Prof. Dr. Mervat Elseddek

---

## System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                    C-UAS SENTINEL PLATFORM                      │
│                                                                 │
│  ┌──────────────┐    ┌──────────────┐    ┌──────────────────┐  │
│  │  RF LAYER    │    │ OPTICAL LAYER│    │ MECHANICAL UNIT  │  │
│  │ HTOOL-SA 6G  │    │  Hikvision   │    │ Stepper Motors   │  │
│  │ 35–6200 MHz  │    │ DS-2DE4225IW │    │ 360° Pan/Tilt    │  │
│  │ 2.4/5.8 GHz  │    │ 25x Zoom     │    │ KINGJOY VT-2100L │  │
│  │ + Jamming    │    │ DarkFighter  │    │ L-Bracket Mount  │  │
│  └──────┬───────┘    └──────┬───────┘    └────────┬─────────┘  │
│         │                  │                      │            │
│         └──────────────────┼──────────────────────┘            │
│                            ▼                                   │
│                 ┌─────────────────────┐                        │
│                 │   RASPBERRY PI 5    │                        │
│                 │   (Brain / CPU)     │                        │
│                 │   Shared State Bus  │                        │
│                 └──────────┬──────────┘                        │
│                            │                                   │
│         ┌──────────────────┼──────────────────┐               │
│         ▼                  ▼                  ▼               │
│  ┌─────────────┐  ┌──────────────┐  ┌──────────────────┐      │
│  │  DASHBOARD  │  │ TELEGRAM BOT │  │  HEALTH MONITOR  │      │
│  │  Flask+WS   │  │ Remote Ctrl  │  │  Vitals + Watch  │      │
│  │  Port 5000  │  │ Alerts+Cmds  │  │  dog + Alerts    │      │
│  └─────────────┘  └──────────────┘  └──────────────────┘      │
└─────────────────────────────────────────────────────────────────┘
```

## Detection Flow

```
RF Signal Detected (2.4/5.8 GHz)
         │
         ▼
Confirm N=3 consecutive hits
         │
         ├──► Update shared state → active_target
         │
         ├──► Camera: acquire visual lock (CSRT tracker)
         │         └── If RF lost: camera KEEPS tracking autonomously
         │
         ├──► Motors: orient assembly toward target
         │         └── If target behind: rapid 180° rotate
         │
         ├──► Jamming: auto-activate on same frequency
         │
         ├──► Telegram: send alert + snapshot
         │
         └──► Dashboard: highlight target, update all panels

Camera Detects Target (no RF):
         │
         └──► Autonomous tracking WITHOUT waiting for RF
              (background subtraction + CSRT)
```

## Hardware

| Component | Model | Interface |
|-----------|-------|-----------|
| Brain | Raspberry Pi 5 (8GB) | — |
| Spectrum Analyzer | HTOOL-SA 6G (35–6200 MHz) | USB/Serial |
| Camera | Hikvision DS-2DE4225IW-DE(T5) | RTSP / ISAPI |
| Pan Motor | Stepper 28BYJ-48 or NEMA17 | GPIO (BCM) |
| Tilt Motor | Stepper 28BYJ-48 or NEMA17 | GPIO (BCM) |
| Tripod | KINGJOY VT-2100L + VT-3530 | Mechanical |
| Mount | Custom L-Bracket (SolidWorks) | Mechanical |

## Quick Start

```bash
# 1. Clone / copy project
git clone https://github.com/islam-8/c-uas-sentinel

# 2. Run installer
chmod +x install.sh && ./install.sh

# 3. Configure
nano config.yaml
#  → Set camera IP (default: 192.168.1.64)
#  → Set serial port (default: /dev/ttyUSB0)
#  → Set Telegram bot token

# 4. Start
sudo systemctl start c_uas

# 5. View dashboard
http://<raspberry-pi-ip>:5000

# 6. View logs
sudo journalctl -u c_uas -f
```

## Fault Tolerance

Every module runs in its own thread with independent error handling:
- RF module fails → system runs in camera-only mode
- Camera fails → RF detection and jamming still active
- Motors fail → stationary operation continues
- Telegram fails → local dashboard and detection still work
- Any crash → systemd restarts service in 5 seconds

## File Structure

```
c_uas/
├── main.py              # Entry point + shared state bus
├── config.yaml          # All configuration
├── rf_monitor.py        # RF detection + jamming (HTOOL-SA 6G)
├── camera_tracker.py    # Camera PTZ + visual tracking (Hikvision)
├── motor_controller.py  # Stepper motor 360° control
├── telegram_bot.py      # Remote control + alerts
├── dashboard.py         # Live military UI (Flask + WebSocket)
├── system_health.py     # Vitals monitor + watchdog
├── requirements.txt     # Python dependencies
├── install.sh           # One-click installer
├── c_uas.service        # systemd auto-start
└── logs/                # Runtime logs
```

## Conference Poster Note (NRSC 2026)

This system was submitted as a graduation project and conference paper to the
43rd National Radio Science Conference (NRSC 2026), Horus University,
May 5–7, 2026. Paper: "Advanced System for Detection, Tracking, and
Neutralization of Unmanned Aerial Vehicles Using Multi-Sensor Fusion."
