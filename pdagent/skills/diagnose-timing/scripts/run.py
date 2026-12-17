import dataclasses, json, sys
from pdagent.agents import TimingAgent

payload = json.loads(sys.stdin.read() or "{}")
finding = TimingAgent().run(payload.get("metrics") or {}, digest=payload.get("digest"))
print(json.dumps(dataclasses.asdict(finding)))
