import tempfile
import unittest
from pathlib import Path

from pdagent.agents import MultiAgentOrchestrator, Proposal
from pdagent.gateway import PolicyGateway
from pdagent.state import read_events


class TestGatewayAndOrchestrator(unittest.TestCase):
    def test_gateway_enforces_tiers_and_logs_decisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            gw = PolicyGateway(state_dir=state)

            w2 = gw.execute("generate_sdc", {"clock_period_ns": 0.5}, caller="test")
            self.assertFalse(w2.allowed)
            self.assertEqual(w2.output["status"], "denied_by_policy")

            unk = gw.execute("drop_database", {}, caller="test")
            self.assertFalse(unk.allowed)
            self.assertEqual(unk.decision.tier, "UNKNOWN")

            r0 = gw.execute("list_runs", {}, caller="test")
            self.assertTrue(r0.allowed)
            self.assertTrue(r0.approved)
            self.assertIn("runs", r0.output)

            w1_rej = gw.execute(
                "run_flow", {"clock_period_ns": 0.5}, caller="test", hitl_fn=lambda *_: False
            )
            self.assertTrue(w1_rej.allowed)
            self.assertFalse(w1_rej.approved)
            self.assertEqual(w1_rej.output["status"], "rejected_by_user")

            events = [e for e in read_events(state) if e["event_type"] == "gateway_decision"]
            self.assertEqual(len(events), 4)

    def test_orchestrator_blocks_hallucinated_core_util_on_aes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            orch = MultiAgentOrchestrator(state_dir=Path(tmp))
            bad_llm = lambda prof, f: Proposal(
                tool_name="run_flow",
                args={"design": "aes", "clock_period_ns": 0.85, "core_utilization": 55},
                rationale="Try changing CORE_UTILIZATION",
                source="hypothesis_llm",
            )
            rep = orch.run_cycle(
                design="aes",
                metrics={"worst_slack_ns": -0.05, "hold_slack_ns": 0.05, "drv_total": 0, "drc_errors": 0, "flow_errors": 0},
                hypothesis_fn=bad_llm,
                execute=True,
                auto_approve=True,
            )
            self.assertIsNotNone(rep.blocked_reason)
            self.assertIn("FLOORPLAN_DEF", rep.blocked_reason or "")
            self.assertIsNone(rep.execution)

    def test_orchestrator_halts_in_diagnosis_only_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sdc = Path(tmp) / "complex.sdc"
            sdc.write_text("set clk_period 0.82\nset_false_path -from [get_ports a]\n", encoding="utf-8")
            orch = MultiAgentOrchestrator(state_dir=Path(tmp))
            rep = orch.run_cycle(
                design="aes",
                metrics={"worst_slack_ns": -0.10, "hold_slack_ns": 0.05, "drv_total": 0, "drc_errors": 0, "flow_errors": 0},
                sdc_path=sdc,
                execute=True,
            )
            self.assertEqual(rep.mode, "diagnosis_only")
            self.assertIsNotNone(rep.blocked_reason)
            self.assertIsNone(rep.proposal)
            self.assertIsNone(rep.execution)

    def test_orchestrator_routes_execution_through_gateway_hitl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            orch = MultiAgentOrchestrator(state_dir=state)
            rep = orch.run_cycle(
                design="aes",
                metrics={"worst_slack_ns": -0.05, "hold_slack_ns": 0.05, "drv_total": 0, "drc_errors": 0, "flow_errors": 0},
                execute=True,
                hitl_fn=lambda *_: False,
            )
            self.assertEqual(set(rep.findings.keys()), {"design_auditor", "timing", "congestion", "power_area", "verification"})
            self.assertIsNotNone(rep.execution)
            self.assertFalse(rep.execution.approved)
            self.assertEqual(rep.execution.output["status"], "rejected_by_user")


if __name__ == "__main__":
    unittest.main()
