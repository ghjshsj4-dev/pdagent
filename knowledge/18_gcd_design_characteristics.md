# GCD Benchmark Characteristics
when: design == gcd AND platform == nangate45
source: live pdagent measurements on openroad/orfs:26Q4-615-g8ba54e723
`gcd` is a small sequential datapath (~720–950 instances, 54 IOs, no macros).
Default `constraint.sdc` sets `clk_period=0.25 ns` (failing with `-0.17 ns` slack). Measured passing boundary with default `ABC_AREA=1` is near `0.435–0.447 ns` (~2.24–2.30 GHz). Critical paths are often IO-bound (`reg2out` to `resp_msg[...]`), where output delay consumes 20% of the clock period (`T* ≈ T - WNS / 0.8`).
