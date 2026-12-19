import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

import pdagent
from pdagent.execution import ORFSBackend
from pdagent.server.api import create_daemon_server
from pdagent.server.daemon import PDAgentDaemon


def _http_json(url: str, method: str = "GET", body: dict | None = None, headers: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        try:
            payload = json.loads(err.read().decode("utf-8"))
            return err.code, payload
        finally:
            err.close()


class TestPhase5V2Release(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        backend = ORFSBackend(orfs_flow=self.tmp_path / "orfs", lock_path=self.tmp_path / "orfs.lock")
        self.daemon = PDAgentDaemon(sessions_root=self.tmp_path / "sessions", backend=backend)
        self.server = create_daemon_server(self.daemon, host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=2.0)
        self._tmp.cleanup()

    def test_version_and_unified_blueprint_exist(self) -> None:
        self.assertEqual(pdagent.__version__, "2.0.0")
        bp = Path(__file__).resolve().parent.parent / "docs" / "V2_BLUEPRINT.md"
        self.assertTrue(bp.is_file())
        text = bp.read_text(encoding="utf-8")
        self.assertIn("PDAgent 2.0 Blueprint", text)
        self.assertIn("/api/v2/status", text)

    def test_v2_status_endpoint(self) -> None:
        code, data = _http_json(f"{self.base_url}/api/v2/status")
        self.assertEqual(code, 200)
        self.assertEqual(data["version"], "2.0.0")
        self.assertIn("gcd_nangate45", data["designs"])
        self.assertIn("aes_nangate45", data["designs"])
        self.assertIn("gcd_sky130hd", data["designs"])
        self.assertIn("gp_bo", data["strategies"])
        self.assertEqual(len(data["stage_skills"]), 6)

    def test_v2_benchmark_endpoint(self) -> None:
        code, data = _http_json(
            f"{self.base_url}/api/v2/benchmark",
            method="POST",
            body={
                "designs": ["gcd_nangate45"],
                "strategies": ["default_orfs", "gp_bo"],
                "budget": 3,
                "seed": 42,
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(data["report"]["mode"], "surrogate")
        self.assertIn("gcd_nangate45", data["report"]["results"])
        self.assertIn("| Design | Strategy |", data["markdown"])

    def test_v2_rag_ablation_endpoint(self) -> None:
        code, data = _http_json(
            f"{self.base_url}/api/v2/rag-ablation",
            method="POST",
            body={"designs": ["gcd_nangate45"], "budget": 2, "seed": 42},
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(data["report"]["rows"]), 3)
        self.assertIn("RAG Mode", data["markdown"])

    def test_v2_repair_propose_endpoint_and_auth_enforcement(self) -> None:
        # 1. GRT-0118 on aes respects FLOORPLAN_DEF (1 option, no CORE_UTILIZATION)
        code, data = _http_json(
            f"{self.base_url}/api/v2/repair/propose",
            method="POST",
            body={
                "design_id": "aes_nangate45",
                "failed_stage": "route",
                "current_params": {"clock_period_ns": 0.90, "PLACE_DENSITY_LB_ADDON": 0.30},
                "log_text": "[ERROR GRT-0118] Routing congestion.",
            },
        )
        self.assertEqual(code, 200)
        self.assertEqual(len(data["proposals"]), 1)
        self.assertNotIn("CORE_UTILIZATION", data["proposals"][0]["proposed_params"])

        # 2. PDN-0006 escalates cleanly
        code2, data2 = _http_json(
            f"{self.base_url}/api/v2/repair/propose",
            method="POST",
            body={
                "design_id": "gcd_nangate45",
                "failed_stage": "floorplan",
                "current_params": {"clock_period_ns": 0.50, "CORE_UTILIZATION": 55},
                "log_text": "[ERROR PDN-0006] Power grid failure.",
            },
        )
        self.assertEqual(code2, 200)
        self.assertEqual(data2["proposals"][0]["kind"], "escalate")

        # 3. Non-loopback auth token enforced on /api/v2/* POST endpoints
        auth_srv = create_daemon_server(
            self.daemon,
            host="127.0.0.1",
            port=0,
            auth_token="v2-secret-token",
        )
        auth_thread = threading.Thread(target=auth_srv.serve_forever, daemon=True)
        auth_thread.start()
        try:
            auth_url = f"http://127.0.0.1:{auth_srv.server_address[1]}/api/v2/repair/propose"
            c_unauth, _ = _http_json(auth_url, method="POST", body={"design_id": "gcd_nangate45"})
            self.assertEqual(c_unauth, 401)
            c_ok, _ = _http_json(
                auth_url,
                method="POST",
                body={"design_id": "gcd_nangate45", "failed_stage": "floorplan", "log_text": "[ERROR PDN-0006]"},
                headers={"X-PDAgent-Token": "v2-secret-token"},
            )
            self.assertEqual(c_ok, 200)
        finally:
            auth_srv.shutdown()
            auth_srv.server_close()
            auth_thread.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()
