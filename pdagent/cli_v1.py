"""Thin CLI client & server entrypoint for pdagentd (v1.0)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import urllib.request

from pdagent.server.api import create_daemon_server
from pdagent.server.daemon import PDAgentDaemon


def _req(url: str, payload: dict | None = None, token: str | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers: dict[str, str] = {}
    if data is not None:
        headers["Content-Type"] = "application/json"
    if token:
        headers["X-PDAgent-Token"] = token
    req = urllib.request.Request(url, data=data, headers=headers, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="pdagent", description="pdagent v1.0 daemon & CLI client")
    p.add_argument("--url", default="http://127.0.0.1:8000", help="pdagentd base URL")
    p.add_argument("--token", default=os.environ.get("PDAGENT_TOKEN"), help="X-PDAgent-Token for authenticated daemons")
    sub = p.add_subparsers(dest="cmd", required=True)

    sv = sub.add_parser("serve", help="Run pdagentd REST + SSE daemon")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sv.add_argument("--sessions-root", default="state/sessions")
    sv.add_argument("--auth-token", default=os.environ.get("PDAGENT_TOKEN"), help="Explicit bearer/header token (auto-generated for non-loopback hosts)")

    sub.add_parser("health", help="Show daemon RAM/disk/lock/session telemetry")

    cr = sub.add_parser("create", help="Create or load a session")
    cr.add_argument("session_id")
    cr.add_argument("--design", default="gcd")
    cr.add_argument("--platform", default="nangate45")

    st = sub.add_parser("stage", help="Queue a single stage run")
    st.add_argument("session_id")
    st.add_argument("stage")
    st.add_argument("--param", action="append", default=[], help="KEY=VAL Make parameter")

    tc = sub.add_parser("tcl", help="Run read-only OpenROAD Tcl against a checkpoint")
    tc.add_argument("session_id")
    tc.add_argument("checkpoint_id")
    tc.add_argument("tcl_cmd")

    sub.add_parser("attach", help="Stream live daemon SSE events to terminal")
    return p


def main(argv: list[str] | None = None) -> int:
    p = build_parser()
    args = p.parse_args(argv)
    base = args.url.rstrip("/")
    token = args.token

    if args.cmd == "serve":
        daemon = PDAgentDaemon(sessions_root=Path(args.sessions_root))
        srv = create_daemon_server(daemon, host=args.host, port=args.port, auth_token=args.auth_token)
        print(f"pdagentd listening on http://{args.host}:{args.port}", flush=True)
        if getattr(srv, "require_auth", False):
            print(f"pdagentd auth enabled (X-PDAgent-Token): {getattr(srv, 'auth_token', '')}", flush=True)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            srv.server_close()
            daemon.shutdown()
        return 0

    if args.cmd == "health":
        print(json.dumps(_req(f"{base}/api/v1/health", token=token), indent=2))
        return 0

    if args.cmd == "create":
        print(json.dumps(_req(f"{base}/api/v1/sessions", {"session_id": args.session_id, "design": args.design, "platform": args.platform}, token=token), indent=2))
        return 0

    if args.cmd == "stage":
        params = {}
        for kv in args.param:
            k, v = kv.split("=", 1)
            params[k.strip()] = v.strip()
        print(json.dumps(_req(f"{base}/api/v1/sessions/{args.session_id}/stage", {"stage": args.stage, "params": params}, token=token), indent=2))
        return 0

    if args.cmd == "tcl":
        res = _req(f"{base}/api/v1/sessions/{args.session_id}/tcl", {"checkpoint_id": args.checkpoint_id, "command": args.tcl_cmd}, token=token)
        print(res.get("output", ""))
        return 0

    if args.cmd == "attach":
        with urllib.request.urlopen(f"{base}/api/v1/events", timeout=None) as resp:
            for raw in resp:
                line = raw.decode("utf-8", errors="ignore").rstrip()
                if line.startswith("data: "):
                    ev = json.loads(line[6:])
                    print(f"[{ev.get('id')}] {ev.get('event')} | {json.dumps({k: v for k, v in ev.items() if k not in ('id', 'event', 'ts')})}", flush=True)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
