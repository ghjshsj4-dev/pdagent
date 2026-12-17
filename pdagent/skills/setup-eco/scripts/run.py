import json, sys
from pathlib import Path
from pdagent.gateway import PolicyGateway
from pdagent.state import DEFAULT_STATE_DIR

payload = json.loads(sys.stdin.read() or "{}")
state_dir = Path(payload.get("state_dir") or DEFAULT_STATE_DIR)
gw = PolicyGateway(state_dir=state_dir)
res = gw.execute(
    "run_setup_eco",
    {"run_id": payload.get("run_id", "smoke_01")},
    caller="skill:setup-eco",
    auto_approve=bool(payload.get("approve", False)),
    hitl_fn=lambda *_: False,
)
print(json.dumps({"allowed": res.allowed, "approved": res.approved, "fidelity": "global_route_eco", "output": res.output}))
