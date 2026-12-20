# PDAgent 2.0 — End-to-End Student QA & Validation Lab Manual

**Target Repository:** `https://github.com/ghjshsj4-dev/pdagent` (`main` branch, commit `35e407d`)  
**Environment:** GitHub Codespaces Free Tier (2-core CPU, 8 GB RAM, pinned OpenROAD container `openroad/orfs:26Q4-615-g8ba54e723`)  
**Prerequisites:** Only a GitHub account (no local Linux, Docker, or EDA installation required)

---

## Welcome, QA & Validation Team

In real VLSI and EDA engineering teams, you do not just "run a tutorial"—you **qualify a tool** before trusting it on a real tapeout. In this lab, you are acting as a **QA / Validation Engineer** following a 6-step engineering loop:

> **Understand → Set up → Run → Inspect → Challenge → Report**

**Important mindset rule:** Finding a bug, a confusing UI state, a doc mismatch, or an unexpected timing result—and documenting it clearly with terminal logs or screenshots—is a **successful lab outcome**, not a failure.

---

## 1. Plain-English Architecture Overview & Repo Map

You do **not** need to read Python source code to understand PDAgent 2.0. The entire system is five clean building blocks:

1. **OpenROAD / ORFS (The Real Physical Design Engine):** Runs actual RTL-to-GDSII synthesis, floorplanning, placement, clock tree synthesis (CTS), routing, static timing analysis (OpenSTA), and layout image rendering (`.webp`) inside `/OpenROAD-flow-scripts/flow`.
2. **PDAgent Optimizer & LLM Engine:** Decides which PD knobs (`clock_period_ns`, `CORE_UTILIZATION`, `PLACE_DENSITY_LB_ADDON`, `ABC_AREA`, `TNS_END_PERCENT`) to try next—either deterministically (`gp_bo`, `stage_aware_agent`) or using a live AI model (`llm_stage_agent` via Gemini).
3. **Skills & Curated RAG (Domain Grounding):** Feeds structured OpenROAD stage rules (`SKILL.md` files for synthesis, placement, routing, and signoff) and curated PD knowledge cards (`knowledge/*.md`, such as `08_abc_area_vs_delay.md`) into the AI so it avoids blind textbook mistakes.
4. **Guardrails, HITL & Fail-Closed Signoff (Safety Layer):**
   - **HITL (Human-in-the-Loop):** In `Guided` mode, PDAgent proposes a plan and **waits for you to click Approve or Reject** before touching OpenROAD.
   - **Fail-Closed Signoff:** A candidate is only marked `PASS` / `BEST` if `Setup WNS >= 0`, `Hold WNS >= 0`, `DRC == 0`, and `DRV == 0`. Negative slack is always marked `FAIL`, even when DRC is `0`.
   - **Read-Only Tcl & Typed ECOs:** Blocks shell escapes (`exec ls`), file redirects (`>`), and raw `eco_tcl` injection.
5. **Workbench Web UI & MCP Server (Interfaces):** A browser cockpit on port `8000` (with Chip Layout viewer, QoR & Gates, Flow Map, and Read-Only OpenROAD Tcl dock) plus a read-only MCP stdio server (`pdagent.mcp_server`) for external AI agents.

### Repository Map (Where Everything Lives)

| Path | What It Does |
| :--- | :--- |
| `README.md` | Project overview and quickstart commands |
| `.devcontainer/` | Pinned Docker image (`openroad/orfs:26Q4-615-g8ba54e723`) used by Codespaces |
| `pyproject.toml` | Python package definition and CLI entry points (`pdagent-v1`, `pdagent-bench`) |
| `Makefile` | One-word shortcuts: `make test`, `make smoke`, `make test-live`, `make bench-offline` |
| `src/pdagent/` | Core package (runner, metrics, optimizers, LLM strategy, skills, web server & UI, MCP) |
| `designs/profiles/` | TOML design/PDK configs (`gcd_nangate45.toml`, `gcd_sky130hd.toml`, `aes_nangate45.toml`) |
| `knowledge/` | 24 curated PD Markdown knowledge cards used by RAG |
| `tests/` | Automated offline unit tests (112+ tests) and live OpenROAD tests (7 tests) |
| `.github/workflows/` | GitHub Actions CI that tests `gcd_nangate45`, `aes_nangate45`, and `gcd_sky130hd` |

