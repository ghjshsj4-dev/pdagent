"""Offline unit tests for Milestones E & F: correction engine and physical model contracts."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from pdagent.correction import CorrectionEngine, OscillationDetector, classify_failure
from pdagent.design.physical_model import MacroRecord, evaluate_macro_check_applicability
from pdagent.execution import ORFSBackend
from pdagent.session import FlowSession


class TestCorrectionAndPhysicalModel(unittest.TestCase):
    def _session(self, tmp: str) -> FlowSession:
        t = Path(tmp)
        b = ORFSBackend(orfs_flow=t / "flow", lock_path=t / "test.lock")
        return FlowSession.create(t / "s_corr", session_id="s_corr", backend=b)

    def test_classify_real_dpl_0033_error(self) -> None:
        fc = classify_failure("route", "528:[ERROR DPL-0033] detailed placement checks failed during check placement.")
        self.assertEqual(fc.code, "DPL-0033")
        self.assertEqual(fc.category, "placement_legality")
        self.assertEqual(fc.upstream_root_cause_stage, "floorplan")

    def test_global_rollback_recommended_for_route_dpl_0033(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._session(tmp)
            dec = CorrectionEngine().decide(
                session=sess,
                stage="route",
                log_text="[ERROR DPL-0033] detailed placement checks failed",
                current_params={"CORE_UTILIZATION": 60.0},
            )
            self.assertEqual(dec.action, "global_rollback")
            self.assertEqual(dec.target_stage, "floorplan")
            self.assertEqual(dec.suggested_params["CORE_UTILIZATION"], 50.0)
            self.assertTrue(dec.requires_hitl)

    def test_local_retry_for_floorplan_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._session(tmp)
            dec = CorrectionEngine().decide(
                session=sess,
                stage="floorplan",
                log_text="[ERROR DPL-0033] floorplan placement legality failed",
                current_params={"CORE_UTILIZATION": 60.0},
            )
            self.assertEqual(dec.action, "local_retry")
            self.assertEqual(dec.target_stage, "floorplan")
            self.assertEqual(dec.suggested_params["CORE_UTILIZATION"], 55.0)
            self.assertFalse(dec.requires_hitl)

    def test_oscillation_detector_blocks_duplicate_and_aba(self) -> None:
        det = OscillationDetector()
        fp_a = det.fingerprint("cp_001_synth", "floorplan", "cfg_60")
        fp_b = det.fingerprint("cp_001_synth", "floorplan", "cfg_50")
        self.assertFalse(det.is_duplicate_or_oscillating(fp_a))
        det.record(fp_a)
        det.record(fp_b)
        self.assertTrue(det.is_duplicate_or_oscillating(fp_a))

    def test_budget_exhaustion_stops_correction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._session(tmp)
            sess.mental_model.state["execution_budget"]["total_attempts_used"] = 10
            dec = CorrectionEngine().decide(session=sess, stage="route", log_text="[ERROR GRT-0118] congestion")
            self.assertEqual(dec.action, "stop")

    def test_macro_applicability_not_fake_pass_for_gcd(self) -> None:
        gcd_check = evaluate_macro_check_applicability([])
        self.assertEqual(gcd_check["status"], "not_applicable")
        sram = MacroRecord(instance_name="u_sram_0", master_name="SRAM_256x32", width_um=120.0, height_um=80.0)
        macro_check = evaluate_macro_check_applicability([sram])
        self.assertEqual(macro_check["status"], "applicable")
        self.assertEqual(macro_check["macro_count"], 1)


    def test_pdn_0006_escalates_instead_of_util_drop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = FlowSession.create(Path(tmp) / "s_pdn", session_id="s_pdn")
            dec = CorrectionEngine().decide(
                session=sess,
                stage="floorplan",
                log_text="[ERROR PDN-0006] PDN grid failed",
                current_params={"CORE_UTILIZATION": 60.0},
            )
            self.assertEqual(dec.action, "escalate_hitl")
            self.assertEqual(dec.suggested_params, {})
            self.assertTrue(dec.requires_hitl)

if __name__ == "__main__":
    unittest.main()
