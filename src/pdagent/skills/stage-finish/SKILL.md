---
name: stage-finish
description: Run ORFS finish reports and final ODB/SDC checks (make finish -> 6_final.odb, NOT full foundry signoff).
---
# Stage: Finish (`finish`)
- **Preconditions:** Accepted `route` checkpoint (`5_route.odb`).
- **Expected Outputs:** `6_final.odb`, `6_final.sdc`, `6_report.log`, `6_report.json`.
- **Inspection:** Load platform `.lib` before `read_sdc` to avoid `STA-2141`. Never treat missing metrics (`None`) as `0`.
- **Disclosure:** `make finish` is NOT full foundry physical/DRC/LVS signoff unless KLayout/Magic signoff decks actually ran.
