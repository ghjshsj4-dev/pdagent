import json
import tempfile
import unittest
from pathlib import Path

from pdagent.optimize import run_agent_optimization, run_bisection, run_secant


class TestOptimize(unittest.TestCase):
    def test_bisection_vs_secant_vs_agent_with_realistic_gcd_surrogate(self) -> None:
        counter = {"n": 0}

        def fake_flow(clock_period_ns: float, abc_area: int = 1, core_utilization: int = 55, **_kwargs):
            counter["n"] += 1
            # Realistic gcd physics: abc_area=0 HURTS (0.585 ns); lower util helps slightly (0.420 ns)
            if abc_area == 0:
                threshold = 0.585
            elif core_utilization <= 45:
                threshold = 0.420
            else:
                threshold = 0.435
            slack = round((clock_period_ns - threshold) * 0.8, 4)
            return {
                "run_id": f"sim_{counter['n']:02d}",
                "valid": slack >= 0.0,
                "params": {"abc_area": abc_area, "core_utilization": core_utilization},
                "metrics": {"worst_slack_ns": slack, "hold_slack_ns": 0.05, "drv_total": 0, "flow_errors": 0},
            }

        def fake_digest(rec, clk):
            ws = rec["metrics"]["worst_slack_ns"]
            return {
                "run_id": rec["run_id"],
                "summary": {"worst_slack_ns": ws, "estimated_t_star_ns": round(clk - ws / 0.8, 4)},
                "diagnosis_tags": ["io_bound_reg2out", "high_utilization"],
            }

        # Agent tries abc_area=0 once (regression -> reverted!), then lowers utilization to 45 and converges
        proposals = [
            {"hypothesis": "Probe midpoint", "evidence": ["bracket"], "clock_period_ns": 0.475, "abc_area": 1, "core_utilization": 55, "predicted_wns_ns": 0.02, "revert_if": "wns<0"},
            {"hypothesis": "Test abc_area=0", "evidence": ["sim_11"], "clock_period_ns": 0.440, "abc_area": 0, "core_utilization": 55, "predicted_wns_ns": 0.01, "revert_if": "t_star worsens"},
            {"hypothesis": "Revert abc_area=1, lower util to 45", "evidence": ["high_utilization"], "clock_period_ns": 0.435, "abc_area": 1, "core_utilization": 45, "predicted_wns_ns": 0.01, "revert_if": "t_star worsens"},
            {"hypothesis": "Tighten clock on util=45", "evidence": ["sim_13"], "clock_period_ns": 0.424, "abc_area": 1, "core_utilization": 45, "predicted_wns_ns": 0.003, "revert_if": "wns<0"},
            {"hypothesis": "Final tighten", "evidence": ["sim_14"], "clock_period_ns": 0.421, "abc_area": 1, "core_utilization": 45, "predicted_wns_ns": 0.001, "revert_if": "wns<0"},
        ]
        p_idx = {"i": 0}

        def fake_llm(_msgs, _tools):
            args = proposals[p_idx["i"]]
            p_idx["i"] += 1
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": f"tc_{p_idx['i']}", "type": "function", "function": {"name": "propose_experiment", "arguments": json.dumps(args)}}
                ],
            }

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            b1 = run_bisection(0.25, 0.70, budget=5, state_dir=state_dir, flow_fn=fake_flow)
            b2 = run_secant(0.25, 0.70, budget=5, state_dir=state_dir, flow_fn=fake_flow, digest_fn=fake_digest)
            b3 = run_agent_optimization(
                0.25, 0.70, budget=5, state_dir=state_dir, auto_approve=True,
                flow_fn=fake_flow, digest_fn=fake_digest, llm_fn=fake_llm,
            )
            print("\nB1 Bisection:", b1["score"])
            print("B2 Secant:   ", b2["score"])
            print("B3 Agent:    ", b3["score"])
            self.assertLessEqual(b2["score"]["best_passing_period_ns"], b1["score"]["best_passing_period_ns"])
            self.assertTrue(b3["history"][1]["reverted"])
            self.assertEqual(b3["score"]["best_passing_period_ns"], 0.421)


if __name__ == "__main__":
    unittest.main()
