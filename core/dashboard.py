#!/usr/bin/env python3
"""
DASHBOARD MODULE — C-UAS SENTINEL v2.0
Military-grade live command interface.

FIX: _gen_frames() now reads stream_url from config directly (not from state.vitals)
     — that was why the camera feed was always black.
"""

import time
import logging
import threading
import numpy as np
from datetime import datetime

log = logging.getLogger("DASHBOARD")

try:
    from flask import Flask, render_template_string, jsonify, Response, request
    from flask_socketio import SocketIO
    FLASK_OK = True
except ImportError:
    FLASK_OK = False
    log.warning("[DASH] Flask/SocketIO not installed")

try:
    import cv2
    CV2_OK = True
except ImportError:
    CV2_OK = False


# ─── Offline placeholder frame (shown when camera unreachable) ────────────────
def _make_offline_frame(w: int = 640, h: int = 480) -> bytes:
    """Generate a dark frame with 'FEED OFFLINE' text for when camera is down."""
    if not CV2_OK:
        return b''
    frame = np.zeros((h, w, 3), dtype=np.uint8)
    # Grid lines
    for x in range(0, w, 80):
        cv2.line(frame, (x, 0), (x, h), (0, 30, 0), 1)
    for y in range(0, h, 60):
        cv2.line(frame, (0, y), (w, y), (0, 30, 0), 1)
    # Center crosshair
    cx, cy = w // 2, h // 2
    cv2.line(frame, (cx - 30, cy), (cx + 30, cy), (0, 120, 0), 1)
    cv2.line(frame, (cx, cy - 30), (cx, cy + 30), (0, 120, 0), 1)
    cv2.circle(frame, (cx, cy), 40, (0, 80, 0), 1)
    # Text
    cv2.putText(frame, "OPTICAL FEED OFFLINE",
                (w//2 - 165, h//2 - 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 180, 0), 2)
    cv2.putText(frame, "Connecting to stream...",
                (w//2 - 140, h//2 + 20),
                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 100, 0), 1)
    ts = datetime.now().strftime("%H:%M:%S")
    cv2.putText(frame, ts, (10, h - 15),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 100, 0), 1)
    cv2.putText(frame, "C-UAS SENTINEL v2.0",
                (w - 200, h - 15),
                cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 100, 0), 1)
    _, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return buf.tobytes()


