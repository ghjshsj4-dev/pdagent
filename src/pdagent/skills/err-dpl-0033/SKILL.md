---
name: err-dpl-0033
roles: [diagnostician, strategist]
stages: [floorplan, place, cts, route]
error_codes: [DPL-0033]
knobs: [CORE_UTILIZATION, PLACE_DENSITY_LB_ADDON]
---
# DPL-0033 — Detailed Placement Legality Failure
Root cause: standard cell density or core utilization is too tight for legalization during placement or post-CTS/GRT buffer insertion.
- Option 1 (rollback -> floorplan): lower CORE_UTILIZATION by 10% (min 35%). Do NOT use when FLOORPLAN_DEF is fixed.
- Option 2 (retry -> place): lower PLACE_DENSITY_LB_ADDON by 0.05 (min 0.0) to spread cells before CTS.
