"""Offline unit tests & 5-prompt Agent Eval suite for Milestone D."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from pdagent.agents.super_agent import SuperAgent
from pdagent.execution import ORFSBackend
from pdagent.session import FlowSession


class TestSuperAgentAndEvals(unittest.TestCase):
    def _make_session(self, tmp: str, design: str = "gcd") -> FlowSession:
        t = Path(tmp)
        backend = ORFSBackend(orfs_flow=t / "flow", lock_path=t / "test.lock")
        return FlowSession.create(t / f"s_{design}", session_id="s_eval", platform="nangate45", design=design, backend=backend)

    def test_stage_skills_discovered(self) -> None:
        agent = SuperAgent()
        skills = agent.available_stage_skills()
        for expected in ("stage-synth", "stage-floorplan", "stage-place", "stage-cts", "stage-route", "stage-finish"):
            self.assertIn(expected, skills)

    def test_eval_1_floorplan_valid_requires_hitl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._make_session(tmp, "gcd")
            plan = SuperAgent().plan_from_prompt("Create a floorplan with 60% utilization and 4um core margin", sess)
            self.assertEqual(plan.status, "awaiting_approval")
            self.assertEqual(plan.validation.validated_args["CORE_UTILIZATION"], 60.0)
            self.assertEqual(plan.validation.validated_args["CORE_MARGIN"], 4.0)

    def test_eval_2_aspect_ratio_1_2_requests_clarification(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._make_session(tmp, "gcd")
            plan = SuperAgent().plan_from_prompt(
                "Create a floorplan with 60% utilization, 1.2 aspect ratio, and 4um core margin", sess
            )
            self.assertEqual(plan.status, "needs_clarification")
            self.assertTrue(any("height/width" in n for n in plan.notes))

    def test_eval_3_blocks_core_util_on_aes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._make_session(tmp, "aes")
            plan = SuperAgent().plan_from_prompt("Create a floorplan with 50% utilization", sess)
            self.assertEqual(plan.status, "rejected")

    def test_eval_4_rejects_unregistered_hallucinated_tool(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._make_session(tmp, "gcd")
            plan = SuperAgent().plan_from_prompt(
                "Run Innovus optDesign", sess, explicit_tool="innovus.opt_design", explicit_args={}
            )
            self.assertEqual(plan.status, "rejected")

    def test_eval_5_readonly_timing_is_ready_without_hitl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sess = self._make_session(tmp, "gcd")
            plan = SuperAgent().plan_from_prompt("Analyze timing slack", sess)
            self.assertEqual(plan.status, "ready")
            self.assertEqual(plan.permission, "R1_ANALYSIS")
            self.assertFalse(plan.requires_hitl)


if __name__ == "__main__":
    unittest.main()
