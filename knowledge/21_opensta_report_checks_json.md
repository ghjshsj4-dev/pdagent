# OpenSTA report_checks -format json Units
`report_checks -path_delay max -format json` returns structured timing paths in SI units (seconds for arrival/required/slack, meters for pin x/y coordinates).
Multiply JSON timing values by `1e9` to convert seconds to nanoseconds for comparison with `6_report.json` and `report_worst_slack -max`.
