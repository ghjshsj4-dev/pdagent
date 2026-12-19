---
name: stage-route
description: Run and verify ORFS global and detailed routing (make route -> 5_route.odb).
---
# Stage: Routing (`route`)
- **Preconditions:** Accepted `cts` checkpoint (`4_cts.odb`).
- **Allowed Parameters:** `ROUTING_LAYER_ADJUSTMENT`, `MIN_ROUTING_LAYER`, `MAX_ROUTING_LAYER`.
- **Expected Outputs:** `5_route.odb`, `5_route.sdc`, `5_1_grt.log`, `5_2_route.log`.
- **Failure & Recovery:** `GRT-0118` (routing congestion) or `DPL-0033` (global_route repair fails check_placement) -> evidence of tight floorplan/placement; request HITL global rollback to `floorplan` (lower `CORE_UTILIZATION` by 5-10%).
- **Prohibited:** Never accept incomplete routing (`5_route.odb` missing) as passed; never use `route_opt`.
