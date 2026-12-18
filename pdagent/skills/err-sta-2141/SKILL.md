---
name: err-sta-2141
roles: [diagnostician, strategist]
stages: [synth, floorplan, place, cts, route, finish]
error_codes: [STA-2141]
knobs: []
---
# STA-2141 — Missing Liberty / SDC Environment Error
Root cause: timing library (.lib) not loaded before SDC or undefined clock/port in SDC.
- Always escalate with SDC diff; never silently edit SDC constraints.