HTML_PAGE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>C-UAS SENTINEL — COMMAND INTERFACE</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/socket.io/4.6.1/socket.io.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
  :root {
    --bg:       #050a05;
    --bg2:      #0a120a;
    --bg3:      #0d1a0d;
    --panel:    #0f1f0f;
    --border:   #1a3a1a;
    --green:    #00ff41;
    --green2:   #00cc33;
    --green3:   #008822;
    --amber:    #ffaa00;
    --red:      #ff2200;
    --cyan:     #00ffff;
    --text:     #b0ffb0;
    --text-dim: #508850;
    --font:     'Courier New', monospace;
  }
  * { box-sizing:border-box; margin:0; padding:0; }
  body {
    background:var(--bg); color:var(--green);
    font-family:var(--font); min-height:100vh; overflow-x:hidden;
    background-image: repeating-linear-gradient(
      transparent, transparent 2px,
      rgba(0,255,65,0.012) 2px, rgba(0,255,65,0.012) 4px
    );
  }
  header {
    background:var(--panel); border-bottom:1px solid var(--border);
    padding:8px 20px; display:flex; align-items:center; justify-content:space-between;
    box-shadow:0 0 20px rgba(0,255,65,0.08);
  }
  .logo { font-size:1.3em; font-weight:bold; letter-spacing:4px;
          color:var(--green); text-shadow:0 0 12px var(--green); }
  .logo span { color:var(--amber); }
  .hdr-center { font-size:0.72em; color:var(--text-dim); letter-spacing:2px; }
  .clock { font-size:1.05em; color:var(--cyan); letter-spacing:2px; }
  .status-bar {
    background:var(--bg2); border-bottom:1px solid var(--border);
    padding:5px 20px; display:flex; gap:24px; align-items:center;
  }
  .indicator { display:flex; align-items:center; gap:6px;
               font-size:0.78em; letter-spacing:1px; text-transform:uppercase; }
  .dot { width:9px; height:9px; border-radius:50%; background:var(--text-dim); transition:.3s; }
  .dot.online { background:var(--green); box-shadow:0 0 8px var(--green); }
  .dot.warn   { background:var(--amber); box-shadow:0 0 8px var(--amber); }
  .dot.alert  { background:var(--red);   box-shadow:0 0 8px var(--red);
                animation:blink .5s infinite; }
  @keyframes blink { 0%,100%{opacity:1} 50%{opacity:.2} }

  .fps-display {
    margin-left:auto; font-size:0.82em; color:var(--text-dim); letter-spacing:1px;
  }
  .fps-display span { color:var(--cyan); font-weight:bold; }

  .grid {
    display:grid;
    grid-template-columns: 1fr 380px;
    grid-template-rows: 1fr auto;
    gap:10px; padding:10px;
    height:calc(100vh - 94px);
  }

  /* LEFT COLUMN */
  .left-col {
    display:grid;
    grid-template-rows: 1fr 220px;
    gap:10px;
  }

  /* RIGHT COLUMN */
  .right-col {
    display:grid;
    grid-template-rows: 260px 200px 1fr;
    gap:10px;
  }

  .panel {
    background:var(--panel); border:1px solid var(--border);
    border-radius:2px; padding:12px; position:relative; overflow:hidden;
  }
  .panel::before {
    content:''; position:absolute; top:0; left:0; right:0; height:2px;
    background:linear-gradient(90deg, transparent, var(--green3), transparent);
  }
  .panel-title {
    font-size:0.68em; letter-spacing:3px; color:var(--text-dim);
    margin-bottom:10px; border-bottom:1px solid var(--border); padding-bottom:6px;
    display:flex; align-items:center; gap:8px;
  }
  .panel-title span { color:var(--green); }

  /* CAMERA */
  .cam-wrap {
    width:100%; height:calc(100% - 30px);
    background:#000; border:1px solid var(--border);
    position:relative; overflow:hidden;
  }
  .cam-wrap img {
    width:100%; height:100%; object-fit:contain;
    display:block;
  }
  /* Tactical overlay on camera */
  .cam-overlay {
    position:absolute; top:0; left:0; width:100%; height:100%;
    pointer-events:none;
  }
  .corner { position:absolute; width:20px; height:20px; }
  .corner.tl { top:8px;  left:8px;  border-top:2px solid var(--green); border-left:2px solid var(--green); }
  .corner.tr { top:8px;  right:8px; border-top:2px solid var(--green); border-right:2px solid var(--green); }
  .corner.bl { bottom:8px; left:8px;  border-bottom:2px solid var(--green); border-left:2px solid var(--green); }
  .corner.br { bottom:8px; right:8px; border-bottom:2px solid var(--green); border-right:2px solid var(--green); }
  .crosshair-v { position:absolute; top:50%; left:50%; transform:translate(-50%,-50%);
                 width:1px; height:50px; background:rgba(0,255,65,.4); }
  .crosshair-h { position:absolute; top:50%; left:50%; transform:translate(-50%,-50%);
                 width:50px; height:1px; background:rgba(0,255,65,.4); }
  .crosshair-ring { position:absolute; top:50%; left:50%; transform:translate(-50%,-50%);
                    width:60px; height:60px; border-radius:50%;
                    border:1px solid rgba(0,255,65,.3); }

  .target-badge {
    position:absolute; bottom:10px; left:10px;
    background:rgba(0,0,0,.75); border:1px solid var(--amber);
    padding:5px 10px; font-size:0.75em; display:none;
  }
  .target-badge.visible { display:block; }
  .target-badge span { color:var(--amber); }

  /* BOTTOM LEFT — bottom panel split */
  .bottom-left {
    display:grid; grid-template-columns:1fr 1fr; gap:10px;
  }

  /* LOG */
  .log-list {
    height:calc(100% - 30px); overflow-y:auto; font-size:0.75em;
  }
  .log-entry { padding:3px 0; border-bottom:1px solid rgba(0,255,65,.07); }
  .log-entry .ts { color:var(--text-dim); }
  .log-entry.warn .ts { color:var(--amber); }
  .log-entry.err  .ts { color:var(--red);   }

  /* CONTROL */
  .btn-grid { display:grid; grid-template-columns:1fr 1fr; gap:7px; margin-top:8px; }
  .btn {
    padding:9px 6px; border:1px solid var(--green3);
    background:transparent; color:var(--green); font-family:var(--font);
    font-size:0.75em; letter-spacing:1px; text-transform:uppercase;
    cursor:pointer; border-radius:1px; transition:.15s;
  }
  .btn:hover { background:var(--green3); color:#fff; box-shadow:0 0 8px var(--green3); }
  .btn.danger { border-color:var(--red); color:var(--red); }
  .btn.danger:hover { background:var(--red); color:#fff; }
  .btn.active-arm { background:var(--green3); color:#fff; }
  .btn.jam-live { background:var(--red); border-color:var(--red); color:#fff; animation:blink .5s infinite; }

  /* RF CHART */
  .rf-chart-wrap { height:calc(100% - 30px); }

  /* VITALS */
  .vital-row {
    display:flex; justify-content:space-between; align-items:center;
    padding:5px 0; border-bottom:1px solid var(--border); font-size:0.82em;
  }
  .vital-bar-wrap { width:120px; height:7px; background:var(--bg3); border-radius:1px; overflow:hidden; }
  .vital-bar { height:100%; background:var(--green2); border-radius:1px; transition:width .4s; }
  .vital-bar.warn { background:var(--amber); }
  .vital-bar.crit { background:var(--red); }

  /* THREAT */
  #threat-info { font-size:0.8em; color:var(--text-dim); margin-top:6px; line-height:1.7; }

  /* ALERT BANNER */
  #alert-banner {
    display:none; position:fixed; top:54px; left:50%; transform:translateX(-50%);
    background:rgba(200,0,0,.92); color:#fff; border:1px solid var(--red);
    padding:8px 30px; font-size:1em; letter-spacing:2px; z-index:9999;
    border-radius:2px; box-shadow:0 0 30px var(--red); animation:blink .7s infinite;
  }

  ::-webkit-scrollbar { width:4px; }
  ::-webkit-scrollbar-track { background:var(--bg2); }
  ::-webkit-scrollbar-thumb { background:var(--green3); }
</style>
</head>
<body>

<div id="alert-banner">⚠ DRONE DETECTED — COUNTERMEASURES ENGAGED ⚠</div>

<header>
  <div class="logo">C-UAS <span>SENTINEL</span></div>
  <div class="hdr-center">HORUS UNIVERSITY · ECE DEPT · GRADUATION PROJECT 2026</div>
  <div class="clock" id="clock">00:00:00 UTC</div>
</header>

<div class="status-bar">
  <div class="indicator"><div class="dot" id="dot-rf"></div>RF SENSOR</div>
  <div class="indicator"><div class="dot" id="dot-cam"></div>OPTICAL</div>
  <div class="indicator"><div class="dot" id="dot-motors"></div>MOTORS</div>
  <div class="indicator"><div class="dot" id="dot-jam"></div>JAMMER</div>
  <div class="fps-display">
    FPS: <span id="fps-val">--</span> | UPTIME: <span id="uptime-val">--</span>s
  </div>
</div>

<div class="grid">

  <!-- LEFT COLUMN -->
  <div class="left-col">

    <!-- Camera Feed -->
    <div class="panel">
      <div class="panel-title">◈ <span>OPTICAL TRACKING</span> — DS-2DE4225IW-DE | 25X ZOOM | DARKFIGHTER</div>
      <div class="cam-wrap">
        <img id="cam-img" src="/video_feed" alt="Feed">
        <div class="cam-overlay">
          <div class="corner tl"></div>
          <div class="corner tr"></div>
          <div class="corner bl"></div>
          <div class="corner br"></div>
          <div class="crosshair-v"></div>
          <div class="crosshair-h"></div>
          <div class="crosshair-ring"></div>
        </div>
        <div class="target-badge" id="target-badge">
          TARGET: <span id="tgt-source">--</span> |
          <span id="tgt-freq">--</span> MHz |
          <span id="tgt-pwr">--</span> dBm
        </div>
      </div>
    </div>

    <!-- Bottom row: Log + Control -->
    <div class="bottom-left">

      <!-- Detection Log -->
      <div class="panel">
        <div class="panel-title">◈ <span>DETECTION LOG</span></div>
        <div class="log-list" id="log-list"></div>
      </div>

      <!-- Control Panel -->
      <div class="panel">
        <div class="panel-title">◈ <span>CONTROL PANEL</span></div>
        <div class="btn-grid">
          <button class="btn active-arm" id="btn-arm"    onclick="sendCmd('arm')">ARM SYSTEM</button>
          <button class="btn danger"     id="btn-disarm" onclick="sendCmd('disarm')">DISARM</button>
          <button class="btn"            id="btn-jam"    onclick="sendCmd('jam_toggle')">TOGGLE JAM</button>
          <button class="btn"                            onclick="sendCmd('sweep')">360° SWEEP</button>
          <button class="btn"                            onclick="sendCmd('zoom_in')">ZOOM IN ▲</button>
          <button class="btn"                            onclick="sendCmd('zoom_out')">ZOOM OUT ▼</button>
        </div>
      </div>

    </div>
  </div>

  <!-- RIGHT COLUMN -->
  <div class="right-col">

    <!-- RF Spectrum -->
    <div class="panel">
      <div class="panel-title">◈ <span>RF SPECTRUM</span> — HTOOL-SA 6G | 2.4 / 5.8 GHz</div>
      <div class="rf-chart-wrap">
        <canvas id="rf-chart"></canvas>
      </div>
    </div>

    <!-- System Vitals -->
    <div class="panel">
      <div class="panel-title">◈ <span>SYSTEM VITALS</span></div>
      <div class="vital-row">
        <span>CPU</span>
        <div class="vital-bar-wrap"><div class="vital-bar" id="bar-cpu" style="width:0"></div></div>
        <span id="val-cpu">--%</span>
      </div>
      <div class="vital-row">
        <span>RAM</span>
        <div class="vital-bar-wrap"><div class="vital-bar" id="bar-ram" style="width:0"></div></div>
        <span id="val-ram">--%</span>
      </div>
      <div class="vital-row">
        <span>TEMP</span>
        <div class="vital-bar-wrap"><div class="vital-bar" id="bar-temp" style="width:0"></div></div>
        <span id="val-temp">--°C</span>
      </div>
      <div class="vital-row">
        <span>DISK</span>
        <div class="vital-bar-wrap"><div class="vital-bar" id="bar-disk" style="width:0"></div></div>
        <span id="val-disk">--%</span>
      </div>
      <div style="margin-top:7px; font-size:0.72em; color:var(--text-dim)">
        NET ↑<span id="val-netsent">0</span>MB ↓<span id="val-netrecv">0</span>MB
      </div>
    </div>

    <!-- Threat Analysis -->
    <div class="panel">
      <div class="panel-title">◈ <span>THREAT ANALYSIS</span></div>
      <div id="threat-info">NO ACTIVE THREATS</div>
    </div>

  </div>
</div>

<script>
const socket = io();

// Clock
setInterval(() => {
  document.getElementById('clock').textContent =
    new Date().toUTCString().split(' ')[4] + ' UTC';
}, 1000);

// RF Chart
const rfCtx = document.getElementById('rf-chart').getContext('2d');
const RF_LABELS = Array.from({length:40}, (_,i) => (2400 + i*21).toFixed(0));
const rfData    = Array(40).fill(-96);
const rfChart   = new Chart(rfCtx, {
  type: 'line',
  data: {
    labels: RF_LABELS,
    datasets: [{
      data: rfData,
      borderColor: '#00ff41',
      backgroundColor: 'rgba(0,255,65,0.06)',
      borderWidth: 1.5,
      fill: true,
      tension: 0.35,
      pointRadius: 0,
    }]
  },
  options: {
    responsive: true, maintainAspectRatio: false,
    animation: { duration: 80 },
    scales: {
      x: { ticks:{color:'#508850', font:{size:8}}, grid:{color:'rgba(0,255,65,0.05)'} },
      y: { min:-105, max:-40,
           ticks:{color:'#508850', font:{size:8}},
           grid:{color:'rgba(0,255,65,0.05)'} }
    },
    plugins: { legend:{ display:false } }
  }
});

// ── State Updates ─────────────────────────────────────────────────────────
socket.on('state_update', function(d) {
  // Dots
  setDot('dot-rf',     d.rf_online);
  setDot('dot-cam',    d.camera_online);
  setDot('dot-motors', d.motors_online);
  setDot('dot-jam',    d.jamming_active, true);

  // Header stats
  document.getElementById('fps-val').textContent    = d.fps;
  document.getElementById('uptime-val').textContent = d.uptime_sec;

  // Vitals
  const v = d.vitals || {};
  setVital('cpu',  v.cpu_percent  || 0, 75, 90);
  setVital('ram',  v.ram_percent  || 0, 80, 90);
  const tempPct = ((v.cpu_temp_c || 0) / 90 * 100);
  setVital('temp', tempPct, 72, 88);
  document.getElementById('val-temp').textContent    = (v.cpu_temp_c||0).toFixed(1) + '°C';
  setVital('disk', v.disk_percent || 0, 80, 90);
  document.getElementById('val-netsent').textContent = (v.net_sent_mb||0).toFixed(1);
  document.getElementById('val-netrecv').textContent = (v.net_recv_mb||0).toFixed(1);

  // Target + alert
  const tgt = d.active_target;
  const badge = document.getElementById('target-badge');
  const banner = document.getElementById('alert-banner');
  if (tgt) {
    badge.classList.add('visible');
    document.getElementById('tgt-source').textContent = tgt.source || '--';
    document.getElementById('tgt-freq').textContent   = tgt.freq_mhz ? tgt.freq_mhz.toFixed(1) : '--';
    document.getElementById('tgt-pwr').textContent    = tgt.power_dbm ? tgt.power_dbm.toFixed(1) : '--';
    banner.style.display = 'block';
    const rng = tgt.range_m ? `\nRange: ~${tgt.range_m.toFixed(0)}m` : '';
    document.getElementById('threat-info').innerHTML =
      `<b style="color:var(--amber)">⚠ ACTIVE THREAT</b><br>` +
      `Source: ${tgt.source}<br>` +
      `Freq: ${tgt.freq_mhz||'N/A'} MHz<br>` +
      `Power: ${tgt.power_dbm||'N/A'} dBm<br>` +
      `Conf: ${((tgt.confidence||0)*100).toFixed(0)}%` +
      (tgt.range_m ? `<br>Range: ~${tgt.range_m.toFixed(0)}m` : '');
  } else {
    badge.classList.remove('visible');
    banner.style.display = 'none';
    document.getElementById('threat-info').innerHTML = '<span style="color:var(--green2)">✓ NO ACTIVE THREATS</span>';
  }

  // Jam button
  const jb = document.getElementById('btn-jam');
  if (d.jamming_active) { jb.classList.add('jam-live'); jb.textContent = 'JAMMING ACTIVE'; }
  else                  { jb.classList.remove('jam-live'); jb.textContent = 'TOGGLE JAM'; }

  // RF spectrum update
  if (d.rf_detections && d.rf_detections.length > 0) {
    const last = d.rf_detections[d.rf_detections.length - 1];
    const idx = Math.floor((last.freq_mhz - 2400) / 21);
    if (idx >= 0 && idx < rfData.length) {
      rfData[idx] = last.power_dbm;
      rfChart.update('none');
    }
  }
});

socket.on('log_entry', function(e) {
  const list = document.getElementById('log-list');
  const div = document.createElement('div');
  const lvl = (e.level||'').toUpperCase();
  div.className = 'log-entry' + (lvl==='ERROR'||lvl==='CRITICAL' ? ' err' : lvl==='WARNING' ? ' warn' : '');
  div.innerHTML = `<span class="ts">[${e.time||''}]</span> ${e.message||''}`;
  list.insertBefore(div, list.firstChild);
  if (list.children.length > 60) list.removeChild(list.lastChild);
});

function setDot(id, online, isAlert=false) {
  const el = document.getElementById(id);
  if (!el) return;
  el.className = 'dot ' + (online ? (isAlert ? 'alert' : 'online') : '');
}
function setVital(id, pct, warnAt, critAt) {
  const bar = document.getElementById('bar-'+id);
  const val = document.getElementById('val-'+id);
  if (!bar || !val) return;
  bar.style.width = Math.min(pct,100) + '%';
  bar.className = 'vital-bar' + (pct>=critAt?' crit':pct>=warnAt?' warn':'');
  if (id !== 'temp') val.textContent = Math.round(pct) + '%';
}
function sendCmd(cmd) {
  fetch('/api/command', {
    method:'POST', headers:{'Content-Type':'application/json'},
    body: JSON.stringify({command: cmd})
  });
}
</script>
</body>
</html>"""


class Dashboard:
    def __init__(self, cfg: dict, state):
        self.cfg         = cfg.get('dashboard', {})
        self.state       = state
        self._stop       = threading.Event()
        self.host        = self.cfg.get('host', '0.0.0.0')
        self.port        = self.cfg.get('port', 5000)
        # ── FIX: store stream_url from config at init time ─────────────────
        self.stream_url  = cfg.get('camera', {}).get('stream_url', '')
        self.jpeg_quality = cfg.get('camera', {}).get('jpeg_quality', 70)
        self.app         = None
        self.sio         = None

    def run(self):
        if not FLASK_OK:
            log.warning("[DASH] Flask not available — dashboard disabled")
            return

        self.app = Flask(__name__)
        self.app.config['SECRET_KEY'] = self.cfg.get('secret_key', 'c_uas')
        self.sio = SocketIO(self.app, cors_allowed_origins="*",
                            async_mode='threading', logger=False, engineio_logger=False)

        @self.app.route('/')
        def index():
            return HTML_PAGE

        @self.app.route('/api/status')
        def api_status():
            return jsonify(self.state.to_dict())

        @self.app.route('/api/command', methods=['POST'])
        def api_command():
            data = request.get_json() or {}
            cmd  = data.get('command', '')
            self._handle_command(cmd)
            return jsonify({"ok": True, "command": cmd})

        @self.app.route('/video_feed')
        def video_feed():
            return Response(
                self._gen_frames(),
                mimetype='multipart/x-mixed-replace; boundary=frame'
            )

        # WebSocket state push
        def push_loop():
            while not self._stop.is_set():
                try:
                    self.sio.emit('state_update', self.state.to_dict())
                except Exception:
                    pass
                time.sleep(0.5)

        threading.Thread(target=push_loop, daemon=True).start()

        log.info(f"[DASH] http://{self.host}:{self.port} | stream={self.stream_url[:40]}...")
        self.sio.run(self.app, host=self.host, port=self.port, 
                     debug=False, use_reloader=False, 
                     log_output=False, allow_unsafe_werkzeug=True)

    def _gen_frames(self):
        """
        MJPEG generator — uses shared FrameBuffer (no second RTSP connection).

        KEY: Instead of opening a new RTSP connection (which was causing FPS=0.2),
        we read from the shared FrameBuffer that camera_tracker already maintains.
        One RTSP connection, multiple consumers.
        """
        if not CV2_OK:
            log.warning("[DASH] cv2 not available — no video feed")
            return

        offline_frame   = _make_offline_frame()
        last_good_frame = None
        jpeg_q          = self.jpeg_quality

        # Try to use the shared FrameBuffer (created by camera_tracker)
        buf = None
        try:
            from camera_tracker import FrameBuffer
            buf = FrameBuffer.get_instance(self.stream_url,
                                           fps_cap=30)
        except Exception as e:
            log.warning(f"[DASH] FrameBuffer not available: {e}")

        min_interval = 1.0 / 25   # 25 FPS max for dashboard (save CPU)
        last_yield   = 0.0

        while not self._stop.is_set():
            # Rate limiter
            now = time.time()
            if now - last_yield < min_interval:
                time.sleep(0.01)
                continue
            last_yield = now

            # Read from shared buffer
            ret, frame = (buf.read() if buf else (False, None))

            if not ret or frame is None:
                # Show offline placeholder
                pld = last_good_frame if last_good_frame else offline_frame
                if pld:
                    yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                           + pld + b"\r\n")
                time.sleep(0.1)
                continue

            # ── Lightweight OSD ───────────────────────────────────────────
            h, w   = frame.shape[:2]
            ts     = datetime.now().strftime("%H:%M:%S")
            tgt    = self.state.active_target
            fps    = self.state.to_dict().get("fps", 0)

            cv2.rectangle(frame, (0, h-24), (w, h), (0, 0, 0), -1)
            cv2.putText(frame,
                        f"Counter-UAS System | {ts} | {fps:.0f} FPS",
                        (6, h-7), cv2.FONT_HERSHEY_SIMPLEX,
                        0.42, (0, 200, 65), 1, cv2.LINE_AA)

            if tgt:
                src  = tgt.get("source", "?")
                freq = tgt.get("freq_mhz") or 0
                cv2.putText(frame, f"TARGET: {src}  {freq:.0f}MHz",
                            (8, 26), cv2.FONT_HERSHEY_SIMPLEX,
                            0.65, (0, 80, 255), 2, cv2.LINE_AA)

            # ── Encode ────────────────────────────────────────────────────
            ok, buf_enc = cv2.imencode(
                ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, jpeg_q]
            )
            if not ok:
                continue

            frame_bytes     = buf_enc.tobytes()
            last_good_frame = frame_bytes

            yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                   + frame_bytes + b"\r\n")

    def _handle_command(self, cmd: str):
        cmd_map = {
            'arm':       lambda: self.state.update(system_armed=True),
            'disarm':    lambda: self.state.update(system_armed=False, jamming_active=False),
            'jam_toggle':lambda: self.state.update(jamming_active=not self.state.jamming_active),
            'sweep':     lambda: self.state.update(active_target=None),
            'zoom_in':   lambda: log.info("[DASH] Zoom in cmd"),
            'zoom_out':  lambda: log.info("[DASH] Zoom out cmd"),
        }
        fn = cmd_map.get(cmd)
        if fn:
            fn()
            log.info(f"[DASH] CMD: {cmd}")

    def stop(self):
        self._stop.set()
