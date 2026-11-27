import json
import tempfile
import unittest
from pathlib import Path

from pdagent.metrics import collect_run_metrics, load_json_metrics


class TestMetrics(unittest.TestCase):
    def test_missing_values_stay_none_never_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "partial.json"
            p.write_text(json.dumps({"finish__flow__errors__count": 0, "finish__power__total": "N/A"}))
            m = load_json_metrics(p)
            self.assertEqual(m["flow_errors"], 0)
            self.assertIsNone(m["worst_slack_ns"])
            self.assertIsNone(m["power_total_w"])
            self.assertIsNone(m["timing_passed"])

    def test_smoke_01_live_metrics(self) -> None:
        m = collect_run_metrics("nangate45", "gcd", "smoke_01", include_sta=True)
        print("\nCanonical smoke_01 metrics:\n" + json.dumps(m, indent=2))
        self.assertIsNotNone(m["worst_slack_ns"])
        self.assertIsNotNone(m["sta_worst_slack_ns"])
        self.assertIsNotNone(m["worst_path_slack_ns"])
        self.assertGreater(m["webp_count"], 0)


if __name__ == "__main__":
    unittest.main()
