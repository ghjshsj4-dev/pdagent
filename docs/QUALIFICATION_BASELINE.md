# PDAgent 2.0 Multi-PDK Qualification Baseline

Verified on GitHub Actions (`ubuntu-latest`, 4-core CPU / 16 GB RAM) inside pinned container `openroad/orfs:26Q4-615-g8ba54e723` (`main` commit `05b2d03`, Workflow Run `#3`, 2026-12-19).

## Verified Live ORFS Results (Default `config.mk` & `constraint.sdc`, `NUM_CORES=4`)

| Design | Platform | ORFS Flow Time | Total CI Job | Clock (ns) | WNS (ns) | TNS (ns) | Hold WNS (ns) | Fmax (MHz) | Core Area (um^2) | Util | Power (mW) | DRC | DRV | Flow Errors |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gcd_nangate45` | `nangate45` | 48s | 3m 21s* | 0.25 | -0.1697 | -7.540 | +0.0911 | 2382.57 | 1076.77 | 85.3% | 3.941 | 0 | 0 | 0 |
| `aes_nangate45` | `nangate45` | 8m 20s | 9m 26s | 0.82 | -0.0217 | -0.123 | +0.1047 | 1188.03 | 52785.00 | 35.7% | 47.519 | 0 | 0 | 0 |
| `gcd_sky130hd` | `sky130hd` | 35s | 1m 26s | 1.10 | -1.2117 | -55.959 | +0.4316 | 432.58 | 5885.64 | 72.5% | 5.106 | 0 | 0 | 0 |

\*`gcd_nangate45` CI job also ran `make smoke && make test-live` (`7/7` live tests passing in `1m 38s`).

## Key Findings Captured from Live Qualification

1. **`sky130hd` Liberty load-order fix**: Alphabetical `*.lib` loading placed `sky130_dummy_io.lib` (13 KB) ahead of `sky130_fd_sc_hd__tt_025C_1v80.lib` (12.8 MB), poisoning OpenSTA's default time unit and causing `sta_consistent=false` (`-2368.83` vs `-1.2117 ns`). Fixed across all 6 OpenSTA/OpenROAD loaders via `ordered_liberty_files()` in `src/pdagent/metrics.py`.
2. **`gcd_sky130hd` clock profile alignment**: Updated `designs/profiles/gcd_sky130hd.toml` to match ORFS `constraint.sdc` (`primary_name = "core_clock"`, `virtual_io_name = "vclk_core_clock"`, `latency_ns = 0.290`).
3. **Zero DRC/DRV/flow errors** across all 3 designs; all 3 default `constraint.sdc` periods are intentionally aggressive (negative setup WNS), making them clean, non-trivial targets for 4-way PPA optimization benchmarks.

## Live 4-Way Benchmark — `gcd_nangate45` Run 1 (Pre-Fix Baseline)

Run in Codespaces (2-core CPU / 8 GB RAM, `openroad/orfs:26Q4-615-g8ba54e723`, `mode=live_orfs`, `seed=42`, `budget=3`, `NUM_CORES=2`, 10 real ORFS runs in `7m 55s`, 0 DRC across all runs):

| Strategy | Valid / Total | Best Fmax (MHz) | Best Period (ns) | Area (um^2) | Power (mW) | Peak RSS (MB) | Mem OK | Time (s) |
|---|---:|---:|---:|---:|---:|---:|:---:|---:|
| `default_orfs` | 0/1 | — *(raw: 2382.6)* | — *(0.2500 fail)* | — | — | 580.8 | PASS | 61.71 |
| `autotuner_adapter` | 2/3 | 2025.11 | 0.4938 | 2324.3 | 1.500 | 579.1 | PASS | 119.56 |
| `gp_bo` | 2/3 | 1709.40 | 0.5850 | 1174.7 | 1.385 | 577.9 | PASS | 145.13 |
| `stage_aware_agent` | 1/3 | 1728.91 | 0.5784 | 1256.8 | 1.447 | 579.9 | PASS | 148.18 |

**Run 1 Finding (`ABC_AREA` Inversion)**: Both `gp_bo` and `stage_aware_agent` hardcoded `ABC_AREA=0` on Trial 1 assuming delay-driven synthesis is always faster. Real OpenROAD `26Q4-615` on `gcd_nangate45` achieved `~2380–2435 MHz` with `ABC_AREA=1` vs. `~1735–1755 MHz` with `ABC_AREA=0` (`-27%` Fmax). Both strategies were updated to start from the profile default `ABC_AREA` and empirically probe both `0` and `1` (verified in Run 2 below).

## Live 5-Way Benchmark & RAG Ablation — `gcd_nangate45` Run 2 (Post-Fix, `seed=42`, `budget=3`)

Run in Codespaces (2-core CPU / 8 GB RAM, `openroad/orfs:26Q4-615-g8ba54e723`, `mode=live_orfs`, `NUM_CORES=2`, 0 DRC across all runs):

| Strategy | RAG Mode | Valid / Total | Best Valid Fmax (MHz) | Best Period (ns) | Area (um^2) | Power (mW) | Peak RSS (MB) | Time (s) | LLM Calls | Tokens | Model |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `default_orfs` | — | 0/1 | — *(raw: 2382.6)* | — *(0.2500 fail)* | — | — | 580.4 | 61.10 | 0 | 0 | — |
| `autotuner_adapter` | — | 2/3 | 2025.11 | 0.4938 | 2324.3 | 1.500 | 578.5 | 117.85 | 0 | 0 | — |
| `gp_bo` *(empirical `ABC_AREA`)* | — | 2/3 | **2080.73** | 0.4806 | 1155.5 | 1.556 | 578.9 | 139.01 | 0 | 0 | — |
| `stage_aware_agent` *(empirical `ABC_AREA`)* | — | 2/3 | **2172.02** | **0.4604** | **1076.8** | 1.627 | 576.8 | 143.54 | 0 | 0 | — |
| `llm_stage_agent` | `off` | 1/3 | 1666.67 | 0.6000 | 1458.0 | **1.275** | 576.6 | 136.72 | 3 | 2733 | `gemini-2.5-flash` |
| `llm_stage_agent` *(pre-fix 280-char truncation)* | `curated` | 0/3 | — *(raw: 1753.9, T3 -0.32 ps)* | — *(0.5800 fail)* | — | — | 576.8 | 166.37 | 3 | 3373 | `gemini-2.5-flash` |
| `llm_stage_agent` *(post-fix 800-char RAG)* | `curated` | 0/3 | — *(raw: **2409.0**, T2 -0.69 ps)* | — *(0.4200/0.4300 fail)* | — | — | 578.6 | 142.74 | 3 | 3858 | `gemini-2.5-flash` |

### Key Run 2 Findings

1. **Empirical `ABC_AREA` exploration beat `autotuner_adapter` at < 50% area**: `stage_aware_agent` jumped `+443 MHz (+25.6%)` from Run 1 (`1728.91 -> 2172.02 MHz`, `WNS=+0.0058 ns` at `0.4604 ns`, `1076.8 um^2`) and `gp_bo` jumped `+371 MHz (+21.7%)` (`1709.40 -> 2080.73 MHz`, `1155.5 um^2`), both outperforming `autotuner_adapter` (`2025.11 MHz`, `2324.3 um^2`) after probing `ABC_AREA=1` (Trial 1), `ABC_AREA=0` (Trial 2, failed), and locking back onto `ABC_AREA=1` (Trial 3).
2. **RAG chunk truncation inverted the LLM's synthesis choice**: With `rag_mode=off`, `gemini-2.5-flash` followed textbook EDA intuition (`ABC_AREA=0`), closing at `1666.67 MHz` with the lowest power (`1.275 mW`). Under `rag_mode=curated` with `[:280]` truncation, `knowledge/08_abc_area_vs_delay.md` (590 chars) was cut off mid-sentence right before its `CAUTION` warning, keeping the LLM trapped at `ABC_AREA=0` (`~1.72–1.75 GHz`). Raising the chunk cap to `[:800]` immediately flipped Gemini to `ABC_AREA=1` on Trial 1 and lifted effective Fmax by `+650 MHz` (`1723 -> 2377–2409 MHz`).
3. **Why pure-LLM timing closure needs a guardband**: Even with `ABC_AREA=1` and `T_eff = 0.4207 ns` (`WNS=-0.69 ps` at `0.4200 ns`), Gemini relaxed Trial 3 by only `+10 ps` to `0.4300 ns`, landing inside OpenROAD's `~10–15 ps` resizer non-monotonicity (`WNS=-1.26 ps`). Combining LLM knob selection with a deterministic final-trial guardband (as in `stage_aware_agent`) is the natural next step for reliable signoff closure.
