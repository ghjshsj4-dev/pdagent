# Hold Timing Slack
Hold slack checks that data does not change too early after a clock edge. Hold violations are independent of clock period.
OpenROAD repairs hold violations during CTS and detailed routing by inserting delay buffers (`repair_timing -hold`).
Check `finish__timing__hold__ws >= 0.0` in `6_report.json`.
