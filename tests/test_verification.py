import dataclasses
import tempfile
import unittest
from pathlib import Path

from pdagent.verification import (
    compute_pareto_frontier,
    create_manifest,
    evaluate_hard_gates,
    get_lineage,
    load_manifest,
    save_manifest,
    verify_manifest,
)


def _rec(
    run_id: str,
    *,
    fmax: float | None = 1200.0,
    power: float | None = 0.04,
    area: float | None = 1000.0,
    ws: float = 0.02,
    hs: float = 0.05,
    drv: int = 0,
    drc: int = 0,
    fidelity: str = "detailed_route",
) -> dict:
    return {
        "run_id": run_id,
        "status": "ok",
        "fidelity": fidelity,
        "metrics": {
            "worst_slack_ns": ws,
            "hold_slack_ns": hs,
            "drv_total": drv,
            "drc_errors": drc,
            "flow_errors": 0,
            "fmax_mhz": fmax,
            "power_total_w": power,
            "core_area_um2": area,
        },
    }


class TestVerification(unittest.TestCase):
    def test_manifest_immutability_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "runs"
            sdc = Path(tmp) / "constraint.sdc"
            sdc.write_text("set clk_period 0.82\n", encoding="utf-8")

            m = create_manifest(
                "run_01", "nangate45", "aes", {"clock_period_ns": 0.82}, input_file_paths={"sdc": sdc}
            )
            self.assertTrue(verify_manifest(m))
            self.assertIsNotNone(m.input_files["sdc"])
            save_manifest(m, state_dir=state)

            loaded = load_manifest("run_01", state_dir=state)
            self.assertEqual(loaded.experiment_id, m.experiment_id)
            self.assertTrue(verify_manifest(loaded))

            tampered = dataclasses.replace(loaded, design="gcd")
            self.assertFalse(verify_manifest(tampered))

            with self.assertRaises(FileExistsError):
                save_manifest(m, state_dir=state)

    def test_parent_child_lineage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            save_manifest(create_manifest("base", "nangate45", "aes", {"p": 1}), state_dir=state)
            save_manifest(
                create_manifest("sweep_1", "nangate45", "aes", {"p": 2}, parent_run_id="base"),
                state_dir=state,
            )
            save_manifest(
                create_manifest(
                    "eco_1", "nangate45", "aes", {"p": 3}, parent_run_id="sweep_1", fidelity="global_route_eco"
                ),
                state_dir=state,
            )
            self.assertEqual(get_lineage("eco_1", state_dir=state), ["base", "sweep_1", "eco_1"])

    def test_hard_gates_reject_violations_and_invalid_fidelity(self) -> None:
        g_ok = evaluate_hard_gates("ok", _rec("a")["metrics"])
        self.assertTrue(g_ok.passed)
        g_bad = evaluate_hard_gates("ok", _rec("b", ws=-0.01, drc=2)["metrics"])
        self.assertFalse(g_bad.passed)
        self.assertTrue(any("setup_violation" in r for r in g_bad.reasons))
        self.assertTrue(any("drc_violations" in r for r in g_bad.reasons))
        with self.assertRaises(ValueError):
            evaluate_hard_gates("ok", _rec("a")["metrics"], fidelity="magic_guess")

    def test_pareto_frontier_dominance_and_exclusions(self) -> None:
        records = [
            _rec("fast", fmax=1300, power=0.06, area=1050),
            _rec("lowpwr", fmax=1100, power=0.03, area=950),
            _rec("dominated", fmax=1050, power=0.05, area=1020),
            _rec("invalid_setup", fmax=1600, power=0.02, area=900, ws=-0.05),
            _rec("missing_pwr", fmax=1500, power=None, area=900),
            _rec("eco_est", fmax=1500, power=0.02, area=900, fidelity="global_route_eco"),
        ]
        rep = compute_pareto_frontier(records, fidelity="detailed_route")
        self.assertEqual(rep.frontier, ("fast", "lowpwr"))
        self.assertIn("dominated", rep.dominated)
        self.assertIn("lowpwr", rep.dominated["dominated"])
        self.assertIn("failed_hard_gates", rep.excluded["invalid_setup"])
        self.assertIn("missing_objectives", rep.excluded["missing_pwr"])
        self.assertIn("fidelity_mismatch", rep.excluded["eco_est"])


if __name__ == "__main__":
    unittest.main()
