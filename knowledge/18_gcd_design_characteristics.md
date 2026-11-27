# GCD Benchmark Characteristics
`gcd` (Greatest Common Divisor) is a small sequential datapath (~720–950 instances on `nangate45`, 54 IOs, no macros).
Its critical path often ends at output ports (`resp_msg[...]`) or internal datapath registers, and its default `0.25 ns` clock period is intentionally aggressive (~2.38 GHz achievable Fmax).
