---
name: log-debugger
description: Parse OpenROAD/ORFS log excerpts for ERROR, CRITICAL, and WARNING messages with exact codes.
tier: R0_READ
---
# Log Debugger Skill

1. Extract every `[ERROR ...]`, `[CRITICAL ...]`, and `[WARNING ...]` line verbatim without hallucinating causes.
2. Summarize counts per severity so beginners can jump straight to the first failing stage.
3. Return structured JSON findings via `scripts/run.py`.
