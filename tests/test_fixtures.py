import unittest
from pathlib import Path

from pdagent.metrics import load_json_metrics


class TestFixtures(unittest.TestCase):
    def test_larger_design_report_fixture(self) -> None:
        m = load_json_metrics(Path("fixtures/ibex_sky130hd_report.json"))
        self.assertEqual(m["worst_slack_ns"], -1.425)
        self.assertEqual(m["fmax_mhz"], 87.5)
        self.assertFalse(m["timing_passed"])
        self.assertEqual(m["flow_errors"], 0)


if __name__ == "__main__":
    unittest.main()
