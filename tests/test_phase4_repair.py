import unittest

from pdagent.benchmarks.surrogate import SurrogateEvaluator
from pdagent.contracts import HITLApproval, RepairKind, RepairProposal, StageName
from pdagent.design import resolve_profile
from pdagent.orchestrator import DiagnosisRepairEngine


class TestPhase4Repair(unittest.TestCase):
    def test_grt_0118_produces_two_repairs_on_gcd_and_one_on_aes(self) -> None:
        engine = DiagnosisRepairEngine()
        gcd = resolve_profile("gcd", "nangate45")
        aes = resolve_profile("aes", "nangate45")

        gcd_reps = engine.propose_repairs(
            gcd,
            failed_stage=StageName.ROUTE,
            current_params={"clock_period_ns": 0.50, "CORE_UTILIZATION": 65, "PLACE_DENSITY_LB_ADDON": 0.30},
            log_text="[ERROR GRT-0118] Routing congestion too high.",
        )
        self.assertEqual(len(gcd_reps), 2)
        self.assertIn("PLACE_DENSITY_LB_ADDON", gcd_reps[0].params_delta)
        self.assertIn("CORE_UTILIZATION", gcd_reps[1].params_delta)

        aes_reps = engine.propose_repairs(
            aes,
            failed_stage=StageName.ROUTE,
            current_params={"clock_period_ns": 0.90, "PLACE_DENSITY_LB_ADDON": 0.30},
            log_text="[ERROR GRT-0118] Routing congestion too high.",
        )
        self.assertEqual(len(aes_reps), 1)
        self.assertNotIn("CORE_UTILIZATION", aes_reps[0].proposed_params)

    def test_pdn_0006_and_mpl_0020_escalate_and_never_execute(self) -> None:
        engine = DiagnosisRepairEngine()
        gcd = resolve_profile("gcd", "nangate45")
        ev = SurrogateEvaluator(seed=42)

        for err_code in ("PDN-0006", "MPL-0020"):
            reps = engine.propose_repairs(
                gcd,
                failed_stage=StageName.FLOORPLAN,
                current_params={"clock_period_ns": 0.50, "CORE_UTILIZATION": 55},
                log_text=f"[ERROR {err_code}] Structural grid/macro failure.",
            )
            self.assertEqual(len(reps), 1)
            self.assertEqual(reps[0].kind, RepairKind.ESCALATE)
            outcome = engine.execute_verified_repair(gcd, reps[0], evaluator=ev)
            self.assertFalse(outcome.applied)
            self.assertEqual(outcome.blocked_by, "escalate")

    def test_hitl_denial_and_policy_guard_block_execution(self) -> None:
        engine = DiagnosisRepairEngine()
        aes = resolve_profile("aes", "nangate45")
        ev = SurrogateEvaluator(seed=42)

        # Policy rejection: manually crafted proposal trying CORE_UTILIZATION on aes
        bad_prop = RepairProposal(
            repair_id="rep_bad",
            design_id=aes.id,
            failed_stage=StageName.ROUTE,
            target_stage=StageName.FLOORPLAN,
            kind=RepairKind.UPSTREAM_ROLLBACK,
            failure_code="GRT-0118",
            category="routing_congestion",
            params_delta={"CORE_UTILIZATION": 45},
            proposed_params={"clock_period_ns": 0.90, "CORE_UTILIZATION": 45},
            requires_hitl=True,
        )
        out_pol = engine.execute_verified_repair(
            aes,
            bad_prop,
            evaluator=ev,
            hitl_fn=lambda p: HITLApproval(proposal_id=p.repair_id, approved=True),
        )
        self.assertFalse(out_pol.applied)
        self.assertEqual(out_pol.blocked_by, "policy")

        # HITL denial blocks valid upstream rollback
        reps = engine.propose_repairs(
            aes,
            failed_stage=StageName.ROUTE,
            current_params={"clock_period_ns": 0.90, "PLACE_DENSITY_LB_ADDON": 0.36},
            log_text="[ERROR GRT-0118] Routing congestion.",
        )
        out_hitl = engine.execute_verified_repair(
            aes,
            reps[0],
            evaluator=ev,
            hitl_fn=lambda p: HITLApproval(proposal_id=p.repair_id, approved=False, reason="Busy"),
        )
        self.assertFalse(out_hitl.applied)
        self.assertEqual(out_hitl.blocked_by, "hitl")

    def test_verified_repair_closes_drc_and_blocks_oscillation_and_rolls_back_on_fail(self) -> None:
        engine = DiagnosisRepairEngine(max_repairs=3)
        gcd = resolve_profile("gcd", "nangate45")
        ev = SurrogateEvaluator(seed=42)
        approve = lambda p: HITLApproval(proposal_id=p.repair_id, approved=True, approver="vinay")

        # Start from a DRC-violating high-density config with passing clock (0.60 ns)
        bad_params = {"clock_period_ns": 0.60, "CORE_UTILIZATION": 55, "PLACE_DENSITY_LB_ADDON": 0.40}
        bad_run = ev.evaluate(gcd, bad_params, strategy="pre_repair", trial_idx=1)
        self.assertFalse(bad_run["valid"])
        self.assertGreater(bad_run["metrics"]["drc_errors"], 0)

        # Diagnose & apply Option 1 (relax PLACE_DENSITY_LB_ADDON -> 0.32) -> should pass signoff!
        reps = engine.propose_repairs(
            gcd,
            failed_stage=StageName.ROUTE,
            current_params=bad_params,
            metrics=bad_run["metrics"],
            base_checkpoint_id="cp_002_floorplan",
        )
        out_ok = engine.execute_verified_repair(
            gcd,
            reps[0],
            evaluator=ev,
            hitl_fn=approve,
            rollback_checkpoint_id="cp_002_floorplan",
        )
        self.assertTrue(out_ok.applied)
        self.assertTrue(out_ok.verified)
        self.assertFalse(out_ok.rolled_back)

        # Re-submitting the exact same repair must be blocked by OscillationDetector
        out_dup = engine.execute_verified_repair(
            gcd,
            reps[0],
            evaluator=ev,
            hitl_fn=approve,
            rollback_checkpoint_id="cp_002_floorplan",
        )
        self.assertFalse(out_dup.applied)
        self.assertEqual(out_dup.blocked_by, "oscillation")

        # A repair that still fails timing (tight 0.25 ns clock) must automatically roll back
        tight_prop = RepairProposal(
            repair_id="rep_tight",
            design_id=gcd.id,
            failed_stage=StageName.ROUTE,
            target_stage=StageName.PLACE,
            kind=RepairKind.UPSTREAM_ROLLBACK,
            failure_code="GRT-0118",
            category="routing_congestion",
            params_delta={"PLACE_DENSITY_LB_ADDON": 0.25},
            proposed_params={"clock_period_ns": 0.25, "CORE_UTILIZATION": 55, "PLACE_DENSITY_LB_ADDON": 0.25},
            requires_hitl=True,
            base_checkpoint_id="cp_002_floorplan",
        )
        out_rb = engine.execute_verified_repair(
            gcd,
            tight_prop,
            evaluator=ev,
            hitl_fn=approve,
            rollback_checkpoint_id="cp_002_floorplan",
        )
        self.assertTrue(out_rb.applied)
        self.assertFalse(out_rb.verified)
        self.assertTrue(out_rb.rolled_back)
        self.assertEqual(out_rb.rollback_checkpoint_id, "cp_002_floorplan")


if __name__ == "__main__":
    unittest.main()
