"""Browser-based IDE Workbench GUI + Interactive Live ECO Layout Canvas for pdagent v0.2."""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pdagent.agent import run_agent
from pdagent.diagnostics import build_run_digest
from pdagent.layout_eco import export_layout_snapshot, run_setup_eco
from pdagent.mcp_inspector import inspect_webp_reports
from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.state import DEFAULT_STATE_DIR, load_design_context
from pdagent.gateway import PolicyGateway
from pdagent.workbench_v09 import WorkbenchV09Controller

_V09_CTRL = WorkbenchV09Controller()

_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_SAFE_IMG = re.compile(r"^[a-zA-Z0-9_.-]+\.webp$")

HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PDAgent v0.9 — Physical Design IDE Workbench</title>
<style>
  :root {
    --bg: #0a0c10; --panel: #13161f; --card: #1b202d; --border: #283042;
    --text: #e6edf3; --muted: #8b949e; --accent: #4f8cff; --green: #3fb950;
    --red: #f85149; --amber: #ffd166;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; }
  header { padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  header h1 { margin: 0; font-size: 15px; font-weight: 600; }
  .badge { font-size: 12px; padding: 3px 8px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted); }
  .grid { flex: 1; display: grid; grid-template-columns: 350px 1fr 350px; gap: 10px; padding: 10px; overflow: hidden; }
  .col { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; display: flex; flex-direction: column; overflow: hidden; }
  .col-head { padding: 9px 12px; border-bottom: 1px solid var(--border); font-size: 13px; font-weight: 600; display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  .col-body { flex: 1; overflow-y: auto; padding: 10px; }
  select, textarea, button { font: inherit; }
  select { background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px; font-size: 12px; }
  textarea { width: 100%; min-height: 62px; background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px; resize: vertical; font-size: 12.5px; }
  button { background: var(--accent); color: #fff; border: none; border-radius: 6px; padding: 6px 10px; font-size: 12px; font-weight: 600; cursor: pointer; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.secondary { background: var(--card); border: 1px solid var(--border); color: var(--text); }
  button.approve { background: var(--green); color: #08130a; }
  button.reject { background: var(--red); }
  .chips { display: flex; flex-wrap: wrap; gap: 5px; margin-bottom: 7px; }
  .chip { font-size: 11px; padding: 4px 8px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted); cursor: pointer; }
  .chip:hover { color: var(--text); border-color: var(--accent); }
  .msg { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 9px; margin-bottom: 8px; font-size: 12.5px; line-height: 1.45; white-space: pre-wrap; }
  .msg.user { border-left: 3px solid var(--accent); }
  .msg.tool { border-left: 3px solid var(--amber); font-family: ui-monospace, monospace; font-size: 11px; }
  .msg.hitl { border: 1px solid var(--amber); background: #261f12; }
  .mode-tabs { display: flex; gap: 6px; margin-bottom: 8px; align-items: center; flex-wrap: wrap; }
  .tab { font-size: 11.5px; padding: 4px 10px; border-radius: 6px; background: var(--card); border: 1px solid var(--border); color: var(--muted); cursor: pointer; }
  .tab.active { background: var(--accent); color: #fff; border-color: var(--accent); }
  .canvas-box { position: relative; background: #050608; border: 1px solid var(--border); border-radius: 8px; height: calc(100vh - 185px); min-height: 360px; overflow: hidden; }
  canvas { width: 100%; height: 100%; display: block; cursor: grab; }
  canvas:active { cursor: grabbing; }
  .hud { position: absolute; bottom: 10px; left: 10px; background: rgba(15,17,23,0.86); border: 1px solid var(--border); padding: 6px 10px; border-radius: 6px; font-size: 11.5px; font-family: ui-monospace, monospace; pointer-events: none; }
  .img-wrap { background: #090b10; border: 1px solid var(--border); border-radius: 8px; padding: 8px; display: flex; align-items: center; justify-content: center; min-height: 360px; }
  .img-wrap img { max-width: 100%; max-height: 66vh; border-radius: 4px; }
  .kpis { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; margin-bottom: 10px; }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 7px 9px; }
  .kpi-label { font-size: 11px; color: var(--muted); }
  .kpi-val { font-size: 14px; font-weight: 600; margin-top: 2px; }
  .ok { color: var(--green); } .bad { color: var(--red); }
  .tag { display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #1e2a45; color: #9ec1ff; margin: 0 4px 4px 0; }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; margin-bottom: 10px; }
  th, td { text-align: left; padding: 4px 5px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; }
  .sec-title { font-size: 11.5px; font-weight: 600; color: var(--muted); margin: 10px 0 5px; text-transform: uppercase; letter-spacing: 0.04em; }
</style>
</head>
<body>
<header>
  <h1>PDAgent v0.9 · Stage-by-Stage Agentic Workbench</h1>
  <div style="display:flex;gap:8px;align-items:center;">
    <select id="designSelect" onchange="refreshRuns()" style="padding:4px 8px;border-radius:6px;background:#1e293b;color:#e2e8f0;border:1px solid #334155;"><option value="gcd">gcd · nangate45</option><option value="aes">aes · nangate45</option></select>
    <span class="badge" id="statusBadge">Ready</span>
  </div>
</header>
<div id="v09-bar" style="background:#0f172a;border-bottom:1px solid #1e293b;padding:8px 14px;display:flex;flex-wrap:wrap;align-items:center;gap:8px;font-size:12px;">
  <span style="color:#94a3b8;font-weight:600;">STAGE PIPELINE:</span>
  <div id="v09-stages" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
  <label style="color:#94a3b8;margin-left:8px;">FP Util%
    <input id="v09-util" type="number" value="55" min="10" max="85" style="width:52px;background:#1e293b;color:#e2e8f0;border:1px solid #334155;border-radius:4px;padding:2px 4px;" />
  </label>
  <span id="v09-branch" style="color:#38bdf8;font-family:monospace;"></span>
  <div id="v09-corr" style="display:none;width:100%;background:#451a03;border:1px solid #f59e0b;color:#fde68a;padding:6px 10px;border-radius:6px;margin-top:4px;"></div>
  <div style="width:100%;display:flex;gap:6px;align-items:center;margin-top:4px;">
    <span style="color:#34d399;font-weight:600;font-family:monospace;">OR Tcl (READ_ONLY):</span>
    <input id="v09-tcl-in" type="text" placeholder="report_wns | report_tns | report_design_area | report_checks" value="report_wns" style="flex:1;background:#020617;color:#a7f3d0;border:1px solid #334155;border-radius:4px;padding:4px 8px;font-family:monospace;font-size:12px;" />
    <button onclick="runV09Tcl()" style="background:#059669;color:#fff;border:none;border-radius:4px;padding:4px 10px;cursor:pointer;font-size:12px;">Inspect</button>
    <span id="v09-shell-meta" style="color:#94a3b8;font-family:monospace;font-size:11px;"></span>
  </div>
  <pre id="v09-tcl-out" style="display:none;width:100%;max-height:110px;overflow:auto;background:#020617;color:#cbd5e1;border:1px solid #1e293b;border-radius:4px;padding:6px 8px;margin:2px 0 0;font-size:11px;"></pre>
</div>
<div class="grid">
  <!-- LEFT: PROMPT + AGENT DEBUGGER -->
  <div class="col">
    <div class="col-head"><span>Prompt &amp; Live ECO Chat</span><button class="secondary" onclick="clearChat()">Clear</button></div>
    <div class="col-body" id="chatLog"></div>
    <div style="padding:10px;border-top:1px solid var(--border);">
      <div class="chips">
        <span class="chip" onclick="setPrompt('Diagnose the active run: is the critical path cell-delay or net-delay dominated, and what knob should we tune?')">Diagnose bottleneck</span>
        <span class="chip" onclick="setPrompt('Goal: maximize Fmax. Based on the active run digest, propose one run_flow experiment with your chosen clock_period_ns and placement knobs.')">Approach A: Max Fmax</span>
        <span class="chip" onclick="setPrompt('Goal: minimize power and area while safely passing setup timing. Propose one conservative run_flow experiment.')">Approach B: Low Power/Area</span>
      </div>
      <textarea id="promptInput" placeholder="Ask PDAgent anything, or click 'What's wrong with my design?' above..."></textarea>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:7px;">
        <span style="font-size:11px;color:var(--muted);">HITL approval ON</span>
        <button id="sendBtn" onclick="sendPrompt()">Send Prompt</button>
      </div>
    </div>
  </div>

  <!-- CENTER: INTERACTIVE CANVAS + WEBP VIEWER -->
  <div class="col">
    <div class="col-head">
      <div style="display:flex;gap:6px;align-items:center;">
        <span class="tab active" id="tabCanvas" onclick="setViewMode('canvas')">Interactive Layout (ECO)</span>
        <span class="tab" id="tabWebp" onclick="setViewMode('webp')">Static .webp</span>
      </div>
      <div style="display:flex;gap:6px;align-items:center;">
        <select id="runSelect" onchange="loadSelectedRun()"></select>
        <button class="secondary" onclick="resetCamera()">Reset Zoom</button>
      </div>
    </div>
    <div class="col-body" style="padding:8px;">
      <div id="canvasContainer">
        <div class="canvas-box">
          <canvas id="layoutCanvas"></canvas>
          <div class="hud" id="canvasHud">Scroll to zoom · Drag to pan</div>
        </div>
      </div>
      <div id="webpContainer" style="display:none;">
        <div class="mode-tabs" id="imgTabs"></div>
        <div class="img-wrap" id="imgWrap"></div>
      </div>
    </div>
  </div>

  <!-- RIGHT: METRICS + RUN DIGEST -->
  <div class="col">
    <div class="col-head"><span>Run Digest &amp; Diagnostics</span></div>
    <div class="col-body" id="digestPanel">Loading...</div>
  </div>
</div>

<script>
let currentRun = null;
let viewMode = "canvas";
let layoutData = null;
let showPath = false;
let highlightCells = new Set();
let ecoAddedSet = new Set();
let cam = { cx: 20, cy: 20, scale: 12 };
let targetCam = null;
let dragging = false, lastX = 0, lastY = 0;

function setStatus(t) { document.getElementById("statusBadge").textContent = t; }
function setPrompt(t) { document.getElementById("promptInput").value = t; }
function clearChat() { document.getElementById("chatLog").innerHTML = ""; }

function addMsg(cls, text) {
  const el = document.createElement("div");
  el.className = "msg " + cls;
  el.textContent = text;
  const log = document.getElementById("chatLog");
  log.appendChild(el);
  log.scrollTop = log.scrollHeight;
  return el;
}

function setViewMode(m) {
  viewMode = m;
  document.getElementById("tabCanvas").classList.toggle("active", m === "canvas");
  document.getElementById("tabWebp").classList.toggle("active", m === "webp");
  document.getElementById("canvasContainer").style.display = m === "canvas" ? "block" : "none";
  document.getElementById("webpContainer").style.display = m === "webp" ? "block" : "none";
  if (m === "canvas") resizeCanvas();
}

const canvas = document.getElementById("layoutCanvas");
const ctx = canvas.getContext("2d");

function resizeCanvas() {
  const box = canvas.parentElement;
  if (!box || box.clientWidth === 0) return;
  canvas.width = box.clientWidth * devicePixelRatio;
  canvas.height = box.clientHeight * devicePixelRatio;
  drawLayout();
}
window.addEventListener("resize", resizeCanvas);

canvas.addEventListener("mousedown", e => { dragging = true; lastX = e.clientX; lastY = e.clientY; targetCam = null; });
window.addEventListener("mouseup", () => { dragging = false; });
window.addEventListener("mousemove", e => {
  if (!dragging) return;
  const dx = (e.clientX - lastX) / cam.scale;
  const dy = (e.clientY - lastY) / cam.scale;
  cam.cx -= dx;
  cam.cy += dy;
  lastX = e.clientX; lastY = e.clientY;
  drawLayout();
});
canvas.addEventListener("wheel", e => {
  e.preventDefault();
  targetCam = null;
  const factor = e.deltaY < 0 ? 1.15 : 0.87;
  cam.scale = Math.max(2, Math.min(250, cam.scale * factor));
  drawLayout();
}, { passive: false });

function resetCamera() {
  if (!layoutData) return;
  const d = layoutData.die_um;
  const w = canvas.width / devicePixelRatio || 600;
  const h = canvas.height / devicePixelRatio || 450;
  const dw = Math.max(1, d.x2 - d.x1), dh = Math.max(1, d.y2 - d.y1);
  targetCam = {
    cx: (d.x1 + d.x2) / 2,
    cy: (d.y1 + d.y2) / 2,
    scale: Math.min((w - 40) / dw, (h - 40) / dh),
  };
  animateCamera();
}

function zoomToPoints(pts) {
  if (!pts || !pts.length) return;
  let x1 = Infinity, y1 = Infinity, x2 = -Infinity, y2 = -Infinity;
  for (const p of pts) {
    x1 = Math.min(x1, p.x); y1 = Math.min(y1, p.y);
    x2 = Math.max(x2, p.x); y2 = Math.max(y2, p.y);
  }
  const w = canvas.width / devicePixelRatio || 600;
  const h = canvas.height / devicePixelRatio || 450;
  const dw = Math.max(6, (x2 - x1) + 6), dh = Math.max(6, (y2 - y1) + 6);
  targetCam = {
    cx: (x1 + x2) / 2,
    cy: (y1 + y2) / 2,
    scale: Math.min(120, Math.min((w - 60) / dw, (h - 60) / dh)),
  };
  animateCamera();
}

function animateCamera() {
  if (!targetCam) return;
  cam.cx += (targetCam.cx - cam.cx) * 0.18;
  cam.cy += (targetCam.cy - cam.cy) * 0.18;
  cam.scale += (targetCam.scale - cam.scale) * 0.18;
  drawLayout();
  if (Math.abs(targetCam.cx - cam.cx) + Math.abs(targetCam.cy - cam.cy) + Math.abs(targetCam.scale - cam.scale) > 0.05) {
    requestAnimationFrame(animateCamera);
  } else {
    cam = { ...targetCam };
    targetCam = null;
    drawLayout();
  }
}

function drawLayout() {
  const dpr = devicePixelRatio || 1;
  const W = canvas.width / dpr, H = canvas.height / dpr;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = "#050608";
  ctx.fillRect(0, 0, W, H);
  if (!layoutData) return;

  const toX = x => W / 2 + (x - cam.cx) * cam.scale;
  const toY = y => H / 2 - (y - cam.cy) * cam.scale;

  // Die outline
  const d = layoutData.die_um;
  ctx.strokeStyle = "#3a4254";
  ctx.lineWidth = 1.5;
  ctx.strokeRect(toX(d.x1), toY(d.y2), (d.x2 - d.x1) * cam.scale, (d.y2 - d.y1) * cam.scale);

  // Standard cells (red fills, glowing yellow for highlighted/ECO cells)
  for (const c of layoutData.cells) {
    const x = toX(c.x1), y = toY(c.y2);
    const w = Math.max(1, (c.x2 - c.x1) * cam.scale);
    const h = Math.max(1, (c.y2 - c.y1) * cam.scale);
    const isAdded = ecoAddedSet.has(c.name);
    const isHi = highlightCells.has(c.name);
    if (isAdded) {
      ctx.fillStyle = "rgba(255, 209, 102, 0.78)";
      ctx.strokeStyle = "#fff3b0";
      ctx.lineWidth = 2;
    } else if (isHi) {
      ctx.fillStyle = "rgba(255, 190, 60, 0.50)";
      ctx.strokeStyle = "#ffd166";
      ctx.lineWidth = 1.5;
    } else {
      ctx.fillStyle = "rgba(180, 26, 40, 0.72)";
      ctx.strokeStyle = "rgba(240, 70, 85, 0.55)";
      ctx.lineWidth = 0.7;
    }
    ctx.fillRect(x, y, w, h);
    ctx.strokeRect(x, y, w, h);
  }

  // Glowing yellow critical path polyline
  if (showPath && layoutData.critical_path && layoutData.critical_path.length > 1) {
    const pts = layoutData.critical_path;
    ctx.save();
    ctx.strokeStyle = "#ffd166";
    ctx.shadowColor = "#ffd166";
    ctx.shadowBlur = 10;
    ctx.lineWidth = 2.4;
    ctx.beginPath();
    pts.forEach((p, i) => {
      const px = toX(p.x), py = toY(p.y);
      if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
    });
    ctx.stroke();
    ctx.fillStyle = "#fff3b0";
    for (const p of pts) {
      ctx.beginPath();
      ctx.arc(toX(p.x), toY(p.y), 3.2, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }
}

function currentDesign() { return document.getElementById("designSelect")?.value || "gcd"; }

async function refreshRuns(selectId) {
  const r = await fetch("/api/runs?design=" + encodeURIComponent(currentDesign()));
  const data = await r.json();
  const sel = document.getElementById("runSelect");
  sel.innerHTML = "";
  for (const run of data.runs) {
    const opt = document.createElement("option");
    opt.value = run.run_id;
    const ws = run.worst_slack_ns != null ? ` (WNS ${run.worst_slack_ns} ns)` : "";
    opt.textContent = run.run_id + ws;
    sel.appendChild(opt);
  }
  if (selectId && data.runs.some(x => x.run_id === selectId)) sel.value = selectId;
  else if (currentRun && data.runs.some(x => x.run_id === currentRun)) sel.value = currentRun;
  if (sel.value) await loadSelectedRun();
}

async function loadSelectedRun() {
  const runId = document.getElementById("runSelect").value;
  if (!runId) return;
  currentRun = runId;
  showPath = false;
  highlightCells.clear();
  ecoAddedSet.clear();
  setStatus("Loading " + runId + "...");
  const d = encodeURIComponent(currentDesign());
  const imgResp = await fetch("/api/images?design=" + d + "&run_id=" + encodeURIComponent(runId));
  const layResp = await fetch("/api/layout?design=" + d + "&run_id=" + encodeURIComponent(runId));
  const digResp = await fetch("/api/digest?design=" + d + "&run_id=" + encodeURIComponent(runId));
  layoutData = await layResp.json();
  const imgData = await imgResp.json();
  const dig = await digResp.json();
  resizeCanvas();
  resetCamera();
  document.getElementById("canvasHud").textContent =
    `${runId} · ${layoutData.cell_count || 0} cells · WNS: ${layoutData.worst_slack_ns ?? "null"} ns`;
  renderImages(runId, imgData.images || []);
  renderDigest(dig);
  setStatus("Ready");
}

function quickDiagnose() {
  if (!layoutData) return;
  setViewMode("canvas");
  addMsg("user", "Me> What's wrong with my design?");
  showPath = true;
  highlightCells = new Set((layoutData.critical_path || []).map(p => p.instance).filter(Boolean));
  zoomToPoints(layoutData.critical_path);
  const pts = layoutData.critical_path || [];
  const start = pts[0]?.pin || "?", end = pts[pts.length - 1]?.pin || "?";
  addMsg("", `Agent> You have a critical setup path with slack ${layoutData.worst_slack_ns} ns (${start} -> ${end}, ${pts.length} pins). Highlighted in yellow on the layout.`);
}

function requestLiveEco() {
  if (!currentRun) return;
  addMsg("user", "Me> Can you fix the critical path?");
  const card = document.createElement("div");
  card.className = "msg hitl";
  card.innerHTML = `<strong>HITL Approval Required (Live OpenROAD ECO)</strong><br/>Run sandboxed <code>remove_fillers + repair_timing -setup + detailed_placement</code> on a copy of <code>${currentRun}</code>?<div style="display:flex;gap:8px;margin-top:8px;"><button class="approve">Run What-If ECO Estimate</button><button class="reject">Reject</button></div>`;
  const [okBtn, noBtn] = card.querySelectorAll("button");
  okBtn.onclick = async () => {
    okBtn.disabled = noBtn.disabled = true;
    setStatus("Running live OpenROAD ECO...");
    const r = await fetch("/api/live_eco", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({run_id: currentRun}),
    });
    const res = await r.json();
    if (res.error) {
      addMsg("tool", "ECO error: " + res.error);
    } else {
      layoutData = {
        run_id: res.run_id,
        die_um: res.die_um,
        cell_count: res.cells.length,
        cells: res.cells,
        worst_slack_ns: res.after_slack_ns,
        critical_path: res.after_path || res.before_path,
      };
      ecoAddedSet = new Set([...(res.added_cells || []).map(c => c.name), ...(res.resized_cells || []).map(c => c.name)]);
      showPath = true;
      setViewMode("canvas");
      const focusPts = (res.added_cells && res.added_cells.length)
        ? res.added_cells.map(c => ({x: (c.x1+c.x2)/2, y: (c.y1+c.y2)/2}))
        : (res.resized_cells && res.resized_cells.length)
          ? res.resized_cells.map(c => ({x: (c.x1+c.x2)/2, y: (c.y1+c.y2)/2}))
          : layoutData.critical_path;
      zoomToPoints(focusPts);
      document.getElementById("canvasHud").textContent =
        `ECO ${res.run_id} · Slack ${res.before_slack_ns} -> ${res.after_slack_ns} ns · +${res.added_cells.length} buffers · ${res.resized_cells.length} resized`;
      addMsg("", `Agent> Live OpenROAD ECO complete on sandboxed copy!\nSlack: ${res.before_slack_ns} ns -> ${res.after_slack_ns} ns\nAdded buffers: ${res.added_cells.length} | Resized cells: ${res.resized_cells.length}\nAll modified cells are glowing yellow on the layout.`);
    }
    setStatus("Ready");
  };
  noBtn.onclick = () => { okBtn.disabled = noBtn.disabled = true; addMsg("tool", "Rejected live ECO."); };
  document.getElementById("chatLog").appendChild(card);
}

function renderImages(runId, images) {
  const tabs = document.getElementById("imgTabs");
  const wrap = document.getElementById("imgWrap");
  tabs.innerHTML = "";
  if (!images.length) { wrap.innerHTML = "No .webp images."; return; }
  images.forEach((img, idx) => {
    const t = document.createElement("span");
    t.className = "tab" + (idx === 0 ? " active" : "");
    t.textContent = img.name.replace(".webp", "");
    t.onclick = () => {
      tabs.querySelectorAll(".tab").forEach(x => x.classList.remove("active"));
      t.classList.add("active");
      wrap.innerHTML = `<img src="/api/image?design=${encodeURIComponent(currentDesign())}&run_id=${encodeURIComponent(runId)}&name=${encodeURIComponent(img.name)}" />`;
    };
    tabs.appendChild(t);
  });
  wrap.innerHTML = `<img src="/api/image?design=${encodeURIComponent(currentDesign())}&run_id=${encodeURIComponent(runId)}&name=${encodeURIComponent(images[0].name)}" />`;
}

function fmt(v, unit = "") { return v === null || v === undefined ? "null" : `${v}${unit}`; }

function renderDigest(d) {
  const s = d.summary || {}, p = d.physical || {};
  const ws = s.worst_slack_ns;
  const wsCls = ws == null ? "" : (ws >= 0 ? "ok" : "bad");
  const tagsHtml = (d.diagnosis_tags || []).map(t => `<span class="tag">${t}</span>`).join("") || "None";
  const stagesRows = (d.stage_progression || []).map(st =>
    `<tr><td>${st.stage}</td><td>${fmt(st.setup_ws_ns, " ns")}</td><td>${fmt(st.setup_tns_ns, " ns")}</td></tr>`
  ).join("");
  const pathRows = (d.top_paths || []).map(pt =>
    `<tr><td>${pt.path_class}</td><td>${pt.endpoint || "-"}</td><td>${fmt(pt.slack_ns, " ns")}</td><td>${fmt(pt.cell_delay_pct, "%")}</td></tr>`
  ).join("");
  document.getElementById("digestPanel").innerHTML = `
    <div class="kpis">
      <div class="kpi"><div class="kpi-label">Worst Setup Slack</div><div class="kpi-val ${wsCls}">${fmt(ws, " ns")}</div></div>
      <div class="kpi"><div class="kpi-label">Core Fmax</div><div class="kpi-val">${fmt(s.fmax_mhz, " MHz")}</div></div>
      <div class="kpi"><div class="kpi-label">Utilization</div><div class="kpi-val">${p.utilization != null ? (p.utilization * 100).toFixed(1) + "%" : "null"}</div></div>
      <div class="kpi"><div class="kpi-label">Total Power</div><div class="kpi-val">${p.power_total_w != null ? (p.power_total_w * 1000).toFixed(2) + " mW" : "null"}</div></div>
    </div>
    <div class="sec-title">Diagnosis Tags</div>
    <div style="margin-bottom:8px;">${tagsHtml}</div>
    <div class="sec-title">Stage-by-Stage WNS</div>
    <table><thead><tr><th>Stage</th><th>WNS</th><th>TNS</th></tr></thead><tbody>${stagesRows || '<tr><td colspan="3">None</td></tr>'}</tbody></table>
    <div class="sec-title">Top Critical Paths</div>
    <table><thead><tr><th>Class</th><th>Endpoint</th><th>Slack</th><th>Cell%</th></tr></thead><tbody>${pathRows || '<tr><td colspan="4">None</td></tr>'}</tbody></table>
  `;
}

async function sendPrompt() {
  const input = document.getElementById("promptInput");
  const prompt = input.value.trim();
  if (!prompt) return;
  input.value = "";
  addMsg("user", "Me> " + prompt);
  const btn = document.getElementById("sendBtn");
  btn.disabled = true;
  setStatus("LLM agent reasoning...");
  try {
    const r = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({prompt, active_run_id: currentRun, design: currentDesign()}),
    });
    const data = await r.json();
    if (data.error) {
      addMsg("tool", "Error: " + data.error);
    } else {
      for (const ev of (data.trace || [])) {
        if (ev.type === "tool") {
          addMsg("tool", `[Tool] ${ev.name}(${JSON.stringify(ev.args)}) -> ${ev.approved ? "OK" : "AWAITING HITL"}`);
        }
      }
      // Highlight critical path visually whenever agent inspects timing/runs
      if (layoutData && layoutData.critical_path && layoutData.critical_path.length) {
        showPath = true;
        highlightCells = new Set(layoutData.critical_path.map(p => p.instance).filter(Boolean));
        zoomToPoints(layoutData.critical_path);
      }
      if (data.final_response) addMsg("", "Agent> " + data.final_response);
      if (data.pending_run) renderProposedFlowCard(data.pending_run);
      if (data.pending_eco) renderProposedEcoCard(data.pending_eco);
    }
  } finally {
    btn.disabled = false;
    setStatus("Ready");
  }
}


function renderProposedEcoCard(args) {
  const card = document.createElement("div");
  card.className = "msg hitl";
  card.innerHTML = `<strong>HITL Approval: Agent Proposed Live Setup ECO</strong><br/><code>run_setup_eco(${JSON.stringify(args)})</code><div style="display:flex;gap:8px;margin-top:8px;"><button class="approve">Approve &amp; Run Live ECO</button><button class="reject">Reject</button></div>`;
  const [okBtn, noBtn] = card.querySelectorAll("button");
  okBtn.onclick = async () => {
    okBtn.disabled = noBtn.disabled = true;
    setStatus("Running live OpenROAD ECO...");
    const r = await fetch("/api/live_eco", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({platform: "nangate45", design: currentDesign(), ...args}),
    });
    const res = await r.json();
    if (res.error) addMsg("tool", "ECO failed: " + res.error);
    else {
      layoutData = {
        run_id: res.run_id,
        die_um: res.die_um,
        cell_count: res.cells.length,
        cells: res.cells,
        worst_slack_ns: res.after_slack_ns,
        critical_path: res.after_path || res.before_path,
      };
      ecoAddedSet = new Set([...(res.added_cells || []).map(c => c.name), ...(res.resized_cells || []).map(c => c.name)]);
      showPath = true;
      drawLayout();
      addMsg("", `Agent> ECO complete: slack ${res.before_slack_ns} -> ${res.after_slack_ns} ns (+${res.added_cells.length} buffers, ${res.resized_cells.length} resized).`);
    }
    setStatus("Live Stream Connected");
  };
  noBtn.onclick = () => { okBtn.disabled = noBtn.disabled = true; addMsg("tool", "Rejected proposed run_setup_eco."); };
  document.getElementById("chatLog").appendChild(card);
}

function renderProposedFlowCard(args) {
  const card = document.createElement("div");
  card.className = "msg hitl";
  card.innerHTML = `<strong>HITL Approval: Agent Proposed OpenROAD Run</strong><br/><code>run_flow(${JSON.stringify(args)})</code><div style="display:flex;gap:8px;margin-top:8px;"><button class="approve">Approve &amp; Run OpenROAD (~35s)</button><button class="reject">Reject</button></div>`;
  const [okBtn, noBtn] = card.querySelectorAll("button");
  okBtn.onclick = async () => {
    okBtn.disabled = noBtn.disabled = true;
    setStatus("Running OpenROAD (~35s)...");
    const r = await fetch("/api/approve_run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({platform: "nangate45", design: currentDesign(), ...args}),
    });
    const res = await r.json();
    if (res.error) addMsg("tool", "Run failed: " + res.error);
    else {
      addMsg("tool", `Completed ${res.run_id} | valid=${res.valid} | WNS=${res.metrics?.worst_slack_ns} ns | Fmax=${res.metrics?.fmax_mhz} MHz`);
      await refreshRuns(res.run_id);
      if (layoutData && layoutData.critical_path) {
        showPath = true;
        highlightCells = new Set(layoutData.critical_path.map(p => p.instance).filter(Boolean));
        zoomToPoints(layoutData.critical_path);
      }
    }
    setStatus("Ready");
  };
  noBtn.onclick = () => { okBtn.disabled = noBtn.disabled = true; addMsg("tool", "Rejected proposed run_flow."); };
  document.getElementById("chatLog").appendChild(card);
}

function startLiveEventStream() {
  const es = new EventSource("/api/events");
  es.onopen = () => setStatus("Live Stream Connected");
  es.onmessage = async (msg) => {
    try {
      const ev = JSON.parse(msg.data);
      const t = ev.event_type || "event";
      if (t === "agent_started") {
        addMsg("tool", `[LIVE CLI/UI] Agent started: ${ev.prompt || ""}`);
      } else if (t === "rag_retrieval") {
        addMsg("tool", `[LIVE RAG] query="${ev.query}" -> ${(ev.doc_ids || []).join(", ")}`);
      } else if (t === "policy_decision") {
        addMsg("tool", `[LIVE POLICY] ${ev.tool} (${ev.tier}) -> ${ev.decision}: ${ev.reason}`);
      } else if (t === "agent_tool_call") {
        addMsg("tool", `[LIVE TOOL] step=${ev.step} ${ev.tool}(${JSON.stringify(ev.args || {})}) approved=${ev.approved}`);
      } else if (t === "run_started") {
        setStatus("Running OpenROAD: " + ev.run_id);
        addMsg("tool", `[LIVE ORFS] Started ${ev.run_id} params=${JSON.stringify(ev.params || {})}`);
      } else if (t === "run_completed") {
        setStatus("Completed: " + ev.run_id);
        addMsg("tool", `[LIVE ORFS] Finished ${ev.run_id} | valid=${ev.valid} | WNS=${ev.worst_slack_ns} ns`);
        await refreshRuns(ev.run_id);
        if (layoutData && layoutData.critical_path) {
          showPath = true;
          highlightCells = new Set(layoutData.critical_path.map(p => p.instance).filter(Boolean));
          zoomToPoints(layoutData.critical_path);
        }
      } else if (t === "live_eco") {
        addMsg("tool", `[LIVE ECO] ${ev.run_id} | slack ${ev.before_slack_ns} -> ${ev.after_slack_ns} ns | +${ev.added_count} bufs`);
      } else if (t === "agent_finished") {
        setStatus("Live Stream Connected");
      }
    } catch (_) {}
  };
}

refreshRuns("smoke_01");
startLiveEventStream();
</script>
<script>
async function refreshV09Pipeline() {
  const d = typeof currentDesign === "function" ? currentDesign() : "gcd";
  const r = await fetch("/api/v09/state?design=" + encodeURIComponent(d));
  const data = await r.json();
  const wrap = document.getElementById("v09-stages");
  if (!wrap) return;
  document.getElementById("v09-branch").textContent = "Branch: " + (data.active_branch?.branch_id || "branch_001");
  const sh = data.shell || {};
  document.getElementById("v09-shell-meta").textContent = (sh.loaded_checkpoint_id || "no-cp") + (sh.is_stale ? " [STALE]" : "");
  const colors = {passed:"#15803d", running:"#b45309", failed:"#b91c1c", not_started:"#1e293b"};
  wrap.innerHTML = (data.stage_order || []).map(st => {
    const info = (data.stages || {})[st] || {};
    const bg = colors[info.status] || "#1e293b";
    const cp = info.accepted_checkpoint_id ? " ✓" : "";
    return `<button onclick="runV09Stage('${st}')" style="background:${bg};color:#f8fafc;border:1px solid #334155;border-radius:5px;padding:3px 9px;cursor:pointer;font-size:11px;font-weight:600;">${st.toUpperCase()}${cp}</button>`;
  }).join("");
}
async function runV09Stage(stage) {
  const d = typeof currentDesign === "function" ? currentDesign() : "gcd";
  const params = stage === "floorplan" ? {CORE_UTILIZATION: Number(document.getElementById("v09-util").value || 55), CORE_MARGIN: 4} : {};
  const corrBox = document.getElementById("v09-corr");
  corrBox.style.display = "none";
  const r = await fetch("/api/v09/stage", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({design: d, stage, params}),
  });
  const data = await r.json();
  if (!data.ok && data.correction) {
    const c = data.correction;
    const synthCp = data.state?.stages?.synth?.accepted_checkpoint_id || "";
    const btn = (c.action === "global_rollback" && synthCp)
      ? ` <button onclick="runV09Rollback('${synthCp}', '${c.failure_code}', ${c.suggested_params?.CORE_UTILIZATION || 50})" style="background:#d97706;color:#fff;border:none;border-radius:4px;padding:2px 8px;cursor:pointer;margin-left:8px;">Approve Rollback (${c.suggested_params?.CORE_UTILIZATION || 50}% util)</button>`
      : "";
    corrBox.innerHTML = `<b>Correction [${c.failure_code}]:</b> ${c.reason}${btn}`;
    corrBox.style.display = "block";
  } else if (!data.ok && data.error) {
    corrBox.textContent = "Stage error: " + data.error;
    corrBox.style.display = "block";
  }
  await refreshV09Pipeline();
}
async function runV09Rollback(cpId, code, newUtil) {
  const d = typeof currentDesign === "function" ? currentDesign() : "gcd";
  document.getElementById("v09-util").value = newUtil;
  await fetch("/api/v09/rollback", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({design: d, checkpoint_id: cpId, reason: "Approved rollback after " + code}),
  });
  document.getElementById("v09-corr").style.display = "none";
  await refreshV09Pipeline();
}
async function runV09Tcl() {
  const d = typeof currentDesign === "function" ? currentDesign() : "gcd";
  const cmd = document.getElementById("v09-tcl-in").value;
  const out = document.getElementById("v09-tcl-out");
  out.style.display = "block";
  out.textContent = "Running " + cmd + "...";
  const r = await fetch("/api/v09/tcl", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({design: d, command: cmd}),
  });
  const data = await r.json();
  out.textContent = data.ok ? (data.result.stdout || "(ok, empty output)") : ("ERROR: " + (data.error || data.result?.error));
  await refreshV09Pipeline();
}
setTimeout(refreshV09Pipeline, 300);
</script>
</body>
</html>
"""


def _list_available_runs(design: str = "gcd") -> list[dict[str, Any]]:
    ctx = load_design_context(DEFAULT_STATE_DIR)
    runs_map: dict[str, dict[str, Any]] = {}
    rep_root = DEFAULT_ORFS_FLOW / "reports" / "nangate45" / design
    if rep_root.exists():
        for d in sorted(rep_root.iterdir()):
            if d.is_dir() and _SAFE_ID.match(d.name):
                runs_map[d.name] = {"run_id": d.name, "worst_slack_ns": None}
    for rid, rec in ctx.items():
        if rec.get("design", "gcd") == design:
            ws = (rec.get("metrics") or {}).get("worst_slack_ns")
            runs_map[rid] = {"run_id": rid, "worst_slack_ns": ws}
    return sorted(runs_map.values(), key=lambda x: (x["run_id"] != "smoke_01", x["run_id"]))


class WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/":
            body = HTML_PAGE.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return

        if parsed.path == "/api/events":
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            log_path = DEFAULT_STATE_DIR / "runs.jsonl"
            pos = log_path.stat().st_size if log_path.exists() else 0
            try:
                while True:
                    if log_path.exists():
                        size = log_path.stat().st_size
                        if size < pos:
                            pos = 0
                        if size > pos:
                            with log_path.open("rb") as f:
                                f.seek(pos)
                                chunk = f.read()
                            last_nl = chunk.rfind(b"\n")
                            if last_nl >= 0:
                                complete = chunk[: last_nl + 1]
                                pos += len(complete)
                                for raw_ln in complete.decode("utf-8", errors="replace").splitlines():
                                    ln = raw_ln.strip()
                                    if ln:
                                        self.wfile.write(f"data: {ln}\n\n".encode("utf-8"))
                            self.wfile.flush()
                    time.sleep(0.5)
            except (BrokenPipeError, ConnectionResetError):
                return

        design = (qs.get("design") or ["gcd"])[0]
        if design not in ("gcd", "aes"):
            design = "gcd"

        if parsed.path == "/api/runs":
            self._send_json({"runs": _list_available_runs(design)})
            return

        if parsed.path == "/api/layout":
            run_id = (qs.get("run_id") or ["smoke_01"])[0]
            try:
                self._send_json(export_layout_snapshot(run_id=run_id, design=design))
            except Exception as exc:
                self._send_json({"error": str(exc)}, 400)
            return

        if parsed.path == "/api/images":
            run_id = (qs.get("run_id") or [""])[0]
            if not _SAFE_ID.match(run_id):
                self._send_json({"error": "Invalid run_id"}, 400)
                return
            self._send_json({"run_id": run_id, "images": inspect_webp_reports(run_id, design=design)})
            return

        if parsed.path == "/api/image":
            run_id = (qs.get("run_id") or [""])[0]
            name = (qs.get("name") or [""])[0]
            if not _SAFE_ID.match(run_id) or not _SAFE_IMG.match(name):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            img_path = DEFAULT_ORFS_FLOW / "reports" / "nangate45" / design / run_id / name
            if not img_path.exists():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            data = img_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return

        if parsed.path == "/api/v09/state":
            self._send_json(_V09_CTRL.get_state(design=design))
            return

        if parsed.path == "/api/digest":
            run_id = (qs.get("run_id") or [""])[0]
            if not _SAFE_ID.match(run_id):
                self._send_json({"error": "Invalid run_id"}, 400)
                return
            ctx = load_design_context(DEFAULT_STATE_DIR)
            clk = (ctx.get(run_id) or {}).get("clock_period_ns")
            if clk is None and run_id == "smoke_01":
                clk = 0.25
            self._send_json(build_run_digest("nangate45", design, run_id, clock_period_ns=clk, include_sta_paths=True))
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._send_json({"error": "Content-Type must be application/json"}, 415)
            return
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON"}, 400)
            return

        if self.path == "/api/v09/stage":
            self._send_json(_V09_CTRL.run_stage(
                stage=str(body.get("stage", "")),
                design=str(body.get("design", "gcd")),
                params=body.get("params") or {},
            ))
            return

        if self.path == "/api/v09/rollback":
            self._send_json(_V09_CTRL.rollback(
                checkpoint_id=str(body.get("checkpoint_id", "")),
                reason=str(body.get("reason", "UI rollback")),
                design=str(body.get("design", "gcd")),
            ))
            return

        if self.path == "/api/v09/tcl":
            self._send_json(_V09_CTRL.tcl_query(
                command=str(body.get("command", "")),
                design=str(body.get("design", "gcd")),
            ))
            return

        if self.path == "/api/live_eco":
            run_id = str(body.get("run_id", "smoke_01"))
            gw_res = PolicyGateway().execute(
                "run_setup_eco", {"run_id": run_id}, caller="ui_live_eco", auto_approve=True
            )
            status = 200 if "error" not in gw_res.output else 500
            self._send_json(gw_res.output, status)
            return

        if self.path == "/api/chat":
            prompt = str(body.get("prompt", "")).strip()
            active_run = str(body.get("active_run_id") or "smoke_01")
            design = str(body.get("design") or "gcd")
            if design not in ("gcd", "aes"):
                design = "gcd"
            if not prompt:
                self._send_json({"error": "Prompt required"}, 400)
                return
            pending: dict[str, Any] = {}
            def ui_hitl(tool_name: str, args: dict[str, Any]) -> bool:
                if tool_name == "run_flow" and "run" not in pending:
                    pending["run"] = args
                elif tool_name == "run_setup_eco" and "eco" not in pending:
                    pending["eco"] = args
                return False
            try:
                dig = build_run_digest("nangate45", design, active_run, include_sta_paths=True)
                enriched = f"Active design: {design} (nangate45)\nActive run in UI: {active_run}\nRun Digest: {json.dumps(dig)}\n\nUser request: {prompt}"
                res = run_agent(user_prompt=enriched, max_steps=6, hitl_fn=ui_hitl)
                self._send_json({
                    "final_response": res["final_response"],
                    "trace": res["trace"],
                    "pending_run": pending.get("run"),
                    "pending_eco": pending.get("eco"),
                })
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return

        if self.path == "/api/approve_run":
            gw_res = PolicyGateway().execute(
                "run_flow", body, caller="ui_approve_run", auto_approve=True
            )
            status = 200 if "error" not in gw_res.output else 500
            self._send_json(gw_res.output, status)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch PDAgent interactive IDE Workbench.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), WorkbenchHandler)
    print(f"PDAgent Interactive Workbench running at http://localhost:{args.port} (press Control+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
