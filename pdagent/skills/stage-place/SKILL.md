---
name: stage-place
description: Run and verify ORFS global + detailed placement (make place -> 3_place.odb).
---
# Stage: Placement (`place`)
- **Preconditions:** Accepted `floorplan` checkpoint (`2_floorplan.odb`).
- **Allowed Parameters:** `PLACE_DENSITY_LB_ADDON` (0.0..0.30), `PLACE_DENSITY` (0.20..0.95), `TNS_END_PERCENT` (0..100).
- **Expected Outputs:** `3_place.odb`, `3_place.sdc`, `3_5_place_dp.log`.
- **Failure & Recovery:** Local: adjust `PLACE_DENSITY_LB_ADDON`. Global rollback to `floorplan`: if `DPL-0033` / legalization fails due to insufficient core area.
- **Prohibited:** Never use `place_opt_design` or raw Tcl cell moves on canonical checkpoints.
