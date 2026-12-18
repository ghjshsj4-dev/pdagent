"""Offline unit tests for Milestone B: CheckpointLedger, MentalModel, and FlowSession."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from pdagent.execution import ORFSBackend
from pdagent.session import FlowSession, make_metric


def _fake_stage_runner(flow_root: Path):
    def _run(cmd, cwd, env, timeout_s):
        variant = next(arg.split("=", 1)[1] for arg in cmd if arg.startswith("FLOW_VARIANT="))
        target = cmd[-1].replace("do-", "")
        odb_map = {
            "synth": "1_synth.odb",
            "floorplan": "2_floorplan.odb",
            "place": "3_place.odb",
        }
        sdc_map = {
            "synth": "1_synth.sdc",
            "floorplan": "2_floorplan.sdc",
            "place": "3_place.sdc",
        }
        res_dir = flow_root / "results" / "nangate45" / "gcd" / variant
        res_dir.mkdir(parents=True, exist_ok=True)
        (res_dir / odb_map[target]).write_bytes(f"ODB:{variant}:{target}".encode("utf-8"))
        (res_dir / sdc_map[target]).write_text(f"# SDC {variant}\n", encoding="utf-8")
        return {"status": "ok", "returncode": 0, "duration_s": 0.25, "output_tail": "ok"}

    return _run


class TestSessionAndCheckpoints(unittest.TestCase):
    def test_stage_chaining_rollback_and_history_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            flow = tmp_path / "flow"
            sdir = tmp_path / "sess_01"
            backend = ORFSBackend(orfs_flow=flow, lock_path=tmp_path / "test.lock")
            session = FlowSession.create(sdir, session_id="s01", platform="nangate45", design="gcd", backend=backend)

            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_fake_stage_runner(flow)):
                res1, cp1 = session.run_stage(stage="synth")
                self.assertEqual(res1.status, "ok")
                self.assertEqual(cp1.checkpoint_id, "cp_001_synth")

                res2, cp2 = session.run_stage(stage="floorplan", params={"CORE_UTILIZATION": 60})
                self.assertEqual(res2.input_variant, cp1.variant)
                self.assertEqual(cp2.parent_checkpoint_id, cp1.checkpoint_id)

                # Roll back to synth without destroying cp2.
                br2 = session.rollback_to_checkpoint(cp1.checkpoint_id, reason="DPL-0033 at 60% util")
                self.assertEqual(br2.branch_id, "branch_002")
                self.assertEqual(session.mental_model.state["stages"]["floorplan"]["status"], "not_started")

                # New floorplan candidate on branch_002 creates cp_003_floorplan.
                res3, cp3 = session.run_stage(stage="floorplan", params={"CORE_UTILIZATION": 50})
                self.assertEqual(cp3.checkpoint_id, "cp_003_floorplan")
                self.assertEqual(cp3.branch_id, "branch_002")
                self.assertEqual(res3.input_variant, cp1.variant)
                self.assertNotEqual(cp2.odb_sha256, cp3.odb_sha256)

                # Old checkpoint cp2 still exists and passes integrity check.
                ok, errs = session.ledger.verify_checkpoint_integrity(cp2.checkpoint_id)
                self.assertTrue(ok, errs)
                self.assertEqual(len(session.ledger.list_checkpoints()), 3)

    def test_checkpoint_immutability_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            flow = tmp_path / "flow"
            backend = ORFSBackend(orfs_flow=flow, lock_path=tmp_path / "test.lock")
            session = FlowSession.create(tmp_path / "s02", session_id="s02", backend=backend)

            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_fake_stage_runner(flow)):
                _, cp1 = session.run_stage(stage="synth")
                with self.assertRaises(FileExistsError):
                    session.ledger.add_checkpoint(cp1)

                # Tamper with ODB on disk and confirm integrity check catches it.
                Path(cp1.odb_path).write_bytes(b"TAMPERED")
                ok, errs = session.ledger.verify_checkpoint_integrity(cp1.checkpoint_id)
                self.assertFalse(ok)
                self.assertTrue(any("ODB hash mismatch" in e for e in errs))

    def test_session_restart_restores_mental_model_and_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            flow = tmp_path / "flow"
            sdir = tmp_path / "s03"
            backend = ORFSBackend(orfs_flow=flow, lock_path=tmp_path / "test.lock")
            s1 = FlowSession.create(sdir, session_id="s03", backend=backend)
            s1.mental_model.add_guideline("max_util_pct", 55, gtype="hard")
            s1.mental_model.add_hypothesis("route", "Floorplan too tight", ["DPL-0033"])

            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_fake_stage_runner(flow)):
                s1.run_stage(stage="synth")

            reloaded = FlowSession.load(sdir, backend=backend)
            ctx = reloaded.mental_model.build_planning_context()
            self.assertEqual(ctx["session_id"], "s03")
            self.assertEqual(reloaded.latest_checkpoint().checkpoint_id, "cp_001_synth")
            self.assertEqual(len(ctx["active_guidelines"]), 2)
            self.assertEqual(len(ctx["recent_hypotheses"]), 1)
            self.assertGreaterEqual(len(reloaded.mental_model.read_events()), 4)

    def test_missing_metric_never_becomes_zero(self) -> None:
        m = make_metric("worst_negative_slack", None, unit="ns", fidelity="detailed_route")
        self.assertIsNone(m["value"])
        self.assertEqual(m["status"], "not_reported")
        with self.assertRaises(ValueError):
            make_metric("wns", None, status="measured")

    def test_stage_requires_parent_checkpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            backend = ORFSBackend(orfs_flow=tmp_path / "flow", lock_path=tmp_path / "test.lock")
            session = FlowSession.create(tmp_path / "s04", session_id="s04", backend=backend)
            with self.assertRaises(RuntimeError):
                session.run_stage(stage="floorplan")


    def test_rerun_same_stage_creates_two_distinct_attempts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp) / "flow"
            backend = ORFSBackend(orfs_flow=flow, lock_path=Path(tmp) / "test.lock")
            session = FlowSession.create(Path(tmp) / "s05", session_id="s05", backend=backend)
            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_fake_stage_runner(flow)):
                _, cp1 = session.run_stage(stage="synth")
                res_a, cp_a = session.run_stage(stage="floorplan", params={"CORE_UTILIZATION": 60})
                res_b, cp_b = session.run_stage(stage="floorplan", params={"CORE_UTILIZATION": 55})
                self.assertEqual(res_a.status, "ok")
                self.assertEqual(res_b.status, "ok")
                self.assertNotEqual(res_a.variant, res_b.variant)
                self.assertEqual(cp_a.verification_status, "unverified")
                upgraded = session.ledger.set_verification_status(cp_b.checkpoint_id, "passed")
                self.assertEqual(upgraded.verification_status, "passed")

    def test_budget_exhaustion_emits_event_and_oscillation_persists(self) -> None:
        from pdagent.correction import OscillationDetector
        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp) / "flow"
            backend = ORFSBackend(orfs_flow=flow, lock_path=Path(tmp) / "test.lock")
            session = FlowSession.create(Path(tmp) / "s06", session_id="s06", backend=backend)
            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=_fake_stage_runner(flow)):
                res1, _ = session.run_stage(stage="synth")
                session.mental_model.state["execution_budget"]["total_attempts_used"] = 10
                res_stop, cp_stop = session.run_stage(stage="floorplan")
                self.assertEqual(res_stop.status, "budget_exhausted")
                self.assertIsNone(cp_stop)
                events = session.mental_model.read_events()
                self.assertTrue(any(e["event"] == "budget_exhausted" for e in events))
                det = OscillationDetector.from_events(events)
                self.assertTrue(det.is_duplicate_or_oscillating(OscillationDetector.fingerprint(None, "synth", res1.config_fingerprint)))

if __name__ == "__main__":
    unittest.main()
