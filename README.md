# pdagent v0.2 — Evidence-Driven Agentic AI for Physical Design

`pdagent` is a reproducible, open-source Agentic Physical Design framework built on [OpenROAD-flow-scripts (ORFS)](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts) and designed for **GitHub Codespaces Free Tier** (2-core, 8 GB RAM) with zero external framework bloat.

## Reproducible Environment
- **Container:** Pinned `openroad/orfs:26Q4-615-g8ba54e723` in `.devcontainer/devcontainer.json` (no `:latest`, no Docker-in-Docker).
- **Execution Isolation:** Single global lock (`/tmp/pdagent-orfs.lock`), collision-proof run IDs (`run_<utc>_<paramhash8>`), `NUM_CORES=2`, clean system `PATH` (stripping active `.venv`), `shell=False`, and `os.killpg` timeout cleanup.
- **Secrets:** Cloud API key (`GEMINI_API_KEY` or `OPENAI_API_KEY`) stored in GitHub Codespaces Secrets—never committed.

## Architecture (`pdagent/`)
- `pdagent/runner.py`: Isolated sequential ORFS runner with global lock, `params.json` hashing, and refusal to reuse existing variant folders.
- `pdagent/metrics.py`: Canonical metric extraction (`reports/.../metadata.json` or `6_report.json` + OpenSTA `read_spef` cross-check), per-clock Fmax, and strict QoR validity (`status==ok`, `setup>=0`, `hold>=0`, `drv==0`, `flow_errors==0`). Missing values stay `null`, never `0`.
- `pdagent/diagnostics.py`: Deterministic ~1.5 KB **Run Digest** (stage-by-stage WNS progression, top-5 OpenSTA paths with cell-vs-net delay split & `reg2reg`/`reg2out` classification, IO-adjusted `T*`, and bottleneck tags).
- `pdagent/policy.py`: Code-enforced `PolicyEngine` (`R0_READ`, `R1_ANALYSIS`, `W1_SANDBOX_WRITE`, `W2_SHARED_WRITE`) + `SearchState` (dedupe, active bracket enforcement, regression revert, `force_exploit` after 2 no-progress runs, hard run budget).
- `pdagent/state.py`: Atomic `runs/design_context.json` and append-only `runs/runs.jsonl`.
- `knowledge/` + `pdagent/rag.py`: 24 Physical Design `.md` cards with applicability conditions, BM25 + optional ChromaDB hybrid retrieval, logging retrieved `doc_ids`.
- `pdagent/tools.py` + `pdagent/agent.py`: Native tool-calling loop with strict non-bool type/range checks, terminal HITL `Approve [y/n]`, and offline `--replay`.
- `pdagent/mcp_server.py` + `pdagent/mcp_inspector.py`: Genuine read-only **MCP JSON-RPC 2.0 stdio server** (`initialize`, `tools/list`, `tools/call`) sharing the global lock, plus allowlisted OpenROAD queries and `.webp` validation.
- `pdagent/optimize.py`: 5-run sequential Fmax harness comparing **B1 `bisection`**, **B2 `secant`**, and **B3 `agent`**.

## Quickstart
~~~bash
# 1. Zero-LLM OpenROAD smoke test (gcd on Nangate45)
make smoke

# 2. Fast 100% offline unit & protocol conformance suite (9 test modules)
make test

# 3. Live 5-run Fmax benchmarks (same [0.25, 0.70] ns bracket, strict QoR validity)
.venv/bin/python -m pdagent.optimize --strategy bisection --budget 5 --fail-period 0.25 --pass-period 0.70
.venv/bin/python -m pdagent.optimize --strategy secant    --budget 5 --fail-period 0.25 --pass-period 0.70
.venv/bin/python -m pdagent.optimize --strategy agent     --budget 5 --fail-period 0.25 --pass-period 0.70
~~~

## Verified Live Benchmark (`gcd` / `Nangate45`, `[0.25, 0.70]` ns bracket, 5 runs)
| Strategy | Valid Runs | Best Passing Period | Best Fmax | Notes |
|---|---:|---:|---:|---|
| v0.1 Agent *(legacy)* | 1 / 5 | `0.5875 ns` | `1702.13 MHz` | Blindly locked `abc_area=0` from RAG |
| **B1 `bisection`** | 2 / 5 | `0.4468 ns` | `2238.14 MHz` | Default knobs, ignores slack magnitude |
| **B2 `secant` (v0.2)** | 4 / 5 | **`0.4276 ns`** | **`2338.63 MHz`** | Slack-guided period steps (+0.47 ps margin) |
| **B3 `agent` (v0.2)** | **5 / 5** | **`0.4621 ns`** | **`2164.03 MHz`** | +462 MHz over v0.1; Run Digest hypotheses + `force_exploit` (-1.0 ps pred error) |

On a tiny, low-headroom block like `gcd`, deterministic slack-guided `secant` (B2) sets a strong ceiling in 5 runs because every run tightens clock period directly, whereas the evidence-driven agent spends initial runs exploring physical knobs (`place_density_lb_addon`) before tightening—confirming why strong numerical baselines (B2) and strict policy guardrails are essential in Agentic EDA.

## v0.8 Honesty & Architecture Fixes
- **Real OpenSTA path extraction:** Fixed `source_path` JSON parsing so Run Digests, cell/net delay splits, and UI critical-path overlays reflect real silicon paths instead of empty arrays.
- **Policy & validity rigor:** Non-timing failures no longer poison search brackets, `evaluate_validity` checks routing DRC errors and rejects missing DRV counts, and `run_setup_eco` enforces run budgets.
- **Apples-to-apples What-If ECO:** `layout_eco.py` runs `global_route` + `estimate_parasitics -global_routing` before and after `repair_timing` using the platform's `setRC.tcl`, reporting honest global-route deltas without masking Tcl errors.
- **Benchmark note:** In 5-run `gcd/nangate45` live trials, deterministic B2 (`0.4276 ns`) currently edges out B3 (`0.4621 ns`); multi-trial evaluation and larger-design (`aes/nangate45`) scaling are the next benchmark step.

## v0.5–v0.8 Architecture & AES Lab
- **v0.5 Design Portability (`pdagent/design/`, `designs/profiles/`):** TOML design profiles (`gcd_nangate45`, `aes_nangate45`), `FLOORPLAN_DEF` knob guards, generic SDC inspection with unified diff & `diagnosis_only` refusal, and auto-resolved `target_clock`.
- **v0.6 Provenance & Verification (`pdagent/verification/`):** Immutable `manifest.json` (UUID, SHA256 hashes, parent-child lineage), hard signoff gates, and multi-fidelity Pareto PPA ranking.
- **v0.7 Central Policy Gateway & Multi-Agent Orchestrator (`pdagent/gateway.py`, `pdagent/agents/`):** Single policy/HITL enforcement point across CLI, UI, and orchestrator + 5 deterministic specialist agents.
- **v0.8 Modular Skills & AES Course Lab (`pdagent/skills/`, `labs/aes_timing_closure/`):** 3-level progressive skills (`diagnose-timing`, `setup-eco`, `log-debugger`, `flow-reviewer`) and Reference/Live mode AES lab (`labs/aes_timing_closure/run_lab.py --mode reference`).
