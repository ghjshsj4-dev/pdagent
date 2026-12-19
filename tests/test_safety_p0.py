"""Offline security and reliability regression tests for Phase 0A (P0 & P1 hardening)."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
import urllib.error
import urllib.request

import pdagent
from pdagent import cli_v1
from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.execution import ORFSBackend
from pdagent.execution.or_shell import ShellResult, validate_readonly_query
from pdagent.server import EventBus, MemoryGovernor
from pdagent.server.api import create_daemon_server, is_loopback_host
from pdagent.server.daemon import PDAgentDaemon
from pdagent.session import FlowSession
from pdagent.v1.conductor import Conductor, SignoffJudge
from pdagent.v1.eco_operator import ECOOperation, build_eco_command


def _http_call(
    url: str,
    *,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, bytes]:
    hdrs = dict(headers or {})
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as err:
        try:
            return err.code, err.read()
        finally:
            err.close()


class TestSafetyP0(unittest.TestCase):
    # --- 1. P0: eco_tcl RCE & typed ECOOperation ---
    def test_eco_operation_typed_validation_and_injection_rejection(self) -> None:
        self.assertEqual(build_eco_command(ECOOperation.REPAIR_TIMING_SETUP), "repair_timing -setup")
        self.assertEqual(
            build_eco_command("repair_timing_setup", {"setup_margin": 0.05, "max_buffer_percent": 15}),
            "repair_timing -setup -max_buffer_percent 15 -setup_margin 0.05",
        )
        self.assertEqual(
            build_eco_command("repair_timing_hold", {"hold_margin": 0.02}),
            "repair_timing -hold -hold_margin 0.02",
        )
        self.assertEqual(
            build_eco_command("repair_design", {"slew_margin": 10, "cap_margin": 5}),
            "repair_design -cap_margin 5 -slew_margin 10",
        )
        for bad_op in (
            "repair_timing -setup; exec id",
            "exec rm -rf /",
            "repair_timing -setup [exec whoami]",
            "",
            "unknown_eco",
        ):
            with self.assertRaises(ValueError):
                build_eco_command(bad_op)
        # Reject unknown, non-numeric, boolean, NaN, and out-of-range flags
        with self.assertRaises(ValueError):
            build_eco_command("repair_timing_setup", {"evil_flag": 1})
        with self.assertRaises(ValueError):
            build_eco_command("repair_timing_setup", {"setup_margin": "0.1; exec id"})  # type: ignore[dict-item]
        with self.assertRaises(ValueError):
            build_eco_command("repair_timing_setup", {"setup_margin": True})
        with self.assertRaises(ValueError):
            build_eco_command("repair_timing_setup", {"setup_margin": float("nan")})
        with self.assertRaises(ValueError):
            build_eco_command("repair_timing_setup", {"setup_margin": 999.0})

    def test_api_eco_rejects_raw_eco_tcl_with_400(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            daemon = PDAgentDaemon(
                sessions_root=Path(tmp) / "sessions",
                backend=ORFSBackend(orfs_flow=Path(tmp) / "flow", lock_path=Path(tmp) / "l.lock"),
                governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9),
            )
            srv = create_daemon_server(daemon, host="127.0.0.1", port=0)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                st, _ = _http_call(f"{base}/api/v1/sessions", method="POST", payload={"session_id": "s_eco"})
                self.assertEqual(st, 201)

                # Legacy free-form eco_tcl MUST be rejected with HTTP 400
                st_rce, body_rce = _http_call(
                    f"{base}/api/v1/sessions/s_eco/eco",
                    method="POST",
                    payload={"checkpoint_id": "cp_001", "eco_tcl": "repair_timing -setup; exec id"},
                )
                self.assertEqual(st_rce, 400)
                self.assertIn("eco_tcl", body_rce.decode("utf-8"))

                # Arbitrary Tcl inside operation MUST be rejected with HTTP 400
                st_bad_op, _ = _http_call(
                    f"{base}/api/v1/sessions/s_eco/eco",
                    method="POST",
                    payload={"checkpoint_id": "cp_001", "operation": "exec id"},
                )
                self.assertEqual(st_bad_op, 400)

                # Invalid flag value MUST be rejected with HTTP 400
                st_bad_flag, _ = _http_call(
                    f"{base}/api/v1/sessions/s_eco/eco",
                    method="POST",
                    payload={"checkpoint_id": "cp_001", "operation": "repair_timing_setup", "flags": {"setup_margin": "1; exec id"}},
                )
                self.assertEqual(st_bad_flag, 400)
            finally:
                srv.shutdown()
                srv.server_close()
                daemon.shutdown()

    # --- 2. P0: Unauthenticated 0.0.0.0 binding & default 127.0.0.1 ---
    def test_cli_default_host_is_loopback_and_non_loopback_requires_token(self) -> None:
        parser = cli_v1.build_parser()
        args = parser.parse_args(["serve"])
        self.assertEqual(args.host, "127.0.0.1")

        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("0.0.0.0"))
        self.assertFalse(is_loopback_host("10.0.0.5"))

        with tempfile.TemporaryDirectory() as tmp:
            daemon = PDAgentDaemon(
                sessions_root=Path(tmp) / "sessions",
                governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9),
            )
            srv = create_daemon_server(daemon, host="0.0.0.0", port=0)
            port = srv.server_address[1]
            token = srv.auth_token
            self.assertTrue(srv.require_auth)
            self.assertTrue(isinstance(token, str) and len(token) >= 24)
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Read-only health remains accessible
                st_h, _ = _http_call(f"{base}/api/v1/health")
                self.assertEqual(st_h, 200)

                # Mutating POST without token -> 401
                st_no_tok, _ = _http_call(f"{base}/api/v1/sessions", method="POST", payload={"session_id": "s_unauth"})
                self.assertEqual(st_no_tok, 401)

                # Mutating POST with wrong token -> 401
                st_bad_tok, _ = _http_call(
                    f"{base}/api/v1/sessions",
                    method="POST",
                    payload={"session_id": "s_unauth"},
                    headers={"X-PDAgent-Token": "wrong-token"},
                )
                self.assertEqual(st_bad_tok, 401)

                # Mutating POST with X-PDAgent-Token -> 201
                st_ok_hdr, _ = _http_call(
                    f"{base}/api/v1/sessions",
                    method="POST",
                    payload={"session_id": "s_auth1"},
                    headers={"X-PDAgent-Token": token},
                )
                self.assertEqual(st_ok_hdr, 201)

                # Mutating POST with Authorization: Bearer -> 201
                st_ok_bearer, _ = _http_call(
                    f"{base}/api/v1/sessions",
                    method="POST",
                    payload={"session_id": "s_auth2"},
                    headers={"Authorization": f"Bearer {token}"},
                )
                self.assertEqual(st_ok_bearer, 201)
            finally:
                srv.shutdown()
                srv.server_close()
                daemon.shutdown()

    # --- 3. P0: Path traversal (is_relative_to) ---
    def test_path_traversal_and_sibling_prefix_bypass_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            web_dir = root / "web"
            web_dir.mkdir()
            (web_dir / "index.html").write_text("<html>ok</html>", encoding="utf-8")
            # Sibling directory whose string path shares the prefix of web_dir!
            web_secret = root / "web_secret"
            web_secret.mkdir()
            (web_secret / "secret.txt").write_text("TOP_SECRET", encoding="utf-8")

            flow = root / "flow"
            rep_v1 = flow / "reports" / "nangate45" / "gcd" / "v1"
            rep_v1.mkdir(parents=True)
            (rep_v1 / "ok.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            rep_v1_secret = flow / "reports" / "nangate45" / "gcd" / "v1_secret"
            rep_v1_secret.mkdir(parents=True)
            (rep_v1_secret / "leak.png").write_bytes(b"SECRET_IMG")

            odb_dir = flow / "results" / "nangate45" / "gcd" / "v1"
            odb_dir.mkdir(parents=True)
            odb = odb_dir / "2_floorplan.odb"
            odb.write_bytes(b"ODB")

            daemon = PDAgentDaemon(
                sessions_root=root / "sessions",
                backend=ORFSBackend(orfs_flow=flow, lock_path=root / "l.lock"),
                governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9),
            )
            sess = daemon.get_or_create_session("s_trav", design="gcd", platform="nangate45")
            cp = CheckpointRecord(
                checkpoint_id="cp_001_floorplan",
                stage="floorplan",
                parent_checkpoint_id=None,
                branch_id=sess.active_branch_id,
                attempt_id="attempt_001",
                platform="nangate45",
                design="gcd",
                variant="v1",
                input_variant=None,
                odb_path=str(odb),
                odb_sha256="abc",
                sdc_path=None,
                sdc_sha256=None,
                config_fingerprint="cfg1",
                fidelity="floorplan_estimate",
                is_full_foundry_signoff=False,
            )
            sess.ledger.add_checkpoint(cp)

            srv = create_daemon_server(daemon, host="127.0.0.1", port=0, web_dir=web_dir)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # Valid static and valid image work
                st_idx, _ = _http_call(f"{base}/")
                self.assertEqual(st_idx, 200)
                st_img, _ = _http_call(f"{base}/api/v1/sessions/s_trav/checkpoints/cp_001_floorplan/image/ok.png")
                self.assertEqual(st_img, 200)

                # Static sibling-prefix traversal -> 403
                st_static_sib, _ = _http_call(f"{base}/..%2fweb_secret%2fsecret.txt")
                self.assertEqual(st_static_sib, 403)

                # Image sibling-prefix traversal -> 403 (would have bypassed str.startswith!)
                st_img_sib, _ = _http_call(f"{base}/api/v1/sessions/s_trav/checkpoints/cp_001_floorplan/image/..%2fv1_secret%2fleak.png")
                self.assertEqual(st_img_sib, 403)

                # Direct parent traversal -> 403
                st_img_up, _ = _http_call(f"{base}/api/v1/sessions/s_trav/checkpoints/cp_001_floorplan/image/..%2f..%2f..%2f..%2fweb_secret%2fsecret.txt")
                self.assertEqual(st_img_up, 403)
            finally:
                srv.shutdown()
                srv.server_close()
                daemon.shutdown()

    # --- 4. P0: OpenROADShell read-only allowlist ---
    def test_readonly_shell_allowlist_and_metacharacter_blocks(self) -> None:
        for good in (
            "report_wns",
            "report_checks -path_delay max -group_count 6",
            "get_cells *",
            "get_nets clk",
            "all_clocks",
            "report_check_types -max_slew",
        ):
            self.assertEqual(validate_readonly_query(good), good)

        for bad in (
            "report_wns > /tmp/pwn",
            "report_wns | cat /etc/passwd",
            "report_wns; exit",
            "report_wns $env(HOME)",
            "report_wns [exec id]",
            "report_wns `id`",
            "eval report_wns",
            "uplevel 1 exit",
            "puts hello",
            "report_wns eval",
            "report_wns puts",
            "report_wns\nexit",
            "repair_timing -setup",
        ):
            with self.assertRaises(PermissionError, msg=f"Should have blocked: {bad!r}"):
                validate_readonly_query(bad)

    # --- 5. P0: Fail-closed SignoffJudge ---
    def test_signoff_judge_fail_closed_for_missing_drc_and_drv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ldir = Path(tmp)
            # Clean complete report -> passed
            full_clean = {
                "finish__timing__setup__ws": 0.05,
                "finish__timing__hold__ws": 0.02,
                "detailedroute__route__drc_errors": 0,
                "finish__timing__drv__max_slew": 0,
                "finish__timing__drv__max_cap": 0,
                "finish__timing__drv__max_fanout": 0,
                "finish__power__total": 0.004,
            }
            (ldir / "6_report.json").write_text(json.dumps(full_clean), encoding="utf-8")
            status, _ = SignoffJudge.evaluate(str(ldir))
            self.assertEqual(status, "passed")

            # Missing DRC -> unverified (never passed!)
            no_drc = {k: v for k, v in full_clean.items() if k != "detailedroute__route__drc_errors"}
            (ldir / "6_report.json").write_text(json.dumps(no_drc), encoding="utf-8")
            status_no_drc, _ = SignoffJudge.evaluate(str(ldir))
            self.assertEqual(status_no_drc, "unverified")

            # Missing any DRV metric -> unverified
            for drv_key in ("finish__timing__drv__max_slew", "finish__timing__drv__max_cap", "finish__timing__drv__max_fanout"):
                partial = {k: v for k, v in full_clean.items() if k != drv_key}
                (ldir / "6_report.json").write_text(json.dumps(partial), encoding="utf-8")
                st_drv, _ = SignoffJudge.evaluate(str(ldir))
                self.assertEqual(st_drv, "unverified", msg=f"Missing {drv_key} must return unverified")

            # Non-zero DRC -> failed
            bad_drc = dict(full_clean, detailedroute__route__drc_errors=3)
            (ldir / "6_report.json").write_text(json.dumps(bad_drc), encoding="utf-8")
            st_bad_drc, _ = SignoffJudge.evaluate(str(ldir))
            self.assertEqual(st_bad_drc, "failed")

            # Non-zero DRV -> failed
            bad_drv = dict(full_clean, finish__timing__drv__max_cap=2)
            (ldir / "6_report.json").write_text(json.dumps(bad_drv), encoding="utf-8")
            st_bad_drv, _ = SignoffJudge.evaluate(str(ldir))
            self.assertEqual(st_bad_drv, "failed")

            # Missing 6_report.json -> unverified
            (ldir / "6_report.json").unlink()
            st_missing, _ = SignoffJudge.evaluate(str(ldir))
            self.assertEqual(st_missing, "unverified")

    # --- 6. P1: Workbench XSS & listener leak hardening ---
    def test_workbench_js_escapes_html_and_avoids_listener_and_sse_leaks(self) -> None:
        js = (Path(pdagent.__file__).resolve().parent / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn("function escHtml(", js)
        self.assertNotIn('$("missionLog").innerHTML +=', js)
        self.assertNotIn('$("sessionSelect").innerHTML =', js)
        self.assertIn("disconnectSSE()", js)
        self.assertIn("activeEventSource.close()", js)
        # Global mousemove/mouseup must NOT be inside bindViewportPanZoom
        bind_block = js.split("function bindViewportPanZoom()")[1]
        self.assertNotIn('window.addEventListener("mousemove"', bind_block)
        self.assertNotIn('window.addEventListener("mouseup"', bind_block)

    # --- 7. P1: _shells LRU cap & pre-ORFS cleanup ---
    def test_daemon_shells_lru_cap_and_close_before_heavy_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daemon = PDAgentDaemon(
                sessions_root=root / "sessions",
                backend=ORFSBackend(orfs_flow=root / "flow", lock_path=root / "l.lock"),
                governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9),
            )
            self.assertEqual(daemon.max_shells, 1)
            sess = daemon.get_or_create_session("s_lru")
            for idx in (1, 2):
                cp = CheckpointRecord(
                    checkpoint_id=f"cp_00{idx}_floorplan",
                    stage="floorplan",
                    parent_checkpoint_id=None,
                    branch_id=sess.active_branch_id,
                    attempt_id=f"attempt_00{idx}",
                    platform="nangate45",
                    design="gcd",
                    variant=f"v{idx}",
                    input_variant=None,
                    odb_path=str(root / f"{idx}.odb"),
                    odb_sha256=f"sha{idx}",
                    sdc_path=None,
                    sdc_sha256=None,
                    config_fingerprint=f"cfg{idx}",
                    fidelity="floorplan_estimate",
                    is_full_foundry_signoff=False,
                )
                sess.ledger.add_checkpoint(cp)

            created_shells: list[MagicMock] = []
            def _make_shell():
                sh = MagicMock()
                sh.load_checkpoint.return_value = ShellResult(True, "load", "", None, 0.01, None, None)
                sh.query.return_value = ShellResult(True, "report_wns", "wns 0.05", None, 0.01, None, None)
                created_shells.append(sh)
                return sh

            try:
                with patch("pdagent.server.daemon.OpenROADShell", side_effect=_make_shell):
                    daemon.run_tcl_query("s_lru", checkpoint_id="cp_001_floorplan", command="report_wns")
                    self.assertEqual(len(daemon._shells), 1)
                    self.assertEqual(created_shells[0].close.call_count, 0)

                    # Querying second checkpoint with max_shells=1 must evict and close first shell
                    daemon.run_tcl_query("s_lru", checkpoint_id="cp_002_floorplan", command="report_wns")
                    self.assertEqual(len(daemon._shells), 1)
                    self.assertEqual(created_shells[0].close.call_count, 1)
                    self.assertIn("s_lru:cp_002_floorplan", daemon._shells)

                # Submitting a heavy ORFS stage job must close active shells before running ORFS
                closed_before_stage = {}
                done_ev = threading.Event()
                def _fake_run_stage(**kwargs):
                    closed_before_stage["open_shells"] = len(daemon._shells)
                    done_ev.set()
                    raise RuntimeError("stop after shell check")

                with patch.object(sess, "run_stage", side_effect=_fake_run_stage):
                    daemon.run_stage_async("s_lru", stage="synth")
                    self.assertTrue(done_ev.wait(timeout=5.0))
                self.assertEqual(closed_before_stage.get("open_shells"), 0)
                self.assertEqual(created_shells[1].close.call_count, 1)
            finally:
                daemon.shutdown()

    # --- 8. P1: OscillationDetector & CorrectionEngine wired in Conductor ---
    def test_conductor_oscillation_detection_and_correction_engine_escalation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp) / "flow"
            sess = FlowSession.create(
                Path(tmp) / "s_osc",
                session_id="s_osc",
                backend=ORFSBackend(orfs_flow=flow, lock_path=Path(tmp) / "l.lock"),
            )
            bus = EventBus()
            cond = Conductor(bus=bus)

            # 1) PDN-0006 in autonomous mode must escalate to HITL via CorrectionEngine (never auto-apply)
            run_count = {"n": 0}
            def _pdn_fail(cmd, cwd, env, timeout_s):
                run_count["n"] += 1
                target = cmd[-1].replace("do-", "")
                if target == "floorplan":
                    return {"status": "failed", "returncode": 2, "duration_s": 0.1, "output_tail": "[ERROR PDN-0006] PDN grid failed"}
                variant = next(a.split("=", 1)[1] for a in cmd if a.startswith("FLOW_VARIANT="))
                rdir = flow / "results" / "nangate45" / "gcd" / variant
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / "1_synth.odb").write_bytes(b"SYNTH")
                return {"status": "ok", "returncode": 0, "duration_s": 0.1, "output_tail": "ok"}

            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_pdn_fail):
                plan = cond.propose_plan(sess, "Run floorplan at 60% utilization", mode="autonomous")
                out = cond.execute_plan(sess, plan.plan_id)
                self.assertEqual(out["status"], "awaiting_approval")

                # 2) Re-executing the exact same failing floorplan config must be blocked by OscillationDetector
                before_calls = run_count["n"]
                plan2 = cond.propose_plan(sess, "Run floorplan at 60% utilization", mode="autonomous")
                out2 = cond.execute_plan(sess, plan2.plan_id)
                self.assertEqual(out2["status"], "stopped")
                self.assertEqual(out2["reason"], "oscillation_detected")
                self.assertEqual(run_count["n"], before_calls)
                self.assertTrue(any(ev["event"] == "oscillation_detected" for ev in cond.mission_logs["s_osc"]))


if __name__ == "__main__":
    unittest.main()
