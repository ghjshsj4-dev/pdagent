import tempfile
import unittest
from pathlib import Path

from pdagent.metrics import evaluate_validity
from pdagent.runner import openroad_lock
from pdagent.state import save_run_context
from pdagent.tools import TOOL_SCHEMAS, dispatch_tool


class TestTools(unittest.TestCase):
    def test_offline_tools_and_strict_type_checks(self) -> None:
        self.assertEqual(len(TOOL_SCHEMAS), 5)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            save_run_context(
                "fixture_01",
                {"status": "ok", "valid": False, "metrics": {"worst_slack_ns": -0.17, "fmax_mhz": 2200.0}},
                state_dir=state_dir,
            )

            rag = dispatch_tool("search_knowledge", {"query": "CORE_UTILIZATION", "top_k": 2}, state_dir=state_dir)
            self.assertEqual(len(rag["hits"]), 2)

            m = dispatch_tool("get_run_metrics", {"run_id": "fixture_01"}, state_dir=state_dir)
            self.assertEqual(m["metrics"]["worst_slack_ns"], -0.17)

            with self.assertRaises(ValueError):
                dispatch_tool("run_flow", {"clock_period_ns": True}, state_dir=state_dir)
            with self.assertRaises(ValueError):
                dispatch_tool("run_flow", {"clock_period_ns": 0.5, "core_utilization": 55.7}, state_dir=state_dir)
            with self.assertRaises(ValueError):
                dispatch_tool("generate_sdc", {"run_id": "x", "clock_period_ns": 0.5}, state_dir=state_dir)

    def test_strict_validity_predicate_and_global_lock(self) -> None:
        bad_hold = evaluate_validity("ok", {"worst_slack_ns": 0.05, "hold_slack_ns": -0.01, "drv_total": 0, "flow_errors": 0})
        self.assertFalse(bad_hold["valid"])
        bad_drv = evaluate_validity("ok", {"worst_slack_ns": 0.05, "hold_slack_ns": 0.05, "drv_total": 3, "flow_errors": 0})
        self.assertFalse(bad_drv["valid"])
        good = evaluate_validity("ok", {"worst_slack_ns": 0.05, "hold_slack_ns": 0.05, "drv_total": 0, "flow_errors": 0})
        self.assertTrue(good["valid"])

        with openroad_lock():
            with self.assertRaises(RuntimeError):
                with openroad_lock():
                    pass


if __name__ == "__main__":
    unittest.main()
