# Bisection Search for Fmax Closure
Given a passing clock period `T_hi` (`worst_slack >= 0`) and a failing clock period `T_lo` (`worst_slack < 0`), bisection tests the midpoint `(T_lo + T_hi) / 2`.
If the midpoint passes, set `T_hi = mid`; if it fails, set `T_lo = mid`. This serves as a clean deterministic baseline against an LLM optimization agent over a fixed run budget.
