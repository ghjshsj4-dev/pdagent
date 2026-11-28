import unittest

from pdagent.diagnostics import analyze_sta_checks_payload, estimate_target_period


class TestDiagnostics(unittest.TestCase):
    def test_path_classification_and_cell_net_split(self) -> None:
        sample = {
            "checks": [
                {
                    "slack": -1.2e-10,
                    "data_arrival_time": 4.0e-10,
                    "required_time": 2.8e-10,
                    "target_clock": "vclk_core_clock",
                    "points": [
                        {"instance": "_ff0_", "pin": "_ff0_/Q", "arrival": 1.0e-10, "slew": 1.0e-11, "x": 1e-5, "y": 1e-5},
                        {"instance": "_u1_", "pin": "_u1_/A", "arrival": 1.5e-10, "slew": 1.2e-11, "x": 2e-5, "y": 1e-5},
                        {"instance": "_u1_", "pin": "_u1_/Z", "arrival": 3.5e-10, "slew": 2.0e-11, "x": 2e-5, "y": 1e-5},
                        {"instance": "", "pin": "resp_msg[0]", "arrival": 4.0e-10, "slew": 1.5e-11, "x": 3e-5, "y": 1e-5},
                    ],
                }
            ]
        }
        res = analyze_sta_checks_payload(sample)
        self.assertEqual(res["path_group_mix"]["reg2out"], 1)
        p = res["top_paths"][0]
        self.assertEqual(p["path_class"], "reg2out")
        self.assertAlmostEqual(p["cell_delay_ns"], 0.2, places=4)
        self.assertAlmostEqual(p["net_delay_ns"], 0.1, places=4)
        self.assertEqual(estimate_target_period(0.25, -0.16, "reg2out", 0.20), 0.45)
        self.assertEqual(estimate_target_period(0.25, -0.16, "reg2reg", 0.20), 0.41)


if __name__ == "__main__":
    unittest.main()