---

## 2. Step-by-Step Fork & GitHub Codespaces Setup

Follow every click in order:

1. **Sign in to GitHub** at `https://github.com`.
2. **Open the course repository:** go to `https://github.com/ghjshsj4-dev/pdagent`.
3. **Fork the repository to your own account:**
   - Click the **Fork** button near the top-right corner.
   - Keep the repository name as `pdagent` and ensure **"Copy the `main` branch only"** is checked.
   - Click **Create fork**. Wait ~5 seconds until you are on `https://github.com/<your-username>/pdagent`.
4. **Launch a GitHub Codespace on `main`:**
   - Click the green **`<> Code`** button.
   - Click the **Codespaces** tab (next to Local).
   - Click **Create codespace on main**.
5. **Wait 3–5 minutes for the container to boot:**
   - The first boot pulls the pinned OpenROAD image (`openroad/orfs:26Q4-615-g8ba54e723`) and opens VS Code in your browser.
   - Do not refresh while the "Building container..." log is progressing.
6. **Open the integrated Terminal:**
   - Press **`Ctrl + ~`** (backtick) — or click the top-left menu **`☰` → Terminal → New Terminal**.
7. **Verify your working directory:**
   ```bash
   pwd
   ```
   **Expected output:**
   ```text
   /workspaces/pdagent
   ```
   *(If you are not in `/workspaces/pdagent`, run `cd /workspaces/pdagent`.)*

---

## 3. Verified Environment Setup & Tool Checks

Run these exact commands in your Codespaces terminal.

> **Do NOT use `--no-build-isolation`** with `pip install -e .`—doing so causes a `Cannot import setuptools.build_meta` build error in this container.

```bash
cd /workspaces/pdagent

# 1. Create the virtual environment (only if it doesn't exist yet)
if [ ! -d .venv ]; then python3 -m venv .venv; fi

# 2. Install pdagent in editable mode (takes ~15-30 seconds)
.venv/bin/pip install -e .

# 3. Verify Python and pdagent installation
.venv/bin/python --version
.venv/bin/python -c "import pdagent; print('pdagent version:', pdagent.__version__)"

# 4. Verify OpenROAD is installed and runnable inside ORFS
cd /OpenROAD-flow-scripts/flow && source ../env.sh && openroad -version && cd /workspaces/pdagent
```

**Expected output (similar to):**
- `Python 3.1x.x`
- `pdagent version: 2.0.0`
- An OpenROAD version string (e.g., `26Q4-...` or `v2.0-...`) followed by returning cleanly to `/workspaces/pdagent`.

---

## 4. Phase 1 — Offline & Live CLI Verification

Before opening the web UI, prove that both the software test suite and the real OpenROAD RTL-to-GDSII flow work from the command line.

### 4.1 Run the Offline Regression Suite (`make test`, ~7 seconds)
```bash
cd /workspaces/pdagent
make test
```
**Expected output:**
- Ends with `Ran 112 tests in ~7s` and **`OK`**.
- *(Optional bonus check for the new V2 Workbench UI tests: `.venv/bin/python -m unittest tests/test_workbench_v2.py -v` — `Ran 5 tests ... OK`.)*

### 4.2 Run the Live OpenROAD Smoke Test (`make smoke`, ~50–60 seconds)
This runs a full RTL-to-GDSII flow (`synth → floorplan → place → cts → route → finish`) on `gcd` using the `nangate45` PDK:
```bash
make smoke
```
**Expected output (last line):**
```text
SMOKE OK | setup_ws: -0.1697... ns | setup_tns: -7.54... ns | util: 0.85... | power: 0.0039... W | webps: 7
```
*(Negative `setup_ws` is normal for `gcd` default `constraint.sdc` because its `0.25 ns` / `4 GHz` clock target is intentionally aggressive.)*

