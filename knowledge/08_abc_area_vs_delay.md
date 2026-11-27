# Synthesis Area vs Delay (ABC_AREA)
In ORFS `config.mk`, `ABC_AREA=1` instructs Yosys/ABC to optimize primarily for smaller gate area.
Setting `ABC_AREA=0` shifts ABC toward delay (timing) optimization, which can reduce logic depth and improve WNS/Fmax at the expense of slightly higher cell area and power.
