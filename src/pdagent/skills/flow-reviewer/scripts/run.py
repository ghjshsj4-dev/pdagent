import dataclasses, json, sys
from pdagent.agents import DesignAuditorAgent, VerificationAgent
from pdagent.design import resolve_profile

payload = json.loads(sys.stdin.read() or "{}")
prof = resolve_profile(design=payload.get("design", "gcd"), platform=payload.get("platform", "nangate45"))
audit = DesignAuditorAgent().run(prof)
verif = VerificationAgent().run(
    str(payload.get("status", "ok")),
    payload.get("metrics") or {},
    fidelity=str(payload.get("fidelity", "detailed_route")),
    records=payload.get("records"),
)
print(json.dumps({"profile_id": prof.id, "audit": dataclasses.asdict(audit), "verification": dataclasses.asdict(verif)}))
