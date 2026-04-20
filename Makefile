# =============================================================================
# C-UAS SENTINEL — Makefile
# Shortcuts for common operations
# Usage: make <target>
# =============================================================================

PYTHON   := venv/bin/python3
PIP      := venv/bin/pip
SERVICE  := c_uas
LOG_LINES := 50

.PHONY: help install start stop restart status logs test validate scan \
        clean clean-logs download-model dashboard shell

# ─── Default ─────────────────────────────────────────────────────────────────
help:
	@echo ""
	@echo "  C-UAS SENTINEL — Make Targets"
	@echo "  ─────────────────────────────────────────────"
	@echo "  make install        One-click install (run once)"
	@echo "  make start          Start system service"
	@echo "  make stop           Stop system service"
	@echo "  make restart        Restart system service"
	@echo "  make status         Service status"
	@echo "  make logs           Live log tail"
	@echo "  make test           Run integration tests"
	@echo "  make validate       Validate config.yaml"
	@echo "  make scan           Scan network for cameras"
	@echo "  make download-model Download YOLOv8-nano model"
	@echo "  make dashboard      Open dashboard in browser"
	@echo "  make clean          Remove __pycache__ etc"
	@echo "  make clean-logs     Remove old log files"
	@echo "  make shell          Run interactive Python shell"
	@echo ""

# ─── Install ─────────────────────────────────────────────────────────────────
install:
	@chmod +x install.sh && ./install.sh

# ─── Service Control ─────────────────────────────────────────────────────────
start:
	@sudo systemctl start $(SERVICE)
	@echo "Started. Logs: make logs"

stop:
	@sudo systemctl stop $(SERVICE)
	@echo "Stopped."

restart:
	@sudo systemctl restart $(SERVICE)
	@echo "Restarted. Logs: make logs"

status:
	@sudo systemctl status $(SERVICE)

logs:
	@sudo journalctl -u $(SERVICE) -f -n $(LOG_LINES)

# ─── Development ─────────────────────────────────────────────────────────────
run:
	@$(PYTHON) main.py

test:
	@$(PYTHON) test_system.py

validate:
	@$(PYTHON) config_validator.py

scan:
	@$(PYTHON) network_scanner.py --update

download-model:
	@mkdir -p models
	@$(PYTHON) models/download_model.py --export

# ─── Utilities ───────────────────────────────────────────────────────────────
dashboard:
	@echo "Opening dashboard..."
	@xdg-open http://localhost:5000 2>/dev/null || \
	 python3 -m webbrowser http://localhost:5000 || \
	 echo "Browse to: http://localhost:5000"

shell:
	@$(PYTHON) -c "\
import yaml; from main import SystemState, load_config; \
cfg = load_config(); state = SystemState(); \
print('State and cfg loaded. Use: cfg, state'); \
import code; code.interact(local=locals())"

clean:
	@find . -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -delete 2>/dev/null || true
	@echo "Cleaned."

clean-logs:
	@find logs/ -name "*.log" -mtime +7 -delete 2>/dev/null || true
	@find logs/ -name "*.csv" -mtime +30 -delete 2>/dev/null || true
	@echo "Old logs removed."

# ─── System Info ─────────────────────────────────────────────────────────────
info:
	@echo ""
	@echo "  Python:   $(shell $(PYTHON) --version 2>/dev/null || echo 'not found')"
	@echo "  OpenCV:   $(shell $(PYTHON) -c 'import cv2; print(cv2.__version__)' 2>/dev/null || echo 'not installed')"
	@echo "  YOLO:     $(shell $(PYTHON) -c 'import ultralytics; print(ultralytics.__version__)' 2>/dev/null || echo 'not installed')"
	@echo "  Flask:    $(shell $(PYTHON) -c 'import flask; print(flask.__version__)' 2>/dev/null || echo 'not installed')"
	@echo "  GPIO:     $(shell $(PYTHON) -c 'import RPi.GPIO; print("OK")' 2>/dev/null || echo 'not available')"
	@echo "  Service:  $(shell sudo systemctl is-active $(SERVICE) 2>/dev/null || echo 'unknown')"
	@echo ""
