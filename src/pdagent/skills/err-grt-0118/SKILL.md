---
name: err-grt-0118
roles: [diagnostician, strategist]
stages: [route]
error_codes: [GRT-0118]
knobs: [PLACE_DENSITY_LB_ADDON, CORE_UTILIZATION]
---
# GRT-0118 — Global Routing Congestion Overflow
Root cause: routing track demand exceeds capacity in congested metal regions.
- Option 1 (rollback -> place): lower PLACE_DENSITY_LB_ADDON by 0.05 to reduce local pin density (3 stages).
- Option 2 (rollback -> floorplan): lower CORE_UTILIZATION by 10% to expand die area (4 stages). Skip if FLOORPLAN_DEF is fixed.
