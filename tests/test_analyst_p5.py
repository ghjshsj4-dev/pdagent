"""Offline tests for P5: power/path parsers, Analyst recommendations, and Compare."""
from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.v1.analyst import Analyst, compare_checkpoints, parse_power_table, parse_slack_paths


class TestAnalystP5(unittest.TestCase):
    def test_parse_power_table_and_slack_paths(self) -> None:
        pwr = """
Group                  Internal  Switching    Leakage      Total
----------------------------------------------------------------
Sequential             1.20e-03   4.50e-04   5.00e-05   1.70e-03  42.5%
Combinational          9.00e-04   1.30e-03   1.00e-04   2.30e-03  57.5%
Total                  2.10e-03   1.75e-03   1.50e-04   4.00e-03 100.0%
"""
        rows = parse_power_table(pwr)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["group"], "Sequential")
        self.assertAlmostEqual(rows[-1]["total_w"], 0.004)

        chk = "Endpoint: reg_a/_D\n  -0.178 slack (VIOLATED)\nEndpoint: reg_b/_D\n   0.042 slack (MET)\n"
        paths = parse_slack_paths(chk)
        self.assertEqual(len(paths), 2)
        self.assertEqual(paths[0]["endpoint"], "reg_a/_D")
        self.assertEqual(paths[0]["status"], "VIOLATED")

    def test_analyst_honest_nangate45_single_vt_note(self) -> None:
        cp = CheckpointRecord("cp_006_finish", "finish", None, "branch_001", "a006", "nangate45", "gcd", "v1", None, "/tmp/x.odb", "abc", None, None, "fp", "detailed", False)
        out = Analyst().analyze(checkpoint=cp, query_fn=lambda c: "Endpoint: u1/D\n  -0.15 slack (VIOLATED)\n", orfs_flow=Path("/tmp"))
        self.assertTrue(any("single VT" in r for r in out["recommendations"]))

    def test_compare_checkpoints_deltas(self) -> None:
        import json
        with tempfile.TemporaryDirectory() as tmp:
            flow = Path(tmp)
            for v, wns in (("va", -0.20), ("vb", -0.05)):
                d = flow / "logs" / "nangate45" / "gcd" / v
                d.mkdir(parents=True, exist_ok=True)
                (d / "6_report.json").write_text(json.dumps({"finish__timing__setup__ws": wns, "finish__power__total": 0.004}))
            ca = CheckpointRecord("cp_a", "finish", None, "b1", "a1", "nangate45", "gcd", "va", None, "/tmp/a.odb", "h1", None, None, "f1", "d", False)
            cb = CheckpointRecord("cp_b", "finish", None, "b2", "a2", "nangate45", "gcd", "vb", None, "/tmp/b.odb", "h2", None, None, "f2", "d", False)
            comp = compare_checkpoints(ca, cb, flow)
            self.assertAlmostEqual(comp["rows"][0]["delta"], 0.15)


    def test_eco_wns_tns_parser(self) -> None:
        from pdagent.v1.eco_operator import _parse_wns_tns
        wns, tns = _parse_wns_tns("wns max -0.15\ntns max -6.31\n")
        self.assertAlmostEqual(wns, -0.15)
        self.assertAlmostEqual(tns, -6.31)

if __name__ == "__main__":
    unittest.main()
