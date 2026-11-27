# Design Rule Violations (Max Slew, Max Cap, Max Fanout)
Electrical DRVs (`finish__timing__drv__max_slew`, `max_cap`, `max_fanout`) indicate signals transitioning too slowly or driving too much load.
These should be `0` at finish; nonzero values signal weak drivers or severe routing detours.
