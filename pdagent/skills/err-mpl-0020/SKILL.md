---
name: err-mpl-0020
roles: [diagnostician, strategist]
stages: [floorplan]
error_codes: [MPL-0020]
knobs: []
---
# MPL-0020 — Macro Placement Failure
Root cause: macro halo/channel constraints cannot fit inside core boundary.
- Never blindly change CORE_UTILIZATION; escalate for macro halo or die-area review.
