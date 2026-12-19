import json, re, sys

payload = json.loads(sys.stdin.read() or "{}")
text = str(payload.get("log_text") or "")
pat = re.compile(r"\[(ERROR|CRITICAL|WARNING)\s+([^\]]+)\]\s*(.*)")

errors, criticals, warnings = [], [], []
for line in text.splitlines():
    m = pat.search(line)
    if not m:
        continue
    sev, code, msg = m.group(1), m.group(2), m.group(3).strip()
    entry = {"severity": sev, "code": code, "message": msg}
    if sev == "ERROR":
        errors.append(entry)
    elif sev == "CRITICAL":
        criticals.append(entry)
    else:
        warnings.append(entry)

print(json.dumps({
    "status": "critical" if (errors or criticals) else ("warning" if warnings else "ok"),
    "counts": {"error": len(errors), "critical": len(criticals), "warning": len(warnings)},
    "errors": errors[:20],
    "criticals": criticals[:20],
    "warnings": warnings[:20],
}))
