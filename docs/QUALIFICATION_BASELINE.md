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
