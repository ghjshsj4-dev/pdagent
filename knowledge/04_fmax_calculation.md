# Effective Clock Period and Fmax
For a target clock period `T` and worst setup slack `WNS`, the effective clock period is roughly `T - WNS` (when `WNS < 0`).
Fmax is `1 / effective_period`. In `6_report.json`, `finish__timing__fmax` is reported in Hz (`fmax_mhz = finish__timing__fmax / 1e6`).
For `Fmax` optimization, the objective is the smallest clock period `T` that achieves `worst_slack_ns >= 0.0`.
