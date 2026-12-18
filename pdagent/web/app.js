const STAGES = [
  ["synth", "Synthesis"], ["floorplan", "Floorplan & PDN"], ["place", "Placement"],
  ["cts", "Clock tree"], ["route", "Routing"], ["finish", "Signoff"],
];
let state = { sid: "gcd_01", data: null, selectedCp: null, tab: "layout", dtab: "orfs", activeImg: null, zoom: 1, panX: 0, panY: 0 };
const $ = (id) => document.getElementById(id);

async function api(path, body = null) {
  const opts = body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {};
  const r = await fetch(path, opts);
  const j = await r.json();
  if (!r.ok) throw new Error(j.error || r.statusText);
  return j;
}

async function init() {
  const { sessions } = await api("/api/v1/sessions");
  if (!sessions.length) await api("/api/v1/sessions", { session_id: "gcd_01", design: "gcd", platform: "nangate45" });
  await refreshSessions();
  await loadSession(state.sid);
  connectSSE();
  setInterval(pollHealth, 3000);
  pollHealth();
}

async function refreshSessions() {
  const { sessions } = await api("/api/v1/sessions");
  if (sessions.length && !sessions.includes(state.sid)) state.sid = sessions[0];
  $("sessionSelect").innerHTML = sessions.map((s) => `<option value="${s}" ${s === state.sid ? "selected" : ""}>${s}</option>`).join("");
}

async function pollHealth() {
  try {
    const h = await api("/api/v1/health");
    $("resMeter").textContent = `RAM ${h.mem_available_mb}/${h.mem_total_mb}MB · Disk ${h.disk_free_gb}GB free · Lock: ${h.heavy_busy ? h.heavy_owner : "free"}`;
    const sp = $("statusPill");
    sp.textContent = h.heavy_busy ? `Running: ${h.heavy_owner}` : "Idle";
    sp.className = "pill " + (h.heavy_busy ? "pill-run" : "pill-idle");
  } catch {}
}

async function loadSession(sid) {
  state.sid = sid;
  state.data = await api(`/api/v1/sessions/${sid}/state`);
  const d = state.data.state.design;
  $("designBadge").textContent = `${d.design} / ${d.platform}`;
  $("branchCount").textContent = `${state.data.branches.length} branch${state.data.branches.length === 1 ? "" : "es"}`;
  $("sessionSelect").value = state.sid;
  if (!state.selectedCp && state.data.checkpoints.length) {
    state.selectedCp = state.data.checkpoints[state.data.checkpoints.length - 1].checkpoint_id;
  }
  if (state.selectedCp) { $("activeCpBadge").textContent = `Selected: ${state.selectedCp}`; $("tclPrompt").textContent = `${state.selectedCp}>`; }
  renderFlowMap();
  renderMissionLog();
  renderInspector();
}

