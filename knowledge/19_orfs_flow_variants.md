# Isolating Runs with FLOW_VARIANT
Passing `FLOW_VARIANT=run_01` to ORFS `make` writes all outputs under `logs/<plat>/<design>/run_01`, `reports/.../run_01`, and `results/.../run_01`.
Never overwrite `base` or reuse a `FLOW_VARIANT` across experiments; unique variants keep every run reproducible and auditable.
