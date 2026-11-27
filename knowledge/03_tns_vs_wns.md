# Total Negative Slack (TNS) vs Worst Negative Slack (WNS)
WNS (`finish__timing__setup__ws`) measures the single worst failing timing path.
TNS (`finish__timing__setup__tns`) sums the negative slack across all failing endpoints.
High `TNS_END_PERCENT` (e.g., 100) tells OpenROAD's resizer to work on all failing endpoints instead of stopping early.