function renderFlowMap() {
  const branches = state.data.branches;
  const cps = state.data.checkpoints;
  const attempts = state.data.state.attempts || [];
  const rowH = 52, colW = 34, padL = 104, padT = 24;
  const w = padL + Math.max(1, branches.length) * colW + 24;
  const h = padT + STAGES.length * rowH + 16;
  const bIdx = Object.fromEntries(branches.map((b, i) => [b.branch_id, i]));
  const cpMap = Object.fromEntries(cps.map((c) => [c.checkpoint_id, c]));
  let svg = `<svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">`;
  branches.forEach((b, i) => {
    const x = padL + i * colW;
    svg += `<text x="${x}" y="14" text-anchor="middle" fill="#8b949e" font-size="11">b${i + 1}</text>`;
    if (b.parent_checkpoint_id && cpMap[b.parent_checkpoint_id]) {
      const p = cpMap[b.parent_checkpoint_id];
      const px = padL + (bIdx[p.branch_id] ?? 0) * colW;
      const py = padT + STAGES.findIndex(([k]) => k === p.stage) * rowH;
      svg += `<path d="M ${px} ${py} C ${px} ${py + 26}, ${x} ${py + 10}, ${x} ${py + rowH}" fill="none" stroke="#d29922" stroke-width="1.5" stroke-dasharray="4 3"/>`;
    }
  });
  STAGES.forEach(([key, label], r) => {
    const y = padT + r * rowH;
    svg += `<text x="8" y="${y + 4}" fill="#c9d1d9" font-size="12">${label}</text>`;
    branches.forEach((b, c) => {
      const x = padL + c * colW;
      if (r < STAGES.length - 1) svg += `<line x1="${x}" y1="${y}" x2="${x}" y2="${y + rowH}" stroke="#30363d" stroke-width="1.5"/>`;
      const cp = [...cps].reverse().find((item) => item.branch_id === b.branch_id && item.stage === key);
      const fail = !cp && [...attempts].reverse().find((a) => a.branch_id === b.branch_id && a.stage === key && a.status !== "ok");
      const running = state.data.state.active_branch.branch_id === b.branch_id && state.data.state.stages[key]?.status === "running";
      const fill = running ? "#39c5cf" : cp ? (cp.verification_status === "failed" ? "#f85149" : "#3fb950") : fail ? "#f85149" : "#21262d";
      const ring = cp && cp.checkpoint_id === state.selectedCp ? 'stroke="#58a6ff" stroke-width="3"' : 'stroke="#30363d" stroke-width="1.5"';
      const click = cp ? `data-cp="${cp.checkpoint_id}" style="cursor:pointer"` : "";
      svg += `<circle cx="${x}" cy="${y}" r="9" fill="${fill}" ${ring} ${click}><title>${label} (${b.branch_id})${cp ? " · " + cp.checkpoint_id : fail ? " · FAILED" : ""}</title></circle>`;
    });
  });
  svg += "</svg>";
  $("flowGraph").innerHTML = svg;
  $("flowGraph").querySelectorAll("circle[data-cp]").forEach((el) => el.addEventListener("click", () => selectCheckpoint(el.dataset.cp)));
}

function selectCheckpoint(cpId) {
  state.selectedCp = cpId;
  $("activeCpBadge").textContent = `Selected: ${cpId}`;
  $("tclPrompt").textContent = `${cpId}>`;
  renderFlowMap();
  renderInspector();
}

