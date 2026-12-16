import tempfile
import unittest
from pathlib import Path

from pdagent.policy import PolicyEngine, SearchState


class TestPolicy(unittest.TestCase):
    def test_tiers_dedupe_bracket_revert_and_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            engine = PolicyEngine(auto_approve_w1=False, state_dir=state_dir)
            st = SearchState(fail_period_ns=0.25, pass_period_ns=0.70, max_runs=2)

            self.assertEqual(engine.check("list_runs", {}, st).decision, "ALLOW")
            self.assertEqual(engine.check("generate_sdc", {}, st).decision, "DENY")
            self.assertEqual(engine.check("run_flow", {"clock_period_ns": 0.45}, st).decision, "NEEDS_APPROVAL")

            # Record run 1 (passing default config, T* = 0.43)
            st.record_run("r1", 0.45, {"abc_area": 1}, valid=True, worst_slack_ns=0.02, t_star_ns=0.43)

            # Dedupe rejects exact repeat
            d_dup = engine.check("run_flow", {"clock_period_ns": 0.45, "abc_area": 1}, st)
            self.assertEqual(d_dup.decision, "DENY")
            self.assertEqual(d_dup.cached_run_id, "r1")

            # Out-of-bracket period (> 0.45 for default knobs) is denied
            d_oob = engine.check("run_flow", {"clock_period_ns": 0.60, "abc_area": 1}, st)
            self.assertEqual(d_oob.decision, "DENY")

            # Regression with abc_area=0 (T* = 0.57 >> 0.43) triggers revert & bad_knobs block
            rec2 = st.record_run("r2", 0.45, {"abc_area": 0}, valid=False, worst_slack_ns=-0.10, t_star_ns=0.57)
            self.assertTrue(rec2["reverted"])
            self.assertEqual(st.best_knobs["abc_area"], 1)

            # Budget exhausted (2/2) denies any further run
            d_bud = engine.check("run_flow", {"clock_period_ns": 0.40, "abc_area": 1}, st)
            self.assertEqual(d_bud.decision, "DENY")



    def test_non_timing_failure_and_eco_budget(self) -> None:
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            pol = PolicyEngine(auto_approve_w1=True, state_dir=Path(tmp))
            st = SearchState(fail_period_ns=0.25, pass_period_ns=0.70, max_runs=2)
            knobs = {"core_utilization": 55, "place_density_lb_addon": 0.20, "abc_area": 1}
            # Non-timing failure (e.g. crash/DRV with slack None) must NOT poison lo
            st.record_run("r1", 0.55, knobs, valid=False, worst_slack_ns=None, t_star_ns=None)
            self.assertEqual(st.get_bracket(knobs)[0], 0.25)
            # Passing at 0.42 then noisy timing fail at 0.43 must NOT invert lo >= hi
            st.record_run("r2", 0.42, knobs, valid=True, worst_slack_ns=0.005, t_star_ns=0.415)
            lo, hi = st.get_bracket(knobs)
            self.assertLess(lo, hi)
            # Budget exhausted (2/2) must also deny run_setup_eco
            d_eco = pol.check("run_setup_eco", {"run_id": "r2"}, search_state=st)
            self.assertEqual(d_eco.decision, "DENY")

if __name__ == "__main__":
    unittest.main()
