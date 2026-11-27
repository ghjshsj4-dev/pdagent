import tempfile
import unittest
from pathlib import Path

from pdagent.mcp_inspector import inspect_run


class TestMCPInspector(unittest.TestCase):
    def test_blocks_unallowlisted_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                inspect_run("smoke_01", queries=["exec rm -rf /"], state_dir=Path(tmp))

    def test_live_inspect_smoke_01(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = inspect_run(
                "smoke_01",
                queries=["worst_slack_max", "tns", "design_area"],
                state_dir=Path(tmp),
            )
            print("\nMCP Inspector output:", res["queries"])
            self.assertIsNotNone(res["queries"]["worst_slack_max"])
            self.assertGreater(len(res["webp_reports"]), 0)
            self.assertTrue(all(img["valid_webp"] for img in res["webp_reports"]))


if __name__ == "__main__":
    unittest.main()
