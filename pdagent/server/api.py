"""Stdlib ThreadingHTTPServer REST + SSE API for pdagentd."""
from __future__ import annotations

from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import queue
from urllib.parse import urlparse

from pdagent.server.daemon import PDAgentDaemon


def make_handler(daemon: PDAgentDaemon, web_dir: Path | None = None):
    static_root = Path(web_dir) if web_dir else Path(__file__).resolve().parent.parent / "web"

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send_json(self, data: object, status: int = 200) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict:
            n = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(n).decode("utf-8") if n else "{}"
            return json.loads(raw) if raw.strip() else {}

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/api/v1/health":
                self._send_json(daemon.health())
                return
            if path == "/api/v1/sessions":
                self._send_json({"sessions": daemon.list_sessions()})
                return
            if path.startswith("/api/v1/sessions/") and path.endswith("/state"):
                sid = path.split("/")[4]
                try:
                    self._send_json(daemon.get_state(sid))
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            if path == "/api/v1/events":
                last_id = int(self.headers.get("Last-Event-ID", "0") or 0)
                q = daemon.bus.subscribe(last_event_id=last_id)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "keep-alive")
                self.end_headers()
                try:
                    while True:
                        try:
                            ev = q.get(timeout=5.0)
                            msg = f"id: {ev['id']}\nevent: {ev['event']}\ndata: {json.dumps(ev)}\n\n"
                        except queue.Empty:
                            msg = ": keepalive\n\n"
                        self.wfile.write(msg.encode("utf-8"))
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                finally:
                    daemon.bus.unsubscribe(q)
                return
            # Static web cockpit files (P3)
            rel = "index.html" if path == "/" else path.lstrip("/")
            fpath = (static_root / rel).resolve()
            if static_root.exists() and str(fpath).startswith(str(static_root.resolve())) and fpath.is_file():
                ctype = {".html": "text/html", ".js": "application/javascript", ".css": "text/css", ".svg": "image/svg+xml"}.get(fpath.suffix, "application/octet-stream")
                raw = fpath.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path.rstrip("/")
            try:
                body = self._read_json()
            except Exception:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            if path == "/api/v1/sessions":
                try:
                    sid = str(body.get("session_id", "default"))
                    sess = daemon.get_or_create_session(sid, design=str(body.get("design", "gcd")), platform=str(body.get("platform", "nangate45")))
                    self._send_json({"session_id": sid, "design": sess.mental_model.state["design"]}, 201)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            parts = path.split("/")
            if len(parts) == 6 and parts[:4] == ["", "api", "v1", "sessions"]:
                sid, action = parts[4], parts[5]
                try:
                    if action == "stage":
                        res = daemon.run_stage_async(sid, stage=str(body["stage"]), params=body.get("params"), parent_checkpoint_id=body.get("parent_checkpoint_id"))
                        self._send_json(res, 202)
                        return
                    if action == "plan":
                        self._send_json(daemon.propose_plan(sid, goal=str(body.get("goal", "")), mode=str(body.get("mode", "guided"))), 200)
                        return
                    if action == "approve":
                        self._send_json(daemon.approve_async(sid, plan_id=body.get("plan_id"), change_id=body.get("change_id")), 202)
                        return
                    if action == "stop":
                        self._send_json(daemon.stop_run(sid), 200)
                        return
                    if action == "tcl":
                        res = daemon.run_tcl_query(sid, checkpoint_id=str(body["checkpoint_id"]), command=str(body["command"]))
                        self._send_json(res, 200)
                        return
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                    return
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def create_daemon_server(daemon: PDAgentDaemon, host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), make_handler(daemon))