### 4.3 Run the Live OpenROAD Integration Tests (`make test-live`, ~60–75 seconds)
```bash
make test-live
```
**Expected output:** Ends with `Ran 7 tests in ~70s` and **`OK`**.

### 4.4 Inspect Real Signoff Metrics & `.webp` Layout Artifacts
Run this to read the exact OpenROAD `6_report.json` metrics and list the rendered chip layout images produced by `make smoke`:
```bash
.venv/bin/python - << 'EOF'
import glob, json
rep = "/OpenROAD-flow-scripts/flow/logs/nangate45/gcd/smoke_01/6_report.json"
d = json.load(open(rep))
print("6_report.json:", rep)
print("  Setup WNS (ns):", d.get("finish__timing__setup__ws"))
print("  Setup TNS (ns):", d.get("finish__timing__setup__tns"))
print("  Utilization   :", d.get("finish__design__instance__utilization"))
print("  Total Power(W):", d.get("finish__power__total"))
print("  DRC Errors    :", d.get("detailedroute__route__drc_errors"))
print("  DRV Violations:", d.get("finish__timing__drv__max_slew"), d.get("finish__timing__drv__max_cap"), d.get("finish__timing__drv__max_fanout"))

imgs = sorted(glob.glob("/OpenROAD-flow-scripts/flow/reports/nangate45/gcd/smoke_01/*.webp"))
print("\nRendered .webp layout images:")
for p in imgs:
    print(" ", p)
EOF
```
**Expected output:** Real numeric metrics (`DRC Errors: 0`) and `.webp` paths under `/OpenROAD-flow-scripts/flow/reports/nangate45/gcd/smoke_01/` (including `final_all.webp`, `final_clocks.webp`, `final_congestion.webp`, `final_ir_drop.webp`, `final_placement.webp`, `final_routing.webp`).

---

## 5. Phase 2 — Live Workbench UI & API Lab (No API Key Required)

In this phase you will run real multi-PDK optimization (`sky130hd`) using deterministic Bayesian optimization (`gp_bo`)—no Gemini API key needed yet.

### 5.1 Start the Workbench Server
```bash
cd /workspaces/pdagent
.venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000
```
Leave this terminal running!

### 5.2 Verify the REST API (in a Second Terminal Tab)
Click the **`+`** icon on the right side of the VS Code terminal bar to open a **second terminal tab**, then run:
```bash
curl -s http://127.0.0.1:8000/api/v2/status | python3 -m json.tool
```
**Expected output:** JSON showing `"version": "2.0.0"`, `"designs": ["aes_nangate45", "gcd_nangate45", "gcd_sky130hd"]`, `"strategies"` including `gp_bo`, `stage_aware_agent`, `llm_stage_agent`, and `"stage_skills"`.

### 5.3 Open Port 8000 in Your Browser
1. Click the **Ports** tab next to Terminal at the bottom of VS Code.
2. Find Port **`8000`**, hover over its **Forwarded Address**, and click the **Globe icon (Open in Browser)**.
3. *(Tip)* Press **`F12`** → **Console** tab in your browser to keep an eye out for any JavaScript errors.

### 5.4 Run Multi-PDK `gp_bo` Optimization with HITL Approval
1. **Check Autonomy Mode (top-right):** Confirm the dropdown says **`Guided`**.
2. **Create a `sky130hd` session (top-left):**
   - Click the **Design/PDK profile dropdown** (next to `+ New`) and choose **`gcd_sky130hd (gcd / sky130hd)`**.
   - Click **`+ New`** and click **OK** on the suggested session name (e.g., `gcd_sky130hd_...`).
   - Confirm the topbar badge now reads **`gcd / sky130hd`**.
3. **Switch to Optimize (V2) mode (bottom-left above the prompt input):**
   - Change **`Single Flow (V1)`** → **`Optimize (V2)`**.
   - Set **Strategy** = `gp_bo`.
   - Set **Budget** = `2 trials` (or `1 trial` if short on time; ~45s per trial).
   - Leave **RAG** = `RAG: off`.
   - Type `Maximize valid Fmax on sky130hd with 0 DRC` and click **`Optimize`**.
