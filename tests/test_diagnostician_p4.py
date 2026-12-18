"""Offline tests for P4: error-code skills, Diagnostician, and ranked Strategist."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from pdagent.session import FlowSession
from pdagent.v1.contracts import Incident
from pdagent.v1.diagnostician import Diagnostician, Strategist, load_error_skill


class TestDiagnosticianP4(unittest.TestCase):
    def test_error_code_skills_load_deterministically(self) -> None:
        for code in ("DPL-0033", "GRT-0118", "PDN-0006", "MPL-0020", "STA-2141"):
            sk = load_error_skill(code)
            self.assertIsNotNone(sk, code)

    def test_grt_0118_produces_two_ranked_options_on_gcd_and_one_on_aes(self) -> None:
        inc = Incident("i1", "attempt_005", "route", ["GRT-0118"], [], "[ERROR GRT-0118] Routing congestion too high.")
        rc, sk = Diagnostician().diagnose(inc)
        self.assertEqual(rc.category, "routing_congestion")
        self.assertEqual(sk["name"], "err-grt-0118")
        with tempfile.TemporaryDirectory() as tmp:
            s_gcd = FlowSession.create(Path(tmp) / "g", session_id="g", design="gcd")
            opts_gcd = Strategist().propose(session=s_gcd, incident=inc, root_cause=rc, current_knobs={"CORE_UTILIZATION": 60.0})
            self.assertEqual(len(opts_gcd), 2)
            self.assertEqual(opts_gcd[0].target_stage, "place")
            self.assertEqual(opts_gcd[1].target_stage, "floorplan")

            s_aes = FlowSession.create(Path(tmp) / "a", session_id="a", design="aes")
            opts_aes = Strategist().propose(session=s_aes, incident=inc, root_cause=rc, current_knobs={})
            self.assertEqual(len(opts_aes), 1)
            self.assertNotIn("CORE_UTILIZATION", opts_aes[0].params_delta)

    def test_pdn_0006_escalates_cleanly(self) -> None:
        inc = Incident("i2", "attempt_002", "floorplan", ["PDN-0006"], [], "[ERROR PDN-0006] PDN strap failed.")
        rc, _ = Diagnostician().diagnose(inc)
        with tempfile.TemporaryDirectory() as tmp:
            s = FlowSession.create(Path(tmp) / "p", session_id="p", design="gcd")
            opts = Strategist().propose(session=s, incident=inc, root_cause=rc, current_knobs={"CORE_UTILIZATION": 60.0})
            self.assertEqual(opts[0].kind, "escalate")


if __name__ == "__main__":
    unittest.main()
