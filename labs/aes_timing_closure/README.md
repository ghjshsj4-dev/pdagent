# Lab: Agentic Timing Closure on `aes` (`nangate45`)

## Learning Objectives
1. Inspect a real multi-thousand-cell block (`aes_cipher_top`) with a fixed `FLOORPLAN_DEF` (`aes_ng45_fp.def`) and clock `clk` (`0.82 ns`).
2. See how `pdagent` blocks inapplicable knobs (`CORE_UTILIZATION`) and edits only `set clk_period` with a unified diff.
3. Trace immutable experiment manifests (`manifest.json`), parent-child lineage, and multi-fidelity Pareto frontiers.

## Commands
- **Reference mode (offline, ~1 second):**
  `.venv/bin/python labs/aes_timing_closure/run_lab.py --mode reference`
- **Live ORFS mode (requires explicit `--approve`, ~10-20 min on 2-core Codespaces):**
  `.venv/bin/python labs/aes_timing_closure/run_lab.py --mode live --clock-period 0.90 --approve`
