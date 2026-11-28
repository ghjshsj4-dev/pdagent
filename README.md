# pdagent — Reproducible Agentic AI for Physical Design

`pdagent` is an end-to-end, reproducible open-source Physical Design agent built on [OpenROAD-flow-scripts (ORFS)](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts) and designed to run cleanly on **GitHub Codespaces Free Tier** (2-core, 8 GB RAM) with zero external Python framework bloat.

## Reproducible Environment
- **Container:** Pinned `openroad/orfs:26Q4-615-g8ba54e723` in `.devcontainer/devcontainer.json` (no `:latest`, no Docker-in-Docker).
- **Python:** Isolated `.venv` using pure Python standard library for core execution and HTTP tool calling.
- **Secrets:** Cloud API key (`GEMINI_API_KEY` or `OPENAI_API_KEY`) stored in GitHub Codespaces Secrets—never committed.

## Architecture (`pdagent/`)
- `pdagent/runner.py`: Sequential ORFS `make` execution (sourcing `env.sh` from `flow/` with clean system `PATH`), unique `FLOW_VARIANT=run_01, run_02...`, `shell=False`, `start_new_session=True`, `os.killpg` timeout cleanup, and an exclusive lock (`runs/.openroad.lock`) preventing overlap with MCP.
- `pdagent/metrics.py`: Single source of canonical metrics (`6_report.json` / `metadata.json` + OpenSTA `report_worst_slack -max` & `report_checks -format json` with `read_spef`). Missing values stay `null`, never `0`.
- `pdagent/state.py`: Atomic `runs/design_context.json` (keyed by `run_id`) and append-only `runs/runs.jsonl`.
- `knowledge/` + `pdagent/rag.py`: 24 Physical Design & OpenROAD Markdown cards with BM25 + optional ChromaDB hybrid retrieval, logging retrieved `doc_ids` to `runs.jsonl`.
- `pdagent/tools.py` + `pdagent/agent.py`: ~150-line native tool-calling loop (no LangChain/LangGraph), 6 typed Python tools with strict range checks, terminal HITL `Approve [y/n]`, and offline `--replay` mode (replaying both LLM turns and tool outputs).
- `pdagent/mcp_inspector.py`: Standalone read-only OpenROAD/MCP inspector with trusted bootstrap Tcl, strict read-only query allowlist, `.webp` report image validation, shared lock, and mandatory session termination.
- `pdagent/optimize.py`: 5-run sequential `Fmax` test harness comparing `strategy=bisection` vs. `strategy=agent` from the same pass/fail bracket, scored on the smallest clock period passing setup timing (`worst_slack_ns >= 0.0`).
- `fixtures/`: Committed report fixtures for larger designs (e.g., `ibex` on `sky130hd`) for fast offline testing.

## Quickstart
```bash
# 1. Zero-LLM OpenROAD smoke test (gcd on Nangate45)
make smoke

# 2. Fast offline unit tests (state, RAG, tools, HITL/replay agent, fixtures, optimizer)
make test

# 3. Read-only inspection of a completed run + .webp images
.venv/bin/python -m pdagent.mcp_inspector --run-id smoke_01

# 4. 5-run Fmax benchmark (bisection baseline vs live LLM agent)
.venv/bin/python -m pdagent.optimize --strategy bisection --budget 5 --fail-period 0.25 --pass-period 0.70
.venv/bin/python -m pdagent.optimize --strategy agent --budget 5 --fail-period 0.25 --pass-period 0.70
cat << 'EOF' > README.md
# pdagent — Reproducible Agentic AI for Physical Design

`pdagent` is an end-to-end, reproducible open-source Physical Design agent built on [OpenROAD-flow-scripts (ORFS)](https://github.com/The-OpenROAD-Project/OpenROAD-flow-scripts) and designed to run cleanly on **GitHub Codespaces Free Tier** (2-core, 8 GB RAM) with zero external Python framework bloat.

## Reproducible Environment
- **Container:** Pinned `openroad/orfs:26Q4-615-g8ba54e723` in `.devcontainer/devcontainer.json` (no `:latest`, no Docker-in-Docker).
- **Python:** Isolated `.venv` using pure Python standard library for core execution and HTTP tool calling.
- **Secrets:** Cloud API key (`GEMINI_API_KEY` or `OPENAI_API_KEY`) stored in GitHub Codespaces Secrets—never committed.

## Architecture (`pdagent/`)
- `pdagent/runner.py`: Sequential ORFS `make` execution (sourcing `env.sh` from `flow/` with clean system `PATH`), unique `FLOW_VARIANT=run_01, run_02...`, `shell=False`, `start_new_session=True`, `os.killpg` timeout cleanup, and an exclusive lock (`runs/.openroad.lock`) preventing overlap with MCP.
- `pdagent/metrics.py`: Single source of canonical metrics (`6_report.json` / `metadata.json` + OpenSTA `report_worst_slack -max` & `report_checks -format json` with `read_spef`). Missing values stay `null`, never `0`.
- `pdagent/state.py`: Atomic `runs/design_context.json` (keyed by `run_id`) and append-only `runs/runs.jsonl`.
- `knowledge/` + `pdagent/rag.py`: 24 Physical Design & OpenROAD Markdown cards with BM25 + optional ChromaDB hybrid retrieval, logging retrieved `doc_ids` to `runs.jsonl`.
- `pdagent/tools.py` + `pdagent/agent.py`: ~150-line native tool-calling loop (no LangChain/LangGraph), 6 typed Python tools with strict range checks, terminal HITL `Approve [y/n]`, and offline `--replay` mode (replaying both LLM turns and tool outputs).
- `pdagent/mcp_inspector.py`: Standalone read-only OpenROAD/MCP inspector with trusted bootstrap Tcl, strict read-only query allowlist, `.webp` report image validation, shared lock, and mandatory session termination.
- `pdagent/optimize.py`: 5-run sequential `Fmax` test harness comparing `strategy=bisection` vs. `strategy=agent` from the same pass/fail bracket, scored on the smallest clock period passing setup timing (`worst_slack_ns >= 0.0`).
- `fixtures/`: Committed report fixtures for larger designs (e.g., `ibex` on `sky130hd`) for fast offline testing.

## Quickstart
~~~bash
# 1. Zero-LLM OpenROAD smoke test (gcd on Nangate45)
make smoke

# 2. Fast offline unit tests (state, RAG, tools, HITL/replay agent, fixtures, optimizer)
make test

# 3. Read-only inspection of a completed run + .webp images
.venv/bin/python -m pdagent.mcp_inspector --run-id smoke_01

# 4. 5-run Fmax benchmark (bisection baseline vs live LLM agent)
.venv/bin/python -m pdagent.optimize --strategy bisection --budget 5 --fail-period 0.25 --pass-period 0.70
.venv/bin/python -m pdagent.optimize --strategy agent --budget 5 --fail-period 0.25 --pass-period 0.70
~~~

## Verified Live Benchmark (`gcd` / `Nangate45`, `[0.25, 0.70]` ns bracket, 5 runs)
| Strategy | Best Passing Period | Best Fmax | Notes |
|---|---:|---:|---|
| `bisection` | **0.4468 ns** (`run_04`) | **2238.14 MHz** | Default `ABC_AREA=1` |
| `agent` (Gemini) | **0.5875 ns** (`run_12`) | **1702.13 MHz** | Agent switched to `ABC_AREA=0` via RAG heuristic, which degraded timing on small dense `gcd` |

This controlled comparison illustrates why deterministic baselines (`bisection`) and strict metric logging (`null` vs `0`) are essential when evaluating LLM agents on real EDA flows.
