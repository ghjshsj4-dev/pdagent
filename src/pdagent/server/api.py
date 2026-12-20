"""Stdlib ThreadingHTTPServer REST + SSE API for pdagentd."""
from __future__ import annotations

import hmac
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
from pathlib import Path
import queue
import secrets
from urllib.parse import unquote, urlparse

from pdagent.server.daemon import PDAgentDaemon
from pdagent.v1.eco_operator import ECOOperation


def is_loopback_host(host: str) -> bool:
    """Return True only when host is strictly a loopback address or localhost."""
    normalized = (host or "").strip().lower()
    if normalized in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(normalized).is_loopback
    except ValueError:
        return False


def make_handler(
    daemon: PDAgentDaemon,
    web_dir: Path | None = None,
    *,
    auth_token: str | None = None,
    require_auth: bool = False,
):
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

        def _check_auth(self) -> bool:
            if not require_auth:
                return True
            if not auth_token:
                self._send_json({"error": "Server authentication misconfigured"}, HTTPStatus.UNAUTHORIZED)
                return False
            provided = (self.headers.get("X-PDAgent-Token") or "").strip()
            if not provided:
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                if auth_hdr.lower().startswith("bearer "):
                    provided = auth_hdr[7:].strip()
            if not provided or not hmac.compare_digest(provided, auth_token):
                self._send_json(
                    {"error": "Unauthorized: valid X-PDAgent-Token or Authorization Bearer token required."},
                    HTTPStatus.UNAUTHORIZED,
                )
                return False
            return True

        def do_GET(self) -> None:
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/api/v1/health":
                self._send_json(daemon.health())
                return
            if path == "/api/v1/profiles":
                self._send_json({"profiles": daemon.list_profiles()})
                return
            if path == "/api/v2/status":
                import pdagent
                from pdagent.benchmarks.schema import DEFAULT_STRATEGIES
                from pdagent.design.registry import get_registry
                from pdagent.skills.stage_spec import list_stage_skill_specs

                reg = get_registry()
                self._send_json(
                    {
                        "version": pdagent.__version__,
                        "designs": [p.id for p in reg.list_profiles()],
                        "strategies": list(DEFAULT_STRATEGIES) + ["random_search", "autotuner_adapter", "gp_bo", "llm_stage_agent"],
                        "stage_skills": [s.stage for s in list_stage_skill_specs()],
                        "health": daemon.health(),
                    }
                )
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
            parts = path.split("/")
            if len(parts) == 8 and parts[:4] == ["", "api", "v1", "sessions"] and parts[5] == "checkpoints" and parts[7] == "svg":
                sid, cp_id = parts[4], parts[6]
                try:
                    from pdagent.v1.layout_svg import render_checkpoint_svg
                    sess = daemon.get_or_create_session(sid)
                    cp = sess.ledger.get_checkpoint(cp_id)
                    raw = render_checkpoint_svg(cp, lock_path=daemon.backend.lock_path).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "image/svg+xml")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 500)
                return
            if len(parts) == 8 and parts[:4] == ["", "api", "v1", "sessions"] and parts[5] == "checkpoints" and parts[7] == "artifacts":
                sid, cp_id = parts[4], parts[6]
                try:
                    sess = daemon.get_or_create_session(sid)
                    cp = sess.ledger.get_checkpoint(cp_id)
                    rep_dir = daemon.backend.orfs_flow / "reports" / cp.platform / cp.design / cp.variant
                    log_dir = daemon.backend.orfs_flow / "logs" / cp.platform / cp.design / cp.variant
                    imgs = sorted(p.name for p in rep_dir.glob("*") if p.suffix.lower() in (".webp", ".png")) if rep_dir.is_dir() else []
                    rjson = {}
                    rj = log_dir / "6_report.json"
                    if rj.is_file():
                        rjson = json.loads(rj.read_text(encoding="utf-8"))
                    self._send_json({"checkpoint": cp.to_dict(), "images": imgs, "report_json": rjson, "gates": daemon.conductor.gate_results.get(cp_id, [])})
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 404)
                return
            if len(parts) == 9 and parts[:4] == ["", "api", "v1", "sessions"] and parts[5] == "checkpoints" and parts[7] == "image":
                sid, cp_id, img_name = parts[4], parts[6], unquote(parts[8])
                try:
                    sess = daemon.get_or_create_session(sid)
                    cp = sess.ledger.get_checkpoint(cp_id)
                    rep_dir = (daemon.backend.orfs_flow / "reports" / cp.platform / cp.design / cp.variant).resolve()
                    fpath = (rep_dir / img_name).resolve()
                    if not fpath.is_relative_to(rep_dir):
                        self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                        return
                    if not fpath.is_file():
                        self._send_json({"error": "Image not found"}, 404)
                        return
                    ctype = "image/webp" if fpath.suffix.lower() == ".webp" else "image/png"
                    raw = fpath.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 404)
                return
            if len(parts) == 8 and parts[:4] == ["", "api", "v1", "runs"] and parts[7] == "images":
                plat, des, run_id = unquote(parts[4]), unquote(parts[5]), unquote(parts[6])
                if any("/" in x or "\\" in x or ".." in x or not x for x in (plat, des, run_id)):
                    self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                    return
                rep_root = (daemon.backend.orfs_flow / "reports").resolve()
                rep_dir = (rep_root / plat / des / run_id).resolve()
                if not rep_dir.is_relative_to(rep_root):
                    self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                    return
                imgs = sorted(f.name for f in rep_dir.glob("*") if f.suffix.lower() in (".webp", ".png")) if rep_dir.is_dir() else []
                self._send_json({"platform": plat, "design": des, "run_id": run_id, "images": imgs})
                return
            if len(parts) == 9 and parts[:4] == ["", "api", "v1", "runs"] and parts[7] == "image":
                plat, des, run_id, img_name = unquote(parts[4]), unquote(parts[5]), unquote(parts[6]), unquote(parts[8])
                if any("/" in x or "\\" in x or ".." in x or not x for x in (plat, des, run_id)):
                    self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                    return
                rep_root = (daemon.backend.orfs_flow / "reports").resolve()
                rep_dir = (rep_root / plat / des / run_id).resolve()
                fpath = (rep_dir / img_name).resolve()
                if not rep_dir.is_relative_to(rep_root) or not fpath.is_relative_to(rep_dir):
                    self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                    return
                if not fpath.is_file():
                    self._send_json({"error": "Image not found"}, 404)
                    return
                ctype = "image/webp" if fpath.suffix.lower() == ".webp" else "image/png"
                raw = fpath.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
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
            rel = "index.html" if path == "/" else unquote(path.lstrip("/"))
            static_resolved = static_root.resolve()
            fpath = (static_resolved / rel).resolve()
            if not fpath.is_relative_to(static_resolved):
                self._send_json({"error": "Forbidden path"}, HTTPStatus.FORBIDDEN)
                return
            if static_root.exists() and fpath.is_file():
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
            if not self._check_auth():
                return
            path = urlparse(self.path).path.rstrip("/")
            try:
                body = self._read_json()
            except Exception:
                self._send_json({"error": "Invalid JSON"}, 400)
                return
            if path == "/api/v2/benchmark":
                try:
                    from pdagent.benchmarks import (
                        DEFAULT_DESIGNS,
                        DEFAULT_STRATEGIES,
                        BenchmarkConfig,
                        BenchmarkHarness,
                    )

                    designs = tuple(body.get("designs") or DEFAULT_DESIGNS)
                    strategies = tuple(body.get("strategies") or DEFAULT_STRATEGIES)
                    budget = max(1, min(int(body.get("budget", 5)), 20))
                    seed = int(body.get("seed", 42))
                    cfg = BenchmarkConfig(
                        designs=designs,
                        strategies=strategies,
                        budget=budget,
                        seed=seed,
                        mode="surrogate",
                    )
                    rep = BenchmarkHarness(cfg).run()
                    self._send_json({"report": rep.to_dict(), "markdown": rep.to_markdown()}, 200)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            if path == "/api/v2/rag-ablation":
                try:
                    from pdagent.benchmarks.schema import DEFAULT_DESIGNS
                    from pdagent.knowledge import run_rag_ablation

                    designs = tuple(body.get("designs") or DEFAULT_DESIGNS)
                    budget = max(1, min(int(body.get("budget", 3)), 10))
                    seed = int(body.get("seed", 42))
                    rep = run_rag_ablation(designs=designs, budget=budget, seed=seed)
                    self._send_json({"report": rep.to_dict(), "markdown": rep.to_markdown()}, 200)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            if path == "/api/v2/repair/propose":
                try:
                    from pdagent.design.registry import get_registry
                    from pdagent.orchestrator import DiagnosisRepairEngine

                    design_id = str(body.get("design_id", "gcd_nangate45"))
                    profile = get_registry().get(design_id)
                    engine = DiagnosisRepairEngine()
                    props = engine.propose_repairs(
                        profile,
                        failed_stage=str(body.get("failed_stage", "route")),
                        current_params=dict(body.get("current_params") or {}),
                        log_text=str(body.get("log_text", "")),
                        metrics=dict(body.get("metrics") or {}),
                        base_checkpoint_id=body.get("base_checkpoint_id"),
                    )
                    self._send_json({"proposals": [p.to_dict() for p in props]}, 200)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            if path == "/api/v1/sessions":
                try:
                    sid = str(body.get("session_id", "default"))
                    profile_id = body.get("profile_id")
                    sess = daemon.get_or_create_session(
                        sid,
                        design=str(body.get("design", "gcd")),
                        platform=str(body.get("platform", "nangate45")),
                        profile_id=str(profile_id) if profile_id else None,
                    )
                    self._send_json({"session_id": sid, "design": sess.mental_model.state["design"]}, 201)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
            parts = path.split("/")
            if len(parts) == 7 and parts[:4] == ["", "api", "v1", "sessions"] and parts[5] == "optimize" and parts[6] == "decision":
                sid = parts[4]
                try:
                    res = daemon.decide_optimize(
                        sid,
                        opt_id=str(body["opt_id"]),
                        decision=str(body["decision"]),
                        reason=str(body.get("reason", "Rejected by user")),
                    )
                    self._send_json(res, 202 if res.get("status") == "queued" else 200)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, 400)
                return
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
                    if action == "reject":
                        self._send_json(
                            daemon.reject_item(
                                sid,
                                plan_id=body.get("plan_id"),
                                change_id=body.get("change_id"),
                                opt_id=body.get("opt_id"),
                                reason=str(body.get("reason", "Rejected by user")),
                            ),
                            200,
                        )
                        return
                    if action == "optimize":
                        res = daemon.optimize_session(
                            sid,
                            goal=str(body.get("goal", "Maximize valid Fmax with 0 DRC")),
                            strategy=str(body.get("strategy", "stage_aware_agent")),
                            budget=int(body.get("budget", 3)),
                            rag_mode=str(body.get("rag_mode", "off")),
                            eval_mode=str(body.get("eval_mode", "auto")),
                            autonomy_mode=str(body.get("autonomy_mode", body.get("mode", "guided"))),
                            seed=int(body.get("seed", 42)),
                            num_cores=int(body.get("num_cores", 2)),
                            auto_approve=bool(body.get("auto_approve", False)),
                        )
                        self._send_json(res, 202 if res.get("status") == "queued" else 200)
                        return
                    if action == "stop":
                        self._send_json(daemon.stop_run(sid), 200)
                        return
                    if action == "analyze":
                        self._send_json(daemon.analyze_checkpoint(sid, checkpoint_id=str(body["checkpoint_id"]), question=str(body.get("question", "Analyze timing and power"))), 200)
                        return
                    if action == "fork":
                        self._send_json(daemon.fork_async(sid, stage=str(body["stage"]), params=body.get("params") or {}), 202)
                        return
                    if action == "eco":
                        if "eco_tcl" in body:
                            self._send_json(
                                {"error": "Raw eco_tcl is forbidden; use typed 'operation' (repair_timing_setup, repair_timing_hold, repair_design) and optional numeric 'flags'."},
                                400,
                            )
                            return
                        operation = body.get("operation", ECOOperation.REPAIR_TIMING_SETUP.value)
                        flags = body.get("flags")
                        self._send_json(
                            daemon.run_eco_async(
                                sid,
                                checkpoint_id=str(body["checkpoint_id"]),
                                operation=operation,
                                flags=flags,
                            ),
                            202,
                        )
                        return
                    if action == "compare":
                        self._send_json(daemon.compare_session_checkpoints(sid, cp_a=str(body["cp_a"]), cp_b=str(body["cp_b"])), 200)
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


def create_daemon_server(
    daemon: PDAgentDaemon,
    host: str = "127.0.0.1",
    port: int = 8000,
    *,
    auth_token: str | None = None,
    web_dir: Path | None = None,
) -> ThreadingHTTPServer:
    require_auth = (not is_loopback_host(host)) or (auth_token is not None)
    resolved_token = auth_token
    if require_auth and not resolved_token:
        resolved_token = secrets.token_urlsafe(32)
    srv = ThreadingHTTPServer(
        (host, port),
        make_handler(daemon, web_dir=web_dir, auth_token=resolved_token, require_auth=require_auth),
    )
    srv.auth_token = resolved_token  # type: ignore[attr-defined]
    srv.require_auth = require_auth  # type: ignore[attr-defined]
    return srv