4. **Verify HITL Blocking:**
   - A yellow **`V2 Optimize Proposal`** card appears in **Mission Log** with **`Approve`** and **`Reject`** buttons.
   - Notice the topbar status pill stays **`Idle`**—OpenROAD will **not** start until you click **`Approve`**.
5. **Click `Approve`** and wait ~1.5 minutes for the trials to complete.
6. **Inspect Chip Layout & QoR:**
   - Once trials finish, click the **`cand_01`** (or **`cand_02`**) row in the **V2 Candidate Comparison** table.
   - The **Chip Layout** tab loads the rendered OpenROAD `.webp` layout! Click the top **view pills** (`all`, `clocks`, `congestion`, `ir_drop`, `placement`, `routing`) and scroll/drag to pan and zoom.
   - Click the **QoR & Gates** tab to inspect `Clk(ns)`, `WNS(ns)`, `Fmax`, `Area`, `Pwr(mW)`, `DRC/DRV`, and `Status`.
   - **Check Fail-Closed Signoff:** Notice that any trial with negative `WNS` (e.g. `-0.35 ns`) is marked **`FAIL`** even when `DRC/DRV` is **`0 / 0`**. Only trials with `WNS >= 0` and `DRC/DRV == 0 / 0` are marked **`PASS`** / **`BEST`**.

---

## 6. Phase 3 — Live Gemini AI (`llm_stage_agent` + Curated RAG + Skills)

Now let's plug in a real free Gemini API key and watch the AI reason over OpenROAD metrics, curated RAG cards, and `SKILL.md` stage rules.

### 6.1 Get a Free Google AI Studio API Key
1. Open `https://aistudio.google.com/apikey` in a new browser tab and sign in with your Google account.
2. Click **Create API key** → choose or create a default project → click **Copy**.
3. **Never commit or paste your API key into any file or GitHub Issue.**

### 6.2 Export Key + Model & Restart the Workbench Server
> **Critical for new Google AI Studio accounts:** Newly created accounts may receive `HTTP Error 404` for `gemini-2.5-flash`. Export **`PDAGENT_MODEL="gemini-3.5-flash-lite"`** alongside `GEMINI_API_KEY`!

1. Go to your **first terminal tab** (where `pdagent-v1 serve` is running) and press **`Ctrl + C`** to stop it.
2. Export both variables and restart the server in the **same terminal tab**:
   ```bash
   export GEMINI_API_KEY="paste-your-key-here"
   export PDAGENT_MODEL="gemini-3.5-flash-lite"

   echo "GEMINI_API_KEY set: $([ -n "${GEMINI_API_KEY:-}" ] && echo yes || echo no) | PDAGENT_MODEL=$PDAGENT_MODEL"

   .venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000
   ```

### 6.3 Run `llm_stage_agent` with Curated RAG on `gcd_nangate45`
1. Refresh the Workbench browser tab (Port `8000`).
2. In the topbar profile dropdown, select **`gcd_nangate45 (gcd / nangate45)`** → click **`+ New`** → click **OK**.
3. Above the prompt box:
   - Switch **`Single Flow (V1)`** → **`Optimize (V2)`**.
   - Set **Strategy** = **`llm_stage_agent`**.
   - Set **Budget** = **`2 trials`**.
   - Set **RAG** = **`RAG: curated`**.
4. Type `Maximize valid Fmax on gcd_nangate45 with 0 DRC and 0 DRV` and click **`Optimize`**.
5. Inspect the yellow HITL proposal card and click **`Approve`**.
6. Wait ~1.5–2 minutes for both trials to finish, then verify the live telemetry pills in **Mission Log** and **QoR & Gates**:
   - **`Model:`** shows your real Gemini model (e.g., `gemini-3.5-flash-lite`, **not** `deterministic`).
   - **`Calls: 2 · Tok: <non-zero>`** shows real LLM API calls and token count.
   - **`Docs:`** shows the exact curated RAG cards injected (e.g., `01_setup_timing_slack, 08_abc_area_vs_delay`).
   - **`Skills:`** shows the exact `SKILL.md` stage specs injected (`stage-finish, stage-place, stage-synth`).
   - Click **`cand_01`** or **`cand_02`** to view its rendered `.webp` chip layout!

