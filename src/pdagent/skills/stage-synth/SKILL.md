---
name: stage-synth
description: Run and verify ORFS logic synthesis (make synth -> 1_synth.odb) on pinned Nangate45.
---
# Stage: Synthesis (`synth`)
- **Preconditions:** Valid design profile and unmodified RTL/SDC.
- **Allowed Parameters:** `ABC_AREA` (0 or 1), `REMOVE_ABC_BUFFERS` (0 or 1).
- **Expected Outputs:** `1_synth.odb`, `1_synth.sdc`, `1_1_yosys.log`.
- **Failure & Recovery:** High cell-delay depth -> toggle `ABC_AREA=0` (delay-driven) in a new branch.
- **Prohibited:** Never edit RTL or SDC silently; never use Innovus/ICC2 commands (`compile_ultra`, `syn_opt`).
