---
name: flow-reviewer
description: Review a completed ORFS run against hard signoff gates, design profile rules, and Pareto frontier.
tier: R0_READ
---
# Flow Reviewer Skill

1. Run `DesignAuditorAgent` and `VerificationAgent` on the target run.
2. Keep `detailed_route` and `global_route_eco` fidelities strictly separate.
3. Report exact pass/fail reasons without masking missing metrics.
