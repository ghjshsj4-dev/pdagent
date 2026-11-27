# Timing Repair Buffers and Gate Sizing
OpenROAD's resizer (`3_4_place_resized` and post-CTS repair) fixes slew, capacitance, and timing violations by upsizing cells or inserting buffers.
Inspect `finish__design__instance__count__class:timing_repair_buffer` and `final_resizer.webp` to see how heavily the resizer intervened.
