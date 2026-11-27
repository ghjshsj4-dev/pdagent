# Setup Timing & Worst Negative Slack (WNS)
Setup slack equals `required_time - arrival_time`. A design passes setup timing when `worst_slack_ns >= 0.0`.
Negative setup slack means data arrives too late at a flip-flop or output port before the next clock edge.
To fix negative setup slack: relax `clk_period`, switch synthesis toward delay (`ABC_AREA=0`), reduce routing congestion, or adjust `CORE_UTILIZATION` and `PLACE_DENSITY`.
