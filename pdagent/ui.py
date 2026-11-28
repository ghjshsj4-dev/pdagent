"""Browser-based IDE Workbench GUI for pdagent v0.2 (pure Python stdlib).

Run with: .venv/bin/python -m pdagent.ui --port 8000
Features:
- Left panel: Prompt chat box, live tool-call & RAG trace, clickable HITL Approve/Reject.
- Center panel: Visual OpenROAD .webp layout viewer for every completed run.
- Right panel: Canonical KPI cards, Run Digest tags, stage WNS table, and top-5 critical paths.
"""

from __future__ import annotations

import argparse
import json
import re
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from pdagent.agent import run_agent
from pdagent.diagnostics import build_run_digest
from pdagent.mcp_inspector import inspect_webp_reports
from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.state import DEFAULT_STATE_DIR, load_design_context
from pdagent.tools import run_flow

_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")
_SAFE_IMG = re.compile(r"^[a-zA-Z0-9_.-]+\.webp$")

HTML_PAGE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>PDAgent v0.2 — Physical Design IDE Workbench</title>
<style>
  :root {
    --bg: #0f1117; --panel: #161a23; --card: #1d2230; --border: #2a3142;
    --text: #e6edf3; --muted: #8b949e; --accent: #4f8cff; --green: #3fb950;
    --red: #f85149; --amber: #d29922;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; background: var(--bg); color: var(--text); height: 100vh; display: flex; flex-direction: column; }
  header { padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border); display: flex; align-items: center; justify-content: space-between; gap: 12px; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; }
  .badge { font-size: 12px; padding: 3px 8px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted); }
  .grid { flex: 1; display: grid; grid-template-columns: 360px 1fr 370px; gap: 10px; padding: 10px; overflow: hidden; }
  .col { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; display: flex; flex-direction: column; overflow: hidden; }
  .col-head { padding: 10px 12px; border-bottom: 1px solid var(--border); font-size: 13px; font-weight: 600; display: flex; align-items: center; justify-content: space-between; }
  .col-body { flex: 1; overflow-y: auto; padding: 12px; }
  select, textarea, button { font: inherit; }
  select { background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 6px; padding: 5px 8px; font-size: 12px; }
  textarea { width: 100%; min-height: 70px; background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 8px; resize: vertical; font-size: 13px; }
  button { background: var(--accent); color: #fff; border: none; border-radius: 6px; padding: 7px 12px; font-size: 12px; font-weight: 600; cursor: pointer; }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.secondary { background: var(--card); border: 1px solid var(--border); color: var(--text); }
  button.approve { background: var(--green); color: #08130a; }
  button.reject { background: var(--red); }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
  .chip { font-size: 11px; padding: 4px 8px; border-radius: 999px; background: var(--card); border: 1px solid var(--border); color: var(--muted); cursor: pointer; }
  .chip:hover { color: var(--text); border-color: var(--accent); }
  .msg { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 10px; margin-bottom: 8px; font-size: 12.5px; line-height: 1.45; white-space: pre-wrap; }
  .msg.user { border-left: 3px solid var(--accent); }
  .msg.tool { border-left: 3px solid var(--amber); font-family: ui-monospace, monospace; font-size: 11.5px; }
  .msg.hitl { border: 1px solid var(--amber); background: #261f12; }
  .img-tabs { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
  .img-tab { font-size: 11px; padding: 4px 8px; border-radius: 6px; background: var(--card); border: 1px solid var(--border); color: var(--muted); cursor: pointer; }
  .img-tab.active { background: var(--accent); color: #fff; border-color: var(--accent); }
  .img-wrap { background: #090b10; border: 1px solid var(--border); border-radius: 8px; padding: 8px; display: flex; align-items: center; justify-content: center; min-height: 360px; }
  .img-wrap img { max-width: 100%; max-height: 68vh; border-radius: 4px; }
  .kpis { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-bottom: 10px; }
  .kpi { background: var(--card); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; }
  .kpi-label { font-size: 11px; color: var(--muted); }
  .kpi-val { font-size: 15px; font-weight: 600; margin-top: 2px; }
  .ok { color: var(--green); } .bad { color: var(--red); }
  .tag { display: inline-block; font-size: 11px; padding: 2px 7px; border-radius: 999px; background: #1e2a45; color: #9ec1ff; margin: 0 4px 4px 0; }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; margin-bottom: 12px; }
  th, td { text-align: left; padding: 5px 6px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; }
  .sec-title { font-size: 12px; font-weight: 600; color: var(--muted); margin: 10px 0 6px; text-transform: uppercase; letter-spacing: 0.04em; }
</style>
</head>
<body>
<header>
  <h1>PDAgent v0.2 · Physical Design IDE Workbench</h1>
  <div style="display:flex;gap:8px;align-items:center;">
    <span class="badge">gcd · nangate45</span>
    <span class="badge" id="statusBadge">Ready</span>
  </div>
</header>
<div class="grid">
  <!-- LEFT: PROMPT + AGENT DEBUGGER -->
  <div class="col">
    <div class="col-head"><span>Prompt &amp; Agent Debugger</span><button class="secondary" onclick="clearChat()">Clear</button></div>
    <div class="col-body" id="chatLog"></div>
    <div style="padding:10px;border-top:1px solid var(--border);">
      <div class="chips">
        <span class="chip" onclick="setPrompt('Check smoke_01 metrics, search knowledge for setup slack, and explain why it failed.')">Diagnose smoke_01</span>
        <span class="chip" onclick="setPrompt('List all completed runs and tell me which run has the best valid Fmax.')">Best valid run</span>
        <span class="chip" onclick="setPrompt('Propose and run one flow at clock_period_ns=0.45 with default knobs.')">Propose 0.45 ns run</span>
      </div>
      <textarea id="promptInput" placeholder="Ask PDAgent to inspect runs, search knowledge, or propose an OpenROAD run..."></textarea>
      <div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;">
        <span style="font-size:11px;color:var(--muted);">HITL approval ON for run_flow</span>
        <button id="sendBtn" onclick="sendPrompt()">Send Prompt</button>
      </div>
    </div>
  </div>

  <!-- CENTER: VISUAL CHIP LAYOUT VIEWER -->
  <div class="col">
    <div class="col-head">
      <span>Visual Chip Layout (.webp)</span>
      <div style="display:flex;gap:6px;align-items:center;">
        <select id="runSelect" onchange="loadSelectedRun()"></select>
        <button class="secondary" onclick="refreshRuns()">Refresh</button>
      </div>
    </div>
    <div class="col-body">
      <div class="img-tabs" id="imgTabs"></div>
      <div class="img-wrap" id="imgWrap"><span style="color:var(--muted);font-size:13px;">Select a run to inspect layout images.</span></div>
    </div>
  </div>

  <!-- RIGHT: METRICS + RUN DIGEST -->
  <div class="col">
    <div class="col-head"><span>Run Digest &amp; Diagnostics</span></div>
    <div class="col-body" id="digestPanel"><span style="color:var(--muted);font-size:13px;">Loading...</span></div>
  </div>
</div>

<script>
let currentRun = null;
let currentImages = [];

function setStatus(txt) { document.getElementById("statusBadge").textContent = txt; }
function setPrompt(txt) { document.getElementById("promptInput").value = txt; }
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

async function refreshRuns(selectId) {
  const r = await fetch("/api/runs");
  const data = await r.json();
  const sel = document.getElementById("runSelect");
  sel.innerHTML = "";
  for (const run of data.runs) {
    const opt = document.createElement("option");
    opt.value = run.run_id;
    const ws = run.worst_slack_ns !== null && run.worst_slack_ns !== undefined ? ` (WNS ${run.worst_slack_ns} ns)` : "";
    opt.textContent = run.run_id + ws;
    sel.appendChild(opt);
  }
  if (selectId && data.runs.some(x => x.run_id === selectId)) {
    sel.value = selectId;
  } else if (currentRun && data.runs.some(x => x.run_id === currentRun)) {
    sel.value = currentRun;
  }
  if (sel.value) await loadSelectedRun();
}

async function loadSelectedRun() {
  const runId = document.getElementById("runSelect").value;
  if (!runId) return;
  currentRun = runId;
  setStatus("Loading " + runId + "...");
  const [imgResp, digResp] = await Promise.all([
    fetch("/api/images?run_id=" + encodeURIComponent(runId)),
    fetch("/api/digest?run_id=" + encodeURIComponent(runId)),
  ]);
  const imgData = await imgResp.json();
  const dig = await digResp.json();
  renderImages(runId, imgData.images || []);
  renderDigest(dig);
  setStatus("Ready");
}

function renderImages(runId, images) {
  currentImages = images;
  const tabs = document.getElementById("imgTabs");
  const wrap = document.getElementById("imgWrap");
  tabs.innerHTML = "";
  if (!images.length) {
    wrap.innerHTML = '<span style="color:var(--muted);font-size:13px;">No .webp layout images found for this run.</span>';
    return;
  }
  images.forEach((img, idx) => {
    const t = document.createElement("span");
    t.className = "img-tab" + (idx === 0 ? " active" : "");
    t.textContent = img.name.replace(".webp", "");
    t.onclick = () => {
      document.querySelectorAll(".img-tab").forEach(x => x.classList.remove("active"));
      t.classList.add("active");
      showImage(runId, img.name);
    };
    tabs.appendChild(t);
  });
  const preferred = images.find(i => i.name === "final_all.webp") || images[0];
  document.querySelectorAll(".img-tab").forEach(x => {
    x.classList.toggle("active", x.textContent === preferred.name.replace(".webp", ""));
  });
  showImage(runId, preferred.name);
}

function showImage(runId, name) {
  const wrap = document.getElementById("imgWrap");
  const url = `/api/image?run_id=${encodeURIComponent(runId)}&name=${encodeURIComponent(name)}`;
  wrap.innerHTML = `<img src="${url}" alt="${name}" />`;
}

function fmt(v, unit = "") { return v === null || v === undefined ? "null" : `${v}${unit}`; }

function renderDigest(d) {
  const s = d.summary || {};
  const p = d.physical || {};
  const ws = s.worst_slack_ns;
  const wsCls = ws === null || ws === undefined ? "" : (ws >= 0 ? "ok" : "bad");
  const tagsHtml = (d.diagnosis_tags || []).map(t => `<span class="tag">${t}</span>`).join("") || '<span style="color:var(--muted);font-size:12px;">None</span>';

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
      <div class="kpi"><div class="kpi-label">Repair Buffers</div><div class="kpi-val">${fmt(p.timing_repair_buffers)}</div></div>
      <div class="kpi"><div class="kpi-label">Hold Slack / DRVs</div><div class="kpi-val">${fmt(s.hold_slack_ns, " ns")} / ${fmt(s.drv_total)}</div></div>
    </div>
    <div class="sec-title">Diagnosis Tags</div>
    <div style="margin-bottom:8px;">${tagsHtml}</div>
    <div class="sec-title">Stage-by-Stage WNS</div>
    <table><thead><tr><th>Stage</th><th>WNS</th><th>TNS</th></tr></thead><tbody>${stagesRows || '<tr><td colspan="3">No stage JSONs</td></tr>'}</tbody></table>
    <div class="sec-title">Top Critical Paths (OpenSTA)</div>
    <table><thead><tr><th>Class</th><th>Endpoint</th><th>Slack</th><th>Cell%</th></tr></thead><tbody>${pathRows || '<tr><td colspan="4">No STA paths</td></tr>'}</tbody></table>
  `;
}

async function sendPrompt() {
  const input = document.getElementById("promptInput");
  const prompt = input.value.trim();
  if (!prompt) return;
  input.value = "";
  addMsg("user", "You: " + prompt);
  const btn = document.getElementById("sendBtn");
  btn.disabled = true;
  setStatus("Agent thinking...");
  try {
    const r = await fetch("/api/chat", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({prompt}),
    });
    const data = await r.json();
    if (data.error) {
      addMsg("tool", "Error: " + data.error);
    } else {
      for (const ev of (data.trace || [])) {
        if (ev.type === "tool") {
          addMsg("tool", `[Tool] ${ev.name}(${JSON.stringify(ev.args)}) -> ${ev.approved ? "OK" : "HITL PAUSED"}`);
        }
      }
      if (data.final_response) addMsg("", "PDAgent: " + data.final_response);
      if (data.pending_run) renderHitlCard(data.pending_run);
    }
  } finally {
    btn.disabled = false;
    setStatus("Ready");
  }
}

function renderHitlCard(pendingArgs) {
  const card = document.createElement("div");
  card.className = "msg hitl";
  card.innerHTML = `<strong>HITL Approval Required</strong><br/>Execute <code>run_flow(${JSON.stringify(pendingArgs)})</code> on real OpenROAD (~35s)?<div style="display:flex;gap:8px;margin-top:8px;"><button class="approve">Approve &amp; Run OpenROAD</button><button class="reject">Reject</button></div>`;
  const [okBtn, noBtn] = card.querySelectorAll("button");
  okBtn.onclick = async () => {
    okBtn.disabled = noBtn.disabled = true;
    setStatus("Running OpenROAD (~35s)...");
    const r = await fetch("/api/approve_run", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify(pendingArgs),
    });
    const res = await r.json();
    if (res.error) {
      addMsg("tool", "Run failed: " + res.error);
    } else {
      addMsg("tool", `Completed ${res.run_id} | valid=${res.valid} | WNS=${res.metrics?.worst_slack_ns} ns`);
      await refreshRuns(res.run_id);
    }
    setStatus("Ready");
  };
  noBtn.onclick = () => {
    okBtn.disabled = noBtn.disabled = true;
    addMsg("tool", "Rejected run_flow by user.");
  };
  document.getElementById("chatLog").appendChild(card);
}

refreshRuns("smoke_01");
</script>
</body>
</html>
"""


def _list_available_runs() -> list[dict[str, Any]]:
    ctx = load_design_context(DEFAULT_STATE_DIR)
    runs_map: dict[str, dict[str, Any]] = {}
    rep_root = DEFAULT_ORFS_FLOW / "reports" / "nangate45" / "gcd"
    if rep_root.exists():
        for d in sorted(rep_root.iterdir()):
            if d.is_dir() and _SAFE_ID.match(d.name):
                runs_map[d.name] = {"run_id": d.name, "worst_slack_ns": None}
    for rid, rec in ctx.items():
        ws = (rec.get("metrics") or {}).get("worst_slack_ns")
        runs_map[rid] = {"run_id": rid, "worst_slack_ns": ws}
    return sorted(runs_map.values(), key=lambda x: (x["run_id"] != "smoke_01", x["run_id"]))


class WorkbenchHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return  # keep terminal clean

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

        if parsed.path == "/api/runs":
            self._send_json({"runs": _list_available_runs()})
            return

        if parsed.path == "/api/images":
            run_id = (qs.get("run_id") or [""])[0]
            if not _SAFE_ID.match(run_id):
                self._send_json({"error": "Invalid run_id"}, 400)
                return
            self._send_json({"run_id": run_id, "images": inspect_webp_reports(run_id)})
            return

        if parsed.path == "/api/image":
            run_id = (qs.get("run_id") or [""])[0]
            name = (qs.get("name") or [""])[0]
            if not _SAFE_ID.match(run_id) or not _SAFE_IMG.match(name):
                self.send_error(HTTPStatus.BAD_REQUEST, "Invalid image request")
                return
            img_path = DEFAULT_ORFS_FLOW / "reports" / "nangate45" / "gcd" / run_id / name
            if not img_path.exists():
                self.send_error(HTTPStatus.NOT_FOUND, "Image not found")
                return
            data = img_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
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
            dig = build_run_digest("nangate45", "gcd", run_id, clock_period_ns=clk, include_sta_paths=True)
            self._send_json(dig)
            return

        self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        try:
            body = json.loads(raw)
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON body"}, 400)
            return

        if self.path == "/api/chat":
            prompt = str(body.get("prompt", "")).strip()
            if not prompt:
                self._send_json({"error": "Prompt is required"}, 400)
                return
            pending: dict[str, Any] = {}

            def ui_hitl(tool_name: str, args: dict[str, Any]) -> bool:
                if tool_name == "run_flow" and not pending:
                    pending["args"] = args
                return False  # pause and let user click Approve in browser

            try:
                res = run_agent(user_prompt=prompt, max_steps=6, hitl_fn=ui_hitl)
                self._send_json({
                    "final_response": res["final_response"],
                    "trace": res["trace"],
                    "pending_run": pending.get("args"),
                })
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return

        if self.path == "/api/approve_run":
            try:
                rec = run_flow(
                    clock_period_ns=body["clock_period_ns"],
                    core_utilization=body.get("core_utilization", 55),
                    place_density_lb_addon=body.get("place_density_lb_addon", 0.20),
                    abc_area=body.get("abc_area", 1),
                    tns_end_percent=body.get("tns_end_percent", 100),
                )
                self._send_json(rec)
            except Exception as exc:
                self._send_json({"error": str(exc)}, 500)
            return

        self.send_error(HTTPStatus.NOT_FOUND)


def main() -> None:
    parser = argparse.ArgumentParser(description="Launch PDAgent browser IDE Workbench.")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), WorkbenchHandler)
    print(f"PDAgent Workbench running at http://localhost:{args.port} (press Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
