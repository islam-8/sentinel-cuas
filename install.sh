#!/bin/bash
# =============================================================================
# C-UAS SENTINEL — ONE-CLICK INSTALLER
# Raspberry Pi 5 | Ubuntu 24 / Raspbian 12 Bookworm
# =============================================================================

set -e
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
BOLD='\033[1m'

echo -e "${GREEN}${BOLD}"
echo "╔══════════════════════════════════════════════════════════╗"
echo "║           C-UAS SENTINEL — INSTALLER v2.0               ║"
echo "║       Horus University ECE Dept | Islam Ismail           ║"
echo "╚══════════════════════════════════════════════════════════╝"
echo -e "${NC}"

INSTALL_DIR="$(cd "$(dirname "$0")" && pwd)"
echo -e "${YELLOW}Install dir: $INSTALL_DIR${NC}"

# ─── System Update ────────────────────────────────────────────────────────────
echo -e "\n${BOLD}[1/6] Updating system packages...${NC}"
sudo apt-get update -qq
sudo apt-get install -y -qq \
  python3 python3-pip python3-venv python3-dev \
  libopencv-dev python3-opencv \
  libatlas-base-dev libhdf5-dev \
  v4l-utils \
  ffmpeg \
  git curl wget \
  libasound2-dev portaudio19-dev \
  libserial-dev \
  i2c-tools

# ─── Python Virtual Environment ───────────────────────────────────────────────
echo -e "\n${BOLD}[2/6] Creating Python virtual environment...${NC}"
python3 -m venv "$INSTALL_DIR/venv"
source "$INSTALL_DIR/venv/bin/activate"

# ─── Python Dependencies ──────────────────────────────────────────────────────
echo -e "\n${BOLD}[3/6] Installing Python dependencies...${NC}"
pip install --upgrade pip --quiet

pip install \
  opencv-python-headless \
  numpy \
  scipy \
  pyserial \
  requests \
  pyyaml \
  flask \
  flask-socketio \
  flask-cors \
  eventlet \
  psutil \
  python-telegram-bot==20.7 \
  RPi.GPIO \
  pigpio \
  onvif-zeep \
  zeep \
  pillow \
  imutils \
  --quiet

echo -e "${GREEN}✔ Python dependencies installed${NC}"

# ─── GPIO & Serial Permissions ────────────────────────────────────────────────
echo -e "\n${BOLD}[4/6] Configuring GPIO and serial permissions...${NC}"
sudo usermod -aG dialout,gpio,spi,i2c "$USER" 2>/dev/null || true
sudo chmod a+rw /dev/ttyUSB0 2>/dev/null || echo "  (ttyUSB0 not present yet — will work when device connected)"

# ─── systemd Service ──────────────────────────────────────────────────────────
echo -e "\n${BOLD}[5/6] Installing systemd auto-start service...${NC}"

SERVICE_FILE="/etc/systemd/system/c_uas.service"
sudo tee "$SERVICE_FILE" > /dev/null <<EOF
[Unit]
Description=C-UAS Sentinel — Counter-UAS Detection System
After=network.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$INSTALL_DIR
Environment="PATH=$INSTALL_DIR/venv/bin:/usr/local/bin:/usr/bin:/bin"
Environment="TELEGRAM_BOT_TOKEN=YOUR_TOKEN_HERE"
ExecStart=$INSTALL_DIR/venv/bin/python3 $INSTALL_DIR/main.py
Restart=always
RestartSec=5
StandardOutput=journal
StandardError=journal
KillMode=process
TimeoutStopSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable c_uas.service
echo -e "${GREEN}✔ Service installed and enabled${NC}"

# ─── Logs Directory ───────────────────────────────────────────────────────────
mkdir -p "$INSTALL_DIR/logs"
chmod 755 "$INSTALL_DIR/logs"

# ─── Final Instructions ───────────────────────────────────────────────────────
echo -e "\n${BOLD}[6/6] Setup complete!${NC}"
echo ""
echo -e "${GREEN}${BOLD}═══════════════════════════════════════════════════${NC}"
echo -e "${YELLOW}NEXT STEPS:${NC}"
echo ""
echo -e "  1. Edit config:  ${BOLD}nano $INSTALL_DIR/config.yaml${NC}"
echo -e "     - Set camera IP, credentials"
echo -e "     - Set serial port for HTOOL-SA"
echo ""
echo -e "  2. Set Telegram token:"
echo -e "     ${BOLD}sudo nano /etc/systemd/system/c_uas.service${NC}"
echo -e "     → Replace YOUR_TOKEN_HERE with your bot token"
echo ""
echo -e "  3. Manual start:  ${BOLD}sudo systemctl start c_uas${NC}"
echo -e "     Check logs:    ${BOLD}sudo journalctl -u c_uas -f${NC}"
echo -e "     Dashboard:     ${BOLD}http://$(hostname -I | awk '{print $1}'):5000${NC}"
echo ""
echo -e "  4. Auto-start on boot: ${GREEN}ALREADY ENABLED ✔${NC}"
echo ""
echo -e "${GREEN}${BOLD}═══════════════════════════════════════════════════${NC}"
