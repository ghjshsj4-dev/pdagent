---
name: setup-eco
description: Evaluate and optionally execute a sandboxed global-route setup ECO through PolicyGateway.
tier: W1_SANDBOX_WRITE
---
# Setup ECO Skill

1. Always evaluate the proposed `run_setup_eco` action through `PolicyGateway` (`W1_SANDBOX_WRITE`).
2. Never execute without explicit approval (`approve=true`); otherwise return `NEEDS_APPROVAL` / `rejected_by_user`.
3. Label ECO results as `global_route_eco` fidelity so they are never mixed with `detailed_route` signoff runs.