function renderMissionLog() {
  const logs = state.data.mission_log || [];
  if (!logs.length) {
    $("missionLog").innerHTML = `<div class="card"><div class="card-title">Ready</div><p class="muted">Enter a PD goal below (e.g. <code>Run synthesis to signoff at 55% utilization</code>) to generate a FlowPlan. Zero manual stage buttons.</p></div>`;
    return;
  }
  $("missionLog").innerHTML = logs.map((ev) => {
    if (ev.event === "plan_proposed") {
      const p = ev.plan;
      return `<div class="card plan"><div class="card-title"><span>FlowPlan · ${p.plan_id} (${p.envelope.mode})</span><button class="btn-primary" data-approve-plan="${p.plan_id}">Approve Plan</button></div><div><b>Goal:</b> ${p.goal}</div><div class="muted">Stages: ${(p.stage_labels || p.stages).join(" → ")} · Knobs: ${JSON.stringify(p.knobs)}</div></div>`;
    }
    if (ev.event === "stage_finished") {
      return `<div class="card stage-ok"><span><b>${ev.stage_label || ev.stage}</b> · ${ev.branch_id} · ${ev.duration_s}s (${ev.verification_status})</span><span class="chip" data-cp="${ev.checkpoint_id}">${ev.checkpoint_id}</span></div>`;
    }
    if (ev.event === "incident_opened") {
      return `<div class="card incident"><div class="card-title"><span>Incident in ${ev.incident.stage}</span><span class="badge-fail">${(ev.incident.error_codes || []).join(", ")}</span></div><div class="muted">Category: ${ev.category} · Upstream: ${ev.upstream_stage || "local"}</div></div>`;
    }
    if (ev.event === "diagnosis_posted") {
      const rc = ev.root_cause;
      const chips = (rc.evidence || []).map((x) => `<span class="chip">${x}</span>`).join(" ");
      return `<div class="card plan"><div class="card-title"><span>Diagnosis · ${rc.category}</span><span class="muted">${Math.round((rc.confidence || 0) * 100)}% conf</span></div><div>${rc.hypothesis}</div><div style="margin-top:4px">${chips}</div></div>`;
    }
    if (ev.event === "approval_requested") {
      const opts = (ev.options && ev.options.length) ? ev.options : [ev.change];
      const rows = opts.map((c) => {
        const ok = c.kind === "retry" || c.kind === "rollback";
        const btn = ok ? `<button class="btn-primary" data-approve-change="${c.change_id}">Approve ${c.kind}</button>` : `<span class="badge-fail">Manual review</span>`;
        return `<div style="margin-top:6px;padding-top:6px;border-top:1px solid #30363d;display:flex;justify-content:space-between;align-items:center;gap:8px"><div><div>${c.rationale}</div><div class="muted">Params: ${JSON.stringify(c.params_delta)} · ~${c.est_cost_stages} stages</div></div>${btn}</div>`;
      }).join("");
      return `<div class="card approval"><div class="card-title"><span>Strategist Proposal</span><span class="muted">${ev.envelope_reason || ""}</span></div>${rows}</div>`;
    }
    if (ev.event === "signoff_judged") {
      return `<div class="card"><div class="card-title"><span>Signoff Judge · ${ev.checkpoint_id}</span><span class="badge-${ev.verification_status === "passed" ? "pass" : "fail"}">${ev.verification_status}</span></div></div>`;
    }
    if (ev.event === "analysis_posted") {
      const a = ev.analysis;
      const pRows = (a.power_table || []).map((r) => `<tr><td>${r.group}</td><td>${(r.internal_w*1e3).toFixed(3)}</td><td>${(r.switching_w*1e3).toFixed(3)}</td><td>${(r.leakage_w*1e3).toFixed(3)}</td><td><b>${(r.total_w*1e3).toFixed(3)} mW</b> (${r.pct}%)</td></tr>`).join("");
      const maxAbs = Math.max(0.01, ...(a.critical_paths || []).map((p) => Math.abs(p.slack_ns)));
      const bars = (a.critical_paths || []).map((p, i) => {
        const bw = Math.max(8, Math.round((Math.abs(p.slack_ns) / maxAbs) * 140));
        const col = p.slack_ns < 0 ? "#f85149" : "#3fb950";
        return `<g transform="translate(0,${i*20})"><text x="0" y="13" fill="#c9d1d9" font-size="10">${p.endpoint.slice(-26)}</text><rect x="175" y="3" width="${bw}" height="12" rx="2" fill="${col}"/><text x="${180+bw}" y="13" fill="#8b949e" font-size="10">${p.slack_ns.toFixed(3)}ns</text></g>`;
      }).join("");
      const svg = bars ? `<svg width="100%" height="${(a.critical_paths.length)*20 + 6}">${bars}</svg>` : "";
      const recs = (a.recommendations || []).map((r) => `<li>${r}</li>`).join("");
      return `<div class="card plan"><div class="card-title"><span>Analyst · ${a.checkpoint_id}</span><span class="muted">${a.platform}</span></div>${pRows ? `<table><tr><th>Group</th><th>Int(mW)</th><th>Sw(mW)</th><th>Leak(mW)</th><th>Total</th></tr>${pRows}</table>` : ""}${svg}<ul style="margin:6px 0 0 16px;font-size:12px">${recs}</ul></div>`;
    }
    if (ev.event === "comparison_posted") {
      const c = ev.comparison;
      const rows = (c.rows || []).map((r) => `<tr><td>${r.metric}</td><td>${r.before ?? "—"}</td><td>${r.after ?? "—"}</td><td>${r.delta ?? "—"}</td></tr>`).join("");
      return `<div class="card plan"><div class="card-title"><span>Compare · ${c.cp_a} → ${c.cp_b}</span></div><table><tr><th>Metric</th><th>Before</th><th>After</th><th>Delta</th></tr>${rows}</table></div>`;
    }
    if (ev.event === "run_completed") {
      return `<div class="card stage-ok"><span><b>Run Completed</b> on ${ev.branch_id}</span>${ev.checkpoint_id ? `<span class="chip" data-cp="${ev.checkpoint_id}">${ev.checkpoint_id}</span>` : ""}</div>`;
    }
    return `<div class="card"><span class="muted">[${ev.event}] ${ev.stage || ev.message || ev.goal || ""}</span></div>`;
  }).join("");
  $("missionLog").querySelectorAll("[data-cp]").forEach((el) => el.addEventListener("click", () => selectCheckpoint(el.dataset.cp)));
  $("missionLog").querySelectorAll("[data-approve-plan]").forEach((el) => el.addEventListener("click", async () => { el.disabled = true; await api(`/api/v1/sessions/${state.sid}/approve`, { plan_id: el.dataset.approvePlan }); }));
  $("missionLog").querySelectorAll("[data-approve-change]").forEach((el) => el.addEventListener("click", async () => { el.disabled = true; await api(`/api/v1/sessions/${state.sid}/approve`, { change_id: el.dataset.approveChange }); }));
  $("missionLog").scrollTop = $("missionLog").scrollHeight;
}

