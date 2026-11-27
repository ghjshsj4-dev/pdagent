import json
import tempfile
import unittest
from pathlib import Path

from pdagent.optimize import run_agent_optimization, run_bisection


class TestOptimize(unittest.TestCase):
    def test_bisection_and_agent_same_bracket_scoring(self) -> None:
        counter = {"n": 0}

        def fake_flow(clock_period_ns: float, abc_area: int = 1, **_kwargs):
            counter["n"] += 1
            # Simulate gcd boundary: 0.42 ns with abc_area=1, 0.39 ns with abc_area=0
            threshold = 0.39 if abc_area == 0 else 0.42
            slack = round(clock_period_ns - threshold, 4)
            return {
                "run_id": f"sim_{counter['n']:02d}",
                "params": {"abc_area": abc_area},
                "metrics": {"worst_slack_ns": slack, "timing_passed": slack >= 0.0},
            }

        proposals = [
            {"clock_period_ns": 0.45, "abc_area": 0},
            {"clock_period_ns": 0.40, "abc_area": 0},
            {"clock_period_ns": 0.38, "abc_area": 0},
            {"clock_period_ns": 0.395, "abc_area": 0},
            {"clock_period_ns": 0.391, "abc_area": 0},
        ]
        p_idx = {"i": 0}

        def fake_llm(_msgs, _tools):
            args = proposals[p_idx["i"]]
            p_idx["i"] += 1
            return {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {"id": f"tc_{p_idx['i']}", "type": "function", "function": {"name": "run_flow", "arguments": json.dumps(args)}}
                ],
            }

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            b = run_bisection(0.25, 0.70, budget=5, state_dir=state_dir, flow_fn=fake_flow)
            a = run_agent_optimization(
                0.25, 0.70, budget=5, state_dir=state_dir, auto_approve=True, flow_fn=fake_flow, llm_fn=fake_llm
            )
            print("\nBisection score:", b["score"])
            print("Agent score:    ", a["score"])
            self.assertIsNotNone(b["score"]["best_passing_period_ns"])
            self.assertLessEqual(b["score"]["best_passing_period_ns"], 0.45)
            self.assertEqual(a["score"]["best_passing_period_ns"], 0.391)


if __name__ == "__main__":
    unittest.main()
