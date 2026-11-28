# Synthesis Area vs Delay (ABC_AREA)
when: cell_delay_dominated AND utilization < 0.75
source: ORFS designs/nangate45/gcd/config.mk and live pdagent benchmark
In ORFS, `ABC_AREA=1` prioritizes smaller cell area; `ABC_AREA=0` prioritizes delay mapping.
CAUTION on small dense blocks (`gcd` on `nangate45`): upstream `config.mk` intentionally sets `ABC_AREA=1`.
Measured evidence on `gcd`: switching to `ABC_AREA=0` degraded `0.475 ns` slack from `+0.0228 ns` to `-0.0973 ns` due to larger cells increasing congestion/wire delay. Never keep `ABC_AREA=0` if `T*` worsens—revert immediately.
