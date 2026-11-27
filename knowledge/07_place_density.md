# Placement Density (PLACE_DENSITY & PLACE_DENSITY_LB_ADDON)
`PLACE_DENSITY` controls how tightly RePlAce packs cells during global placement (valid range typically 0.35 to 0.90).
In ORFS, `PLACE_DENSITY_LB_ADDON` (default `0.20` for `gcd`) adds margin above the lower-bound utilization density.
Lower placement density spreads cells out to relieve congestion; higher density shortens wirelength on small blocks if congestion stays low.