async function renderInspector() {
  const body = $("inspectorBody");
  if (!state.selectedCp) { body.innerHTML = `<p class="muted">Select a checkpoint node in the Flow Map to inspect its layout, QoR gates, and artifacts.</p>`; return; }
  try {
    const info = await api(`/api/v1/sessions/${state.sid}/checkpoints/${state.selectedCp}/artifacts`);
    const cp = info.checkpoint;
    if (state.tab === "layout") {
      $("canvasControls").style.display = "flex";
      if (!info.images.length) {
        if (cp.stage === "synth") {
          $("viewPills").innerHTML = "";
          body.innerHTML = `<div class="viewport"><div style="text-align:center;color:#8b949e"><div style="font-size:14px;color:#e6edf3;margin-bottom:6px">${cp.checkpoint_id} · SYNTHESIS (${cp.variant})</div><div>Gate-level netlist ready. Run Floorplan &amp; PDN to generate physical die geometry.</div></div></div>`;
        } else {
          $("viewPills").innerHTML = `<button class="vpill active">live_odb (${cp.stage})</button>`;
          body.innerHTML = `<div class="viewport" id="chipViewport"><img id="chipImg" src="/api/v1/sessions/${state.sid}/checkpoints/${cp.checkpoint_id}/svg" style="transform:translate(${state.panX}px,${state.panY}px) scale(${state.zoom})"/></div>`;
          bindViewportPanZoom();
        }
      } else {
        if (!state.activeImg || !info.images.includes(state.activeImg)) {
          state.activeImg = info.images.find((n) => n.includes("all")) || info.images.find((n) => n.includes("routing")) || info.images[0];
        }
        $("viewPills").innerHTML = info.images.map((im) => `<button class="vpill ${im === state.activeImg ? "active" : ""}" data-img="${im}">${im.replace(/^final_/, "").replace(/\.(webp|png)$/i, "")}</button>`).join("");
        $("viewPills").querySelectorAll(".vpill").forEach((b) => b.addEventListener("click", () => { state.activeImg = b.dataset.img; renderInspector(); }));
        body.innerHTML = `<div class="viewport" id="chipViewport"><img id="chipImg" src="/api/v1/sessions/${state.sid}/checkpoints/${cp.checkpoint_id}/image/${state.activeImg}" style="transform:translate(${state.panX}px,${state.panY}px) scale(${state.zoom})"/></div>`;
        bindViewportPanZoom();
      }
    } else if (state.tab === "qor") { $("canvasControls").style.display = "none";
      const gates = info.gates || [];
      const rj = info.report_json || {};
      const gRows = gates.map((g) => `<tr><td>${g.gate}</td><td class="badge-${g.status === "pass" ? "pass" : g.status === "fail" ? "fail" : "nr"}">${g.status}</td><td>${g.value ?? "—"}</td><td>${g.threshold}</td></tr>`).join("");
      body.innerHTML = `<b>Verification:</b> ${cp.verification_status}<table><tr><th>Gate</th><th>Status</th><th>Value</th><th>Target</th></tr>${gRows || '<tr><td colspan="4" class="muted">Gates run at Signoff</td></tr>'}</table>` + (Object.keys(rj).length ? `<table><tr><th>Metric</th><th>Value</th></tr><tr><td>Setup WNS</td><td>${rj.finish__timing__setup__ws ?? "—"} ns</td></tr><tr><td>Setup TNS</td><td>${rj.finish__timing__setup__tns ?? "—"} ns</td></tr><tr><td>Utilization</td><td>${rj.finish__design__instance__utilization ?? "—"}</td></tr><tr><td>Total Power</td><td>${rj.finish__power__total ?? "—"} W</td></tr></table>` : "");
    } else { $("canvasControls").style.display = "none";
      body.innerHTML = `<table><tr><th>Field</th><th>Value</th></tr><tr><td>Checkpoint</td><td>${cp.checkpoint_id}</td></tr><tr><td>Branch</td><td>${cp.branch_id}</td></tr><tr><td>Variant</td><td>${cp.variant}</td></tr><tr><td>ODB</td><td class="muted">${cp.odb_path}</td></tr><tr><td>ODB SHA256</td><td class="muted">${(cp.odb_sha256 || "").slice(0, 16)}…</td></tr></table>`;
    }
  } catch (e) { body.innerHTML = `<p class="badge-fail">${e.message}</p>`; }
}

