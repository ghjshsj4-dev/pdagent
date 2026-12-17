---
name: diagnose-timing
description: Diagnose setup/hold slack, TNS, DRV, and cell-vs-net delay bottlenecks from run metrics and digest.
tier: R0_READ
---
# Diagnose Timing Skill

1. Inspect `worst_slack_ns`, `hold_slack_ns`, `tns_ns`, and `drv_total` without treating missing values as zero.
2. Check `diagnosis_tags` (`cell_delay_dominated` vs `net_delay_dominated`) to choose synthesis vs placement knobs.
3. Return structured JSON findings via `scripts/run.py`.
