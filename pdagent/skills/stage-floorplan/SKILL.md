---
name: stage-floorplan
description: Configure and verify ORFS floorplanning (make floorplan -> 2_floorplan.odb) with strict bounds.
---
# Stage: Floorplan (`floorplan`)
- **Preconditions:** Accepted `synth` checkpoint (`1_synth.odb`).
- **Allowed Parameters:** `CORE_UTILIZATION` (5..90, blocked if `FLOORPLAN_DEF` is set), `CORE_ASPECT_RATIO` (0.1..1.0, height/width — clarify if >1.0), `CORE_MARGIN` (0..100 um).
- **Expected Outputs:** `2_floorplan.odb`, `2_floorplan.sdc`, `2_1_floorplan.log`.
- **Failure & Recovery:** `PDN-0006` (power grid fails) or tight area -> lower `CORE_UTILIZATION` or increase `CORE_MARGIN` in a new branch.
- **Prohibited:** Never pass `CORE_UTILIZATION` when `FLOORPLAN_DEF` is active; never silently invert aspect ratio.