function connectSSE() {
  const es = new EventSource("/api/v1/events");
  es.onmessage = () => {};
  ["session_ready", "plan_proposed", "plan_approved", "stage_started", "stage_finished", "incident_opened", "diagnosis_posted", "approval_requested", "signoff_judged", "analysis_posted", "comparison_posted", "run_completed", "run_stopped", "tcl_executed"].forEach((evName) => {
    es.addEventListener(evName, (e) => {
      const ev = JSON.parse(e.data);
      $("eventLog").textContent += `[${ev.id}] ${ev.event} ${ev.stage || ev.checkpoint_id || ""}\n`;
      if (ev.command && Array.isArray(ev.command)) $("orfsLog").textContent += `\n$ ${ev.command.join(" ")}\n-> ${ev.status} (${ev.duration_s}s)\n`;
      const hud = $("liveHud");
      if (ev.event === "stage_started") { hud.className = "live-hud"; hud.textContent = `Running ${ev.stage_label || ev.stage} on ${ev.branch_id || "active branch"}...`; }
      else if (ev.event === "incident_opened") { hud.className = "live-hud hud-err"; hud.textContent = `Incident in ${ev.incident.stage}: ${(ev.incident.error_codes || []).join(", ")} — diagnosing...`; $("orfsLog").textContent += `\n[INCIDENT] ${(ev.incident.error_codes || []).join(", ")}\n${ev.incident.output_tail || ""}\n`; }
      else if (ev.event === "diagnosis_posted") { hud.className = "live-hud hud-err"; hud.textContent = `Diagnosis: ${ev.root_cause.hypothesis}`; }
      else if (ev.event === "stage_finished" || ev.event === "run_completed" || ev.event === "run_stopped") { hud.className = "live-hud hidden"; }
      if (ev.session_id === state.sid) {
        if (ev.checkpoint_id) state.selectedCp = ev.checkpoint_id;
        loadSession(state.sid);
      }
    });
  });
}

$("composerForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const txt = $("goalInput").value.trim();
  if (!txt) return;
  $("goalInput").value = "";
  $("sendBtn").disabled = true;
  $("missionLog").innerHTML += `<div class="card user-prompt-card" style="border-left:3px solid #8b949e"><div class="card-title"><span>You</span><span class="muted">Working...</span></div><div>${txt}</div></div>`;
  $("missionLog").scrollTop = $("missionLog").scrollHeight;
  try {
  if (txt.startsWith("/stop")) { await api(`/api/v1/sessions/${state.sid}/stop`, {}); return; }
  if (txt.startsWith("/tcl ") && state.selectedCp) {
    const res = await api(`/api/v1/sessions/${state.sid}/tcl`, { checkpoint_id: state.selectedCp, command: txt.slice(5).trim() });
    $("tclOut").textContent += `\n${state.selectedCp}> ${res.command}\n${res.output}\n(${res.duration_s}s)\n`;
    return;
  }
  const low = txt.toLowerCase();
  if (low.startsWith("/fork ")) {
    const toks = txt.split(/\s+/);
    const stage = toks[1];
    const params = {};
    toks.slice(2).forEach((kv) => { const [k, v] = kv.split("="); if (k && v) params[k] = isNaN(Number(v)) ? v : Number(v); });
    await api(`/api/v1/sessions/${state.sid}/fork`, { stage, params });
    await loadSession(state.sid);
    return;
  }
  if (low.startsWith("/eco") && state.selectedCp) {
    const ecoCmd = txt.slice(4).trim() || "repair_timing -setup";
    await api(`/api/v1/sessions/${state.sid}/eco`, { checkpoint_id: state.selectedCp, eco_tcl: ecoCmd });
    return;
  }
  if (low.startsWith("/compare ")) {
    const [, a, b] = txt.split(/\s+/);
    if (a && b) { await api(`/api/v1/sessions/${state.sid}/compare`, { cp_a: a, cp_b: b }); await loadSession(state.sid); return; }
  }
  if ((low.startsWith("/analyze") || /^(why|analyze|inspect|explain|what.*timing|what.*power|how.*power)/i.test(low)) && state.selectedCp) {
    await api(`/api/v1/sessions/${state.sid}/analyze`, { checkpoint_id: state.selectedCp, question: txt });
    await loadSession(state.sid);
    return;
  }
  await api(`/api/v1/sessions/${state.sid}/plan`, { goal: txt, mode: $("modeSelect").value });
  await loadSession(state.sid);
  } catch (err) {
    $("missionLog").innerHTML += `<div class="card incident"><div class="card-title"><span>Request Error</span></div><div>${err.message}</div></div>`;
  } finally {
    $("sendBtn").disabled = false;
  }
});

