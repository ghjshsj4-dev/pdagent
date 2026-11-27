# ORFS Stage JSON and METRICS2.1 Keys
ORFS writes per-stage JSON files (`1_synth.json` through `6_report.json`) using `stage__group__metric` naming (e.g., `finish__timing__setup__ws`).
Missing or `"N/A"` metrics must be preserved as `null` (`None`), never coerced to `0`, so downstream comparisons do not treat missing data as zero slack or zero power.
