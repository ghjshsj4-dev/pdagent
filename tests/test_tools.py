import tempfile
import unittest
from pathlib import Path

from pdagent.tools import TOOL_SCHEMAS, dispatch_tool


class TestTools(unittest.TestCase):
    def test_six_tools_and_range_checks(self) -> None:
        self.assertEqual(len(TOOL_SCHEMAS), 6)
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)

            # Valid tool calls
            rag = dispatch_tool("search_knowledge", {"query": "CORE_UTILIZATION", "top_k": 2}, state_dir=state_dir)
            self.assertEqual(len(rag["hits"]), 2)

            sdc = dispatch_tool("generate_sdc", {"run_id": "test_01", "clock_period_ns": 0.50}, state_dir=state_dir)
            self.assertTrue(Path(sdc["sdc_file"]).exists())
            self.assertIn("set clk_period 0.5000", Path(sdc["sdc_file"]).read_text())

            m = dispatch_tool("get_run_metrics", {"run_id": "smoke_01"}, state_dir=state_dir)
            self.assertIsNotNone(m["metrics"]["worst_slack_ns"])

            # Strict range rejections
            with self.assertRaises(ValueError):
                dispatch_tool("generate_sdc", {"run_id": "bad_01", "clock_period_ns": 0.01}, state_dir=state_dir)
            with self.assertRaises(ValueError):
                dispatch_tool("run_flow", {"clock_period_ns": 0.5, "core_utilization": 99}, state_dir=state_dir)
            with self.assertRaises(ValueError):
                dispatch_tool("run_flow", {"clock_period_ns": 0.5, "abc_area": 5}, state_dir=state_dir)


if __name__ == "__main__":
    unittest.main()