$("tclForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const cmd = $("tclInput").value.trim();
  if (!cmd || !state.selectedCp) return;
  $("tclInput").value = "";
  const res = await api(`/api/v1/sessions/${state.sid}/tcl`, { checkpoint_id: state.selectedCp, command: cmd });
  $("tclOut").textContent += `\n${state.selectedCp}> ${res.command}\n${res.output}\n(${res.duration_s}s)\n`;
  $("tclOut").scrollTop = $("tclOut").scrollHeight;
});

$("sessionSelect").addEventListener("change", (e) => { state.selectedCp = null; loadSession(e.target.value); });
$("newSessionBtn").addEventListener("click", async () => {
  const sid = prompt("New session ID (e.g. gcd_02 or aes_01):", `gcd_${Date.now().toString().slice(-3)}`);
  if (!sid) return;
  const design = sid.startsWith("aes") ? "aes" : "gcd";
  await api("/api/v1/sessions", { session_id: sid, design, platform: "nangate45" });
  await refreshSessions();
  state.selectedCp = null;
  await loadSession(sid);
});
$("stopBtn").addEventListener("click", () => api(`/api/v1/sessions/${state.sid}/stop`, {}));
$("toggleDockBtn").addEventListener("click", () => { $("consoleDock").classList.toggle("collapsed"); $("toggleDockBtn").textContent = $("consoleDock").classList.contains("collapsed") ? "Expand" : "Collapse"; });
document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => { document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active")); b.classList.add("active"); state.tab = b.dataset.tab; renderInspector(); }));
document.querySelectorAll(".dtab").forEach((b) => b.addEventListener("click", () => { document.querySelectorAll(".dtab").forEach((x) => x.classList.remove("active")); b.classList.add("active"); document.querySelectorAll(".dpanel").forEach((p) => p.classList.remove("active")); $("dtab-" + b.dataset.dtab).classList.add("active"); }));
init();

function applyTransform() { const img = $("chipImg"); if (img) img.style.transform = `translate(${state.panX}px,${state.panY}px) scale(${state.zoom})`; $("zoomResetBtn").textContent = `${Math.round(state.zoom * 100)}%`; }
function bindViewportPanZoom() {
  const vp = $("chipViewport"); if (!vp) return;
  let dragging = false, sx = 0, sy = 0;
  vp.addEventListener("wheel", (e) => { e.preventDefault(); state.zoom = Math.min(6, Math.max(0.5, state.zoom * (e.deltaY < 0 ? 1.15 : 0.87))); applyTransform(); }, { passive: false });
  vp.addEventListener("mousedown", (e) => { dragging = true; sx = e.clientX - state.panX; sy = e.clientY - state.panY; });
  window.addEventListener("mousemove", (e) => { if (!dragging) return; state.panX = e.clientX - sx; state.panY = e.clientY - sy; applyTransform(); });
  window.addEventListener("mouseup", () => { dragging = false; });
}
$("zoomInBtn").addEventListener("click", () => { state.zoom = Math.min(6, state.zoom * 1.25); applyTransform(); });
$("zoomOutBtn").addEventListener("click", () => { state.zoom = Math.max(0.5, state.zoom * 0.8); applyTransform(); });
$("zoomResetBtn").addEventListener("click", () => { state.zoom = 1; state.panX = 0; state.panY = 0; applyTransform(); });