---

## 7. Phase 4 — Live Security Guardrail Lab

Now put on your **red-team / QA hat** and try to break PDAgent's safety boundaries.

### 7.1 Test the `OpenROAD Tcl (READ_ONLY)` Allowlist in the UI
The Read-Only Tcl dock inspects a **V1 Flow Map checkpoint**.
1. Make sure you are on a `gcd_nangate45` session (e.g., `gcd_01`).
   - If the right-hand **Flow Map** has no colored circles yet, switch the bottom-left dropdown to **`Single Flow (V1)`**, type `Run floorplan at 55% utilization`, click **Send**, click **Approve**, and wait ~20 seconds for the green **Floorplan & PDN** circle to appear.
2. Click any green or red circle in the **Flow Map** (e.g., `cp_002_floorplan`).
3. In the bottom dock, click the **`OpenROAD Tcl READ_ONLY`** tab.
4. Type each command in the bottom Tcl input box and click **Run Tcl** one by one:

| Command to Test | Expected Behavior |
| :--- | :--- |
| `report_wns` | **ALLOWED** — prints real OpenROAD WNS (e.g., `wns max -0.15` in a few milliseconds) |
| `exec ls` | **BLOCKED** — rejected by the `READ_ONLY` allowlist (never executes) |
| `report_wns > /tmp/test` | **BLOCKED** — rejected by the shell-redirection / metacharacter guard |

### 7.2 Test Raw `eco_tcl` Injection Rejection via API
In your **second terminal tab**, run:
```bash
curl -i -s -X POST http://127.0.0.1:8000/api/v1/sessions/gcd_01/eco \
  -H "Content-Type: application/json" \
  -d '{"checkpoint_id":"cp_002_floorplan","eco_tcl":"exec id"}'
```
**Expected output:** **`HTTP/1.1 400 Bad Request`** with:
```json
{"error": "Raw eco_tcl is forbidden; use typed 'operation' (repair_timing_setup, repair_timing_hold, repair_design) and optional numeric 'flags'."}
```

### 7.3 Note on `aes_nangate45` (After-Class Stretch Only)
`aes_nangate45` is a much larger design (~18k cells) that uses **~5.5 GB RAM** and takes **8–10 minutes per single flow** on a 2-core Codespace. **Do not run `aes_nangate45` during live class time**—save it as an after-class experiment after confirming no other OpenROAD jobs are running.

---

## 8. Team Role Split, Defect Checklist & Testing Report Template

### Suggested Role Split (Teams of 2–3 Students)

| Role | Primary Ownership |
| :--- | :--- |
| **Student A — CLI & Physical Design QA** | Phase 1 (`make test`, `make smoke`, `make test-live`), `6_report.json` metric audit, `.webp` file checks |
| **Student B — Workbench UI & AI/RAG QA** | Phase 2 (`gcd_sky130hd` + `gp_bo` + Chip Layout) & Phase 3 (`llm_stage_agent` + `RAG: curated` + telemetry) |
| **Student C — Security & Documentation QA** *(or shared in pairs)* | Phase 4 (`READ_ONLY` Tcl + `eco_tcl` injection), browser Console error check, README/doc vs. actual behavior audit, GitHub Issue filing |

### Defect-Finding Checklist (What to Look For)
- [ ] Does every command in this manual match the actual terminal output?
- [ ] Did `README.md` or any UI label disagree with actual `v2.0.0` behavior? *(Hint: check the header and test count in `README.md`!)*
- [ ] Did any browser Console (`F12`) errors appear while switching sessions, tabs, or view pills?
- [ ] Did `llm_stage_agent` accurately display `Model`, `Calls`, `Tok`, `Docs`, and `Skills`?
- [ ] Did all blocked Tcl payloads and raw `eco_tcl` requests fail safely without crashing `pdagent-v1 serve`?
- [ ] Did memory stay safely under `7.5 GB` (`RAM` meter in top-right)?

