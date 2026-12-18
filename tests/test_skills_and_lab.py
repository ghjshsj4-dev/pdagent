import tempfile
import unittest
from pathlib import Path

from labs.aes_timing_closure.run_lab import run_reference_lab
from pdagent.skills import list_skills, load_skill_instructions, run_skill_script


class TestSkillsAndAesLab(unittest.TestCase):
    def test_level1_and_level2_skill_discovery(self) -> None:
        skills = list_skills()
        names = [s.name for s in skills]
        for s in ["diagnose-timing", "flow-reviewer", "log-debugger", "setup-eco"]: self.assertIn(s, names)
        self.assertTrue(all(s.has_script for s in skills if not s.name.startswith(("stage-", "err-"))))

        body = load_skill_instructions("diagnose-timing")
        self.assertIn("Diagnose Timing Skill", body)
        with self.assertRaises(KeyError):
            load_skill_instructions("nonexistent-skill")

    def test_level3_deterministic_skill_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            dt = run_skill_script(
                "diagnose-timing",
                {"metrics": {"worst_slack_ns": -0.05, "hold_slack_ns": 0.03, "drv_total": 0},
                 "digest": {"diagnosis_tags": ["cell_delay_dominated"]}},
                state_dir=state,
            )
            self.assertEqual(dt["status"], "critical")
            self.assertTrue(any("ABC_AREA=0" in r for r in dt["recommendations"]))

            ld = run_skill_script(
                "log-debugger",
                {"log_text": "[WARNING GRT-0001] Congested\n[ERROR DRT-0100] Failed"},
                state_dir=state,
            )
            self.assertEqual(ld["counts"], {"error": 1, "critical": 0, "warning": 1})

            fr = run_skill_script(
                "flow-reviewer",
                {"design": "aes", "metrics": {"worst_slack_ns": 0.02, "hold_slack_ns": 0.04,
                                              "drv_total": 0, "drc_errors": 0, "flow_errors": 0}},
                state_dir=state,
            )
            self.assertTrue(fr["verification"]["signals"]["valid"])

            eco = run_skill_script(
                "setup-eco", {"run_id": "smoke_01", "approve": False, "state_dir": str(state)}, state_dir=state
            )
            self.assertTrue(eco["allowed"])
            self.assertFalse(eco["approved"])
            self.assertEqual(eco["fidelity"], "global_route_eco")
            self.assertEqual(eco["output"]["status"], "rejected_by_user")

    def test_aes_reference_lab_end_to_end(self) -> None:
        out = run_reference_lab()
        self.assertEqual(out["profile_id"], "aes_nangate45")
        self.assertTrue(out["has_floorplan_def"])
        self.assertEqual(out["lineage"], ["aes_base", "aes_relax", "aes_tuned"])
        self.assertEqual(out["pareto_frontier"], ["aes_tuned", "aes_relax"])
        self.assertIn("aes_base", out["pareto_excluded"])


if __name__ == "__main__":
    unittest.main()
