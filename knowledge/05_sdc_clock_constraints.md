# SDC Clock Constraints in ORFS
OpenROAD reads timing constraints from `SDC_FILE` (for `gcd` on `nangate45`, `designs/nangate45/gcd/constraint.sdc`).
Because `gcd`'s `constraint.sdc` hardcodes `set clk_period 0.25`, changing the clock period requires generating a per-run `.sdc` file and passing `SDC_FILE=/path/to/run.sdc` to `make`.
Input and output delays in `gcd` scale proportionally with `clk_period * 0.2`.
