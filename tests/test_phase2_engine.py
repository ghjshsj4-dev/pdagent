import json
from pathlib import Path
import tempfile
import unittest

from pdagent.benchmarks import DEFAULT_DESIGNS, BenchmarkConfig, BenchmarkHarness
from pdagent.checkpoints import (
    BranchRecord,
    CheckpointLedger,
    CheckpointRecord,
    CheckpointReusePlanner,
    cumulative_stage_fingerprint,
)
from pdagent.contracts import (
    ExecutionReceipt,
    ExperimentProposal,
    HITLApproval,
    JudgeAction,
    JudgeDecision,
    PolicyValidationResult,
    PrioritizedProposal,
    ProposalSource,
    SignoffVerification,
    StageName,
)
from pdagent.design import resolve_profile
from pdagent.execution.orfs_backend import sha256_file
from pdagent.optimization import (
    AutoTunerAdapter,
    GaussianProcessRegressor,
    SearchSpace,
    expected_improvement,
)


class TestPhase2Engine(unittest.TestCase):
    def test_typed_contracts_8_step_serialization_and_fail_closed_signoff(self) -> None:
        prop = ExperimentProposal(
            proposal_id="prop_001",
            design_id="gcd_nangate45",
            stage=StageName.PLACE,
            params={"clock_period_ns": 0.42, "PLACE_DENSITY_LB_ADDON": 0.22},
            source=ProposalSource.GP_BO,
            rationale="EI peak",
        )
        val = PolicyValidationResult(
            proposal_id=prop.proposal_id,
            approved=True,
            sanitized_params=prop.params,
        )
        prio = PrioritizedProposal(
            proposal=prop,
            priority_score=0.92,
            acquisition_value=14.3,
            reusable_stage="floorplan",
            reusable_checkpoint_id="cp_002_floorplan",
            stages_skipped=("synth", "floorplan"),
        )
        hitl = HITLApproval(proposal_id=prop.proposal_id, approved=True, approver="vinay")
        receipt = ExecutionReceipt(
            run_id="run_001",
            proposal_id=prop.proposal_id,
            design_id=prop.design_id,
            stage=StageName.FINISH,
            status="ok",
            duration_s=18.2,
            peak_rss_mb=425.0,
            reused_upstream_stage="floorplan",
            reused_checkpoint_id="cp_002_floorplan",
        )
        unverified = SignoffVerification(
            run_id=receipt.run_id,
            status="unverified",
            reasons=("missing_drc_errors",),
        )
        passed = SignoffVerification(
            run_id=receipt.run_id,
            status="passed",
            reasons=(),
            setup_wns_ns=0.01,
            hold_wns_ns=0.02,
            drc_errors=0,
            drv_violations=0,
        )
        decision = JudgeDecision(
            action=JudgeAction.ACCEPT,
            target_stage=StageName.FINISH,
            selected_checkpoint_id="cp_006_finish",
            reason="All hard gates passed",
        )

        self.assertFalse(unverified.passed)
        self.assertTrue(passed.passed)
        # Ensure clean JSON round-trip across every contract
        bundle = {
            "proposal": prop.to_dict(),
            "validation": val.to_dict(),
            "prioritized": prio.to_dict(),
            "hitl": hitl.to_dict(),
            "receipt": receipt.to_dict(),
            "signoff": passed.to_dict(),
            "decision": decision.to_dict(),
        }
        encoded = json.dumps(bundle)
        decoded = json.loads(encoded)
        self.assertEqual(decoded["proposal"]["stage"], "place")
        self.assertEqual(decoded["decision"]["action"], "accept")

    def test_checkpoint_upstream_reuse_fingerprinting_and_tamper_rejection(self) -> None:
        gcd = resolve_profile("gcd", "nangate45")
        base_params = {
            "clock_period_ns": 0.45,
            "ABC_AREA": 0,
            "CORE_UTILIZATION": 50,
            "PLACE_DENSITY_LB_ADDON": 0.20,
            "TNS_END_PERCENT": 100,
        }
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ledger = CheckpointLedger(tmp_path / "checkpoints.json")
            ledger.register_branch(BranchRecord(branch_id="b1", parent_branch_id=None, parent_checkpoint_id=None, reason="init"))

            synth_odb = tmp_path / "1_synth.odb"
            synth_odb.write_bytes(b"synth-odb-v1")
            fp_odb = tmp_path / "2_floorplan.odb"
            fp_odb.write_bytes(b"floorplan-odb-v1")

            cp_synth = ledger.add_checkpoint(
                CheckpointRecord(
                    checkpoint_id="cp_001_synth",
                    stage="synth",
                    parent_checkpoint_id=None,
                    branch_id="b1",
                    attempt_id="att_1",
                    platform="nangate45",
                    design="gcd",
                    variant="v_base",
                    input_variant=None,
                    odb_path=str(synth_odb),
                    odb_sha256=sha256_file(synth_odb) or "",
                    sdc_path=None,
                    sdc_sha256=None,
                    config_fingerprint=cumulative_stage_fingerprint(gcd, "synth", base_params),
                    fidelity="synthesis_estimate",
                    is_full_foundry_signoff=False,
                    verification_status="passed",
                )
            )
            cp_fp = ledger.add_checkpoint(
                CheckpointRecord(
                    checkpoint_id="cp_002_floorplan",
                    stage="floorplan",
                    parent_checkpoint_id=cp_synth.checkpoint_id,
                    branch_id="b1",
                    attempt_id="att_2",
                    platform="nangate45",
                    design="gcd",
                    variant="v_base",
                    input_variant="v_base",
                    odb_path=str(fp_odb),
                    odb_sha256=sha256_file(fp_odb) or "",
                    sdc_path=None,
                    sdc_sha256=None,
                    config_fingerprint=cumulative_stage_fingerprint(gcd, "floorplan", base_params),
                    fidelity="floorplan_estimate",
                    is_full_foundry_signoff=False,
                    verification_status="passed",
                )
            )

            planner = CheckpointReusePlanner(ledger=ledger)

            # 1. Downstream-only change (PLACE_DENSITY_LB_ADDON) -> reuses floorplan!
            p_place = dict(base_params, PLACE_DENSITY_LB_ADDON=0.28)
            plan1 = planner.plan_reuse(gcd, p_place, target_stage="finish", verify_disk=True)
            self.assertTrue(plan1.reused_upstream)
            self.assertEqual(plan1.reusable_stage, "floorplan")
            self.assertEqual(plan1.reusable_checkpoint_id, cp_fp.checkpoint_id)
            self.assertEqual(plan1.stages_skipped, ("synth", "floorplan"))
            self.assertEqual(plan1.stages_to_run, ("place", "cts", "route", "finish"))

            # 2. Floorplan knob change (CORE_UTILIZATION) -> invalidates floorplan, reuses synth!
            p_fp = dict(base_params, CORE_UTILIZATION=42)
            plan2 = planner.plan_reuse(gcd, p_fp, target_stage="finish", verify_disk=True)
            self.assertEqual(plan2.reusable_stage, "synth")
            self.assertEqual(plan2.reusable_checkpoint_id, cp_synth.checkpoint_id)
            self.assertEqual(plan2.stages_skipped, ("synth",))
            self.assertEqual(plan2.stages_to_run, ("floorplan", "place", "cts", "route", "finish"))

            # 3. Synth/clock knob change -> invalidates all stages
            p_clk = dict(base_params, clock_period_ns=0.41)
            plan3 = planner.plan_reuse(gcd, p_clk, target_stage="finish", verify_disk=True)
            self.assertFalse(plan3.reused_upstream)
            self.assertEqual(plan3.stages_skipped, ())
            self.assertEqual(plan3.stages_to_run, ("synth", "floorplan", "place", "cts", "route", "finish"))

            # 4. Tampered ODB on disk -> fail-closed (refuses floorplan, falls back to intact synth)
            fp_odb.write_bytes(b"TAMPERED-ODB")
            plan4 = planner.plan_reuse(gcd, p_place, target_stage="finish", verify_disk=True)
            self.assertEqual(plan4.reusable_stage, "synth")
            self.assertEqual(plan4.reusable_checkpoint_id, cp_synth.checkpoint_id)

    def test_search_space_and_autotuner_config_respect_floorplan_def(self) -> None:
        aes = resolve_profile("aes", "nangate45")
        gcd = resolve_profile("gcd", "nangate45")

        aes_space = SearchSpace.from_profile(aes)
        self.assertNotIn("CORE_UTILIZATION", aes_space.names())
        self.assertIn("clock_period_ns", aes_space.names())

        gcd_space = SearchSpace.from_profile(gcd)
        self.assertIn("CORE_UTILIZATION", gcd_space.names())

        # Encode / decode round-trip stays within profile bounds
        decoded = aes_space.decode([0.5] * aes_space.ndim)
        self.assertNotIn("CORE_UTILIZATION", decoded)
        aes.validate_params(decoded)

        # AutoTuner export omits CORE_UTILIZATION on aes and records exclusion reason
        at_aes = AutoTunerAdapter.export_autotuner_config(aes)
        self.assertNotIn("CORE_UTILIZATION", at_aes["parameters"])
        self.assertIn("_SDC_CLK_PERIOD", at_aes["parameters"])
        self.assertIn("CORE_UTILIZATION", at_aes["excluded_parameters"])

        at_gcd = AutoTunerAdapter.export_autotuner_config(gcd)
        self.assertIn("CORE_UTILIZATION", at_gcd["parameters"])

    def test_gp_regressor_and_expected_improvement(self) -> None:
        gp = GaussianProcessRegressor(lengthscale=0.3)
        X = [[0.1, 0.2], [0.5, 0.5], [0.9, 0.8]]
        y = [100.0, 250.0, 120.0]
        gp.fit(X, y)

        mu_mid, std_mid = gp.predict([0.5, 0.5])
        self.assertAlmostEqual(mu_mid, 250.0, delta=2.0)
        self.assertLess(std_mid, 5.0)

        # Unexplored point near the peak should have non-negative EI
        mu_near, std_near = gp.predict([0.48, 0.52])
        ei = expected_improvement(mu_near, std_near, best_y=250.0)
        self.assertGreaterEqual(ei, 0.0)

    def test_phase2_optimizers_reproducible_and_close_all_three_designs(self) -> None:
        cfg = BenchmarkConfig(
            designs=DEFAULT_DESIGNS,
            strategies=("random_search", "autotuner_adapter", "gp_bo"),
            budget=6,
            seed=42,
            mode="surrogate",
        )
        rep1 = BenchmarkHarness(cfg).run()
        rep2 = BenchmarkHarness(cfg).run()

        for did in DEFAULT_DESIGNS:
            for strat in ("random_search", "autotuner_adapter", "gp_bo"):
                s1 = rep1.results[did][strat]
                s2 = rep2.results[did][strat]
                self.assertEqual(s1.best_fmax_mhz, s2.best_fmax_mhz)
                self.assertEqual(s1.policy_rejections, 0)
                self.assertTrue(s1.memory_budget_ok)

            # GP-BO must find a valid closing run on all 3 designs
            gp_rep = rep1.results[did]["gp_bo"]
            self.assertIsNotNone(gp_rep.best_fmax_mhz)
            self.assertGreaterEqual(gp_rep.valid_trials, 1)


if __name__ == "__main__":
    unittest.main()