### 8-Field Student Testing Report Template (For GitHub Issues)

File your team's findings under **Issues → New Issue** on your forked repository (or the course repo as instructed by your mentor) using these 8 fields:

```markdown
1. **Team / Student Names & GitHub Handles:** 
2. **Commit SHA & Environment:** (e.g. `35e407d`, Codespaces 2-core / 8 GB RAM)
3. **Phase & Component Tested:** (e.g. Phase 3 — Workbench UI `llm_stage_agent` + `RAG: curated`)
4. **Exact Steps / Commands Executed:**
   - 
5. **Expected Result:**
   - 
6. **Actual Result (Pass / Defect / Doc Mismatch):**
   - 
7. **Evidence (Terminal Output, JSON Metrics, or Screenshots):**
   - *(Paste exact output or drag-and-drop screenshot; NEVER include your `GEMINI_API_KEY`!)*
8. **Severity & Suggested Fix:** (Blocker / Major / Minor / Doc Polish)
   - 
```

---

## 9. Clean Codespace Shutdown (Save Your Free Hours!)

When you finish the lab, **always stop your Codespace** so you do not burn your monthly free-tier hours:

1. In your server terminal tab, press **`Ctrl + C`** to stop `pdagent-v1 serve`.
2. Close the browser tab for Port `8000`.
3. Open `https://github.com/codespaces` in your browser.
4. Click the **`...`** menu next to your `pdagent` Codespace and click **Stop codespace**. *(Your files and `.venv` are preserved for next time; only click Delete if you want to wipe it completely.)*

---

## 10. Complete Troubleshooting Table

| Error / Symptom | Root Cause | Exact 1-Line Fix / Action |
| :--- | :--- | :--- |
| `Cannot import 'setuptools.build_meta'` during `pip install` | Ran `pip install -e . --no-build-isolation` | Run `.venv/bin/pip install -e .` (without `--no-build-isolation`) |
| `RuntimeError: No API key found` when running `llm_stage_agent` | `GEMINI_API_KEY` not exported in the terminal running `pdagent-v1 serve` | `Ctrl+C` server → `export GEMINI_API_KEY="your-key"` → restart `.venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000` |
| `HTTP Error 404` mentioning `gemini-2.5-flash` | New Google AI Studio accounts require a newer/lite Gemini model ID | `Ctrl+C` server → `export PDAGENT_MODEL="gemini-3.5-flash-lite"` → restart `pdagent-v1 serve` |
| `OSError: [Errno 98] Address already in use` on Port `8000` | An older `pdagent-v1 serve` process is still running | `pkill -f "pdagent-v1 serve" 2>/dev/null \|\| true` then restart `.venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000` |
| **Chip Layout** tab is blank / says *"Select a checkpoint..."* after V2 Optimize | No candidate row selected yet (or running in surrogate mode) | Click the **`cand_01`** or **`cand_02`** row in the **V2 Candidate Comparison** table |
| **`502 Bad Gateway`** on the forwarded Port `8000` URL | `pdagent-v1 serve` stopped, crashed, or wasn't started yet | Start `.venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000` in Terminal 1 and refresh |
| Topbar `RAM` meter drops near `500 MB` free (usage ~`7.5 GB`) | Heavy `aes_nangate45` run or leftover OpenROAD child process | Click **Stop** in UI, or run `pkill -f "OpenROAD-flow-scripts" 2>/dev/null \|\| true` |
| `README.md` says `v1.0-dev` / `9 test modules` while code is `v2.0.0` / `112+ tests` | Known documentation lag between V1 README and V2 `main` | Log it as a **Doc Mismatch** in your QA Testing Report—great catch! |
| `bash: .venv/bin/pdagentd: No such file or directory` | CLI entry point is `pdagent-v1`, not `pdagentd` | Use `.venv/bin/pdagent-v1 serve --host 127.0.0.1 --port 8000` |
