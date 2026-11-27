# Resizer Repair Scope (TNS_END_PERCENT)
`TNS_END_PERCENT` (0 to 100) specifies what percentage of violating endpoints OpenROAD's resizer attempts to repair.
Setting `TNS_END_PERCENT=100` maximizes timing recovery across all failing paths, which is fast on small blocks like `gcd`.
