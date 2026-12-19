"""Offline tests for P2: typed contracts, AutonomyEnvelope, and Planner."""
from __future__ import annotations

import unittest

from pdagent.v1.contracts import AutonomyEnvelope, ChangeSet
from pdagent.v1.planner import Planner


class TestContractsAndPlannerP2(unittest.TestCase):
    def test_planner_full_flow_gcd_extracts_knobs_and_ui_labels(self) -> None:
        plan = Planner(use_llm=False).plan("Run synthesis to post-route signoff for gcd targeting 55% utilization and clean timing")
        self.assertEqual(plan.stages, ["synth", "floorplan", "place", "cts", "route", "finish"])
        self.assertEqual(plan.knobs["CORE_UTILIZATION"], 55.0)
        self.assertEqual(plan.to_dict()["stage_labels"][-1], "Signoff")

    def test_planner_blocks_core_util_on_aes_floorplan_def(self) -> None:
        plan = Planner(use_llm=False).plan("Run floorplan at 60% utilization", design="aes", platform="nangate45")
        self.assertNotIn("CORE_UTILIZATION", plan.knobs)

    def test_autonomy_envelope_guided_vs_supervised_and_always_ask(self) -> None:
        guided = AutonomyEnvelope.for_mode("guided")
        ok_retry, _ = guided.is_inside(ChangeSet("c1", "retry", "floorplan", "cp_001", {"CORE_UTILIZATION": 50.0}))
        self.assertTrue(ok_retry)
        ok_oob, _ = guided.is_inside(ChangeSet("c2", "retry", "floorplan", "cp_001", {"CORE_UTILIZATION": 20.0}))
        self.assertFalse(ok_oob)
        ok_rb, _ = guided.is_inside(ChangeSet("c3", "rollback", "floorplan", "cp_001", {"CORE_UTILIZATION": 50.0}))
        self.assertFalse(ok_rb)
        auto = AutonomyEnvelope.for_mode("autonomous")
        ok_rb_auto, _ = auto.is_inside(ChangeSet("c4", "rollback", "floorplan", "cp_001", {"CORE_UTILIZATION": 50.0}))
        self.assertTrue(ok_rb_auto)
        ok_sdc, _ = auto.is_inside(ChangeSet("c5", "sdc_patch", "synth", None, {}))
        self.assertFalse(ok_sdc)


    def test_conductor_scenario_1_and_scenario_2_rollback(self) -> None:
        import json, tempfile
        from pathlib import Path
        from unittest.mock import patch
        from pdagent.execution import ORFSBackend
        from pdagent.server import EventBus
        from pdagent.session import FlowSession
        from pdagent.v1.conductor import Conductor

        fail_once = {"route": True}
        def fake_runner(flow_root: Path):
            def _run(cmd, cwd, env, timeout_s):
                variant = next(a.split("=", 1)[1] for a in cmd if a.startswith("FLOW_VARIANT="))
                target = cmd[-1].replace("do-", "")
                if target == "route" and fail_once["route"]:
                    fail_once["route"] = False
                    return {"status": "failed", "returncode": 2, "duration_s": 0.1, "output_tail": "[ERROR DPL-0033] detailed placement checks failed"}
                odb_map = {"synth": "1_synth.odb", "floorplan": "2_floorplan.odb", "place": "3_place.odb", "cts": "4_cts.odb", "route": "5_route.odb", "finish": "6_final.odb"}
                rdir = flow_root / "results" / "nangate45" / "gcd" / variant
                rdir.mkdir(parents=True, exist_ok=True)
                (rdir / odb_map[target]).write_bytes(f"ODB:{variant}:{target}".encode())
                if target == "finish":
                    ldir = flow_root / "logs" / "nangate45" / "gcd" / variant
                    ldir.mkdir(parents=True, exist_ok=True)
                    (ldir / "6_report.json").write_text(json.dumps({
                        "finish__timing__setup__ws": 0.05,
                        "finish__timing__hold__ws": 0.02,
                        "detailedroute__route__drc_errors": 0,
                        "finish__timing__drv__max_slew": 0,
                        "finish__timing__drv__max_cap": 0,
                        "finish__timing__drv__max_fanout": 0,
                        "finish__power__total": 0.003,
                    }))
                return {"status": "ok", "returncode": 0, "duration_s": 0.1, "output_tail": "ok"}
            return _run

        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp) / "flow"
            sess = FlowSession.create(Path(tmp) / "s_cond", session_id="s_cond", backend=ORFSBackend(orfs_flow=flow, lock_path=Path(tmp) / "l.lock"))
            cond = Conductor(bus=EventBus())
            with patch("pdagent.execution.orfs_backend._load_orfs_env", return_value={}), \
                 patch("pdagent.execution.orfs_backend.run_process_with_killpg", side_effect=fake_runner(flow)):
                plan = cond.propose_plan(sess, "Run full flow to signoff at 60% utilization", mode="guided")
                out1 = cond.execute_plan(sess, plan.plan_id)
                self.assertEqual(out1["status"], "awaiting_approval")
                out2 = cond.approve_change(sess, out1["change_id"])
                self.assertEqual(out2["status"], "completed")
                self.assertEqual(sess.active_branch_id, "branch_002")
                final_cp = sess.latest_checkpoint("finish")
                self.assertEqual(final_cp.verification_status, "passed")

if __name__ == "__main__":
    unittest.main()
