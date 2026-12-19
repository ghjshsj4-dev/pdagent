---
name: stage-cts
description: Run and verify ORFS Clock Tree Synthesis (make cts -> 4_cts.odb).
---
# Stage: CTS (`cts`)
- **Preconditions:** Accepted `place` checkpoint (`3_place.odb`).
- **Allowed Parameters:** `CTS_CLUSTER_SIZE`, `CTS_CLUSTER_DIAMETER`, `TNS_END_PERCENT`.
- **Expected Outputs:** `4_cts.odb`, `4_cts.sdc`, `4_1_cts.log`.
- **Failure & Recovery:** High clock skew -> tune `CTS_CLUSTER_SIZE`/`CTS_CLUSTER_DIAMETER` locally; `DPL-0033` after CTS buffer insertion -> global rollback to `floorplan` with lower `CORE_UTILIZATION`.
- **Prohibited:** Never use `ccopt_design` or `clock_opt`.
