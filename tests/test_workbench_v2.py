"""Offline unit and REST API tests for the V2.0 Workbench UI and endpoints."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from pdagent.benchmarks.llm_strategy import LLMCallResult
from pdagent.server.api import create_daemon_server
from pdagent.server.daemon import PDAgentDaemon
from pdagent.server.governor import MemoryGovernor


def _http_json(url: str, payload: dict | None = None) -> tuple[int, dict]:
    if payload is None:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


class TestWorkbenchV2(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        from pdagent.execution.orfs_backend import ORFSBackend
        self.daemon = PDAgentDaemon(
            sessions_root=Path(self._tmp.name) / "sessions",
            backend=ORFSBackend(orfs_flow=Path(self._tmp.name) / "orfs_flow"),
            governor=MemoryGovernor(min_headroom_mb=1, max_disk_used_pct=99.9),
        )
        self.srv = create_daemon_server(self.daemon, host="127.0.0.1", port=0)
        self.port = self.srv.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.daemon.shutdown()
        self._tmp.cleanup()

    def _wait_v2_done(self, sid: str, timeout_s: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            _, st = _http_json(f"{self.base}/api/v1/sessions/{sid}/state")
            v2 = st.get("v2_optimize")
            if v2 and v2.get("status") in {"completed", "stopped"}:
                return st
            time.sleep(0.05)
        self.fail(f"Timed out waiting for v2_optimize completion on session {sid}")

    def test_profiles_endpoint_and_profile_based_session_creation(self) -> None:
        status, body = _http_json(f"{self.base}/api/v1/profiles")
        self.assertEqual(status, 200)
        profiles = body["profiles"]
        ids = {p["id"] for p in profiles}
        self.assertTrue({"gcd_nangate45", "aes_nangate45", "gcd_sky130hd"}.issubset(ids))
        sky = next(p for p in profiles if p["id"] == "gcd_sky130hd")
        self.assertEqual(sky["design"], "gcd")
        self.assertEqual(sky["platform"], "sky130hd")
        self.assertGreater(sky["default_clock_period_ns"], 0.0)
        self.assertIn("clock_period_ns", sky["applicable_params"])

        c_status, created = _http_json(
            f"{self.base}/api/v1/sessions",
            {"session_id": "sky_ui_01", "profile_id": "gcd_sky130hd"},
        )
        self.assertEqual(c_status, 201)
        self.assertEqual(created["design"]["design"], "gcd")
        self.assertEqual(created["design"]["platform"], "sky130hd")

    def test_v2_optimize_guided_hitl_reject_and_approve(self) -> None:
        _http_json(f"{self.base}/api/v1/sessions", {"session_id": "opt_s1", "profile_id": "gcd_nangate45"})

        # 1. Guided proposal -> Reject
        s1, prop1 = _http_json(
            f"{self.base}/api/v1/sessions/opt_s1/optimize",
            {
                "goal": "Maximize Fmax",
                "strategy": "gp_bo",
                "budget": 2,
                "rag_mode": "off",
                "eval_mode": "surrogate",
                "autonomy_mode": "guided",
            },
        )
        self.assertEqual(s1, 200)
        self.assertEqual(prop1["status"], "awaiting_approval")
        r_status, rej = _http_json(
            f"{self.base}/api/v1/sessions/opt_s1/optimize/decision",
            {"opt_id": prop1["opt_id"], "decision": "reject"},
        )
        self.assertEqual(r_status, 200)
        self.assertEqual(rej["status"], "rejected")

        # 2. Guided proposal -> Approve -> Runs surrogate optimization
        s2, prop2 = _http_json(
            f"{self.base}/api/v1/sessions/opt_s1/optimize",
            {
                "goal": "Close timing cleanly",
                "strategy": "stage_aware_agent",
                "budget": 2,
                "rag_mode": "off",
                "eval_mode": "surrogate",
                "autonomy_mode": "guided",
            },
        )
        self.assertEqual(s2, 200)
        a_status, app = _http_json(
            f"{self.base}/api/v1/sessions/opt_s1/optimize/decision",
            {"opt_id": prop2["opt_id"], "decision": "approve"},
        )
        self.assertEqual(a_status, 202)
        self.assertEqual(app["status"], "queued")

        st = self._wait_v2_done("opt_s1")
        v2 = st["v2_optimize"]
        self.assertEqual(v2["status"], "completed")
        self.assertEqual(v2["strategy"], "stage_aware_agent")
        self.assertEqual(v2["model_id"], "deterministic")
        self.assertEqual(v2["llm_calls"], 0)
        self.assertEqual(v2["total_tokens"], 0)
        self.assertEqual(len(v2["trials"]), 2)
        self.assertGreater(v2["peak_rss_mb"], 0.0)
        for t in v2["trials"]:
            for key in ("wns_ns", "fmax_mhz", "area_um2", "power_mw", "drc_errors", "drv_violations"):
                self.assertIn(key, t)

        events = [e["event"] for e in st["mission_log"]]
        self.assertIn("optimize_rejected", events)
        self.assertIn("optimize_trial_finished", events)
        self.assertIn("optimize_completed", events)

    def test_v2_optimize_llm_telemetry_and_validation(self) -> None:
        self.daemon.get_or_create_session("opt_llm", profile_id="gcd_nangate45")

        def _fake_llm(messages):
            return LLMCallResult(
                content=json.dumps(
                    {
                        "params": {
                            "clock_period_ns": 0.48,
                            "CORE_UTILIZATION": 50,
                            "PLACE_DENSITY_LB_ADDON": 0.2,
                            "ABC_AREA": 1,
                            "TNS_END_PERCENT": 100,
                        },
                        "rationale": "Mocked LLM proposal with ABC_AREA=1",
                    }
                ),
                model_id="gemini-2.5-flash",
                prompt_tokens=200,
                completion_tokens=100,
                total_tokens=300,
            )

        res = self.daemon.optimize_session(
            "opt_llm",
            strategy="llm_stage_agent",
            budget=2,
            rag_mode="curated",
            eval_mode="surrogate",
            autonomy_mode="autonomous",
            llm_fn=_fake_llm,
        )
        self.assertEqual(res["status"], "queued")
        st = self._wait_v2_done("opt_llm")
        v2 = st["v2_optimize"]
        self.assertEqual(v2["model_id"], "gemini-2.5-flash")
        self.assertEqual(v2["llm_calls"], 2)
        self.assertEqual(v2["total_tokens"], 600)
        self.assertEqual(v2["rag_mode"], "curated")
        self.assertTrue(v2["rag_hits"], "Expected non-empty rag_hits for rag_mode=curated")
        self.assertIn("stage-synth", v2["skill_specs"])
        self.assertTrue(all(t["rag_hits"] and t["skill_specs"] for t in v2["trials"]))

        # Invalid strategy returns HTTP 400
        req = urllib.request.Request(
            f"{self.base}/api/v1/sessions/opt_llm/optimize",
            data=json.dumps({"strategy": "nonexistent_algo"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 400)

        # V1 reject endpoint works cleanly
        rj_status, rj_body = _http_json(
            f"{self.base}/api/v1/sessions/opt_llm/reject",
            {"plan_id": "plan_001", "reason": "Not needed"},
        )
        self.assertEqual(rj_status, 200)
        self.assertEqual(rj_body["status"], "rejected")

    def test_web_ui_contains_v2_controls_and_xss_helpers(self) -> None:
        web_dir = Path(__file__).resolve().parents[1] / "src" / "pdagent" / "web"
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        js = (web_dir / "app.js").read_text(encoding="utf-8")
        for dom_id in ("profileSelect", "workModeSelect", "strategySelect", "budgetSelect", "ragModeSelect"):
            self.assertIn(f'id="{dom_id}"', html)
        for token in ("function escHtml(", "/api/v1/profiles", "/optimize/decision", "data-opt-approve", "data-opt-reject"):
            self.assertIn(token, js)


    def test_v2_run_images_endpoint_and_traversal_block(self) -> None:
        rep_dir = self.daemon.backend.orfs_flow / "reports" / "sky130hd" / "gcd" / "run_demo_01"
        rep_dir.mkdir(parents=True, exist_ok=True)
        (rep_dir / "final_all.webp").write_bytes(b"RIFFdemoWEBP")
        status, body = _http_json(f"{self.base}/api/v1/runs/sky130hd/gcd/run_demo_01/images")
        self.assertEqual(status, 200)
        self.assertEqual(body["images"], ["final_all.webp"])
        with urllib.request.urlopen(
            f"{self.base}/api/v1/runs/sky130hd/gcd/run_demo_01/image/final_all.webp", timeout=5
        ) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get("Content-Type"), "image/webp")
            self.assertEqual(resp.read(), b"RIFFdemoWEBP")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(
                f"{self.base}/api/v1/runs/sky130hd/gcd/run_demo_01/image/..%2F..%2Fetc%2Fpasswd", timeout=5
            )
        self.assertEqual(ctx.exception.code, 403)

if __name__ == "__main__":
    unittest.main()
