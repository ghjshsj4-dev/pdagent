import json
from pathlib import Path
import tempfile
import unittest

from pdagent.agents.stage_agent import StageAgent, StageContext
from pdagent.benchmarks.schema import DEFAULT_DESIGNS
from pdagent.benchmarks.surrogate import SurrogateEvaluator
from pdagent.contracts import HITLApproval, JudgeAction, StageName
from pdagent.design import resolve_profile
from pdagent.knowledge import RAG_ABLATION_MODES, run_rag_ablation
from pdagent.orchestrator import JudgeOrchestrator, verify_fail_closed
from pdagent.rag import KnowledgeIndex
from pdagent.skills.stage_spec import get_stage_skill_spec, list_stage_skill_specs


class TestPhase3Orchestration(unittest.TestCase):
    def test_deterministic_stage_skill_specs_cover_all_6_stages_and_guards(self) -> None:
        specs = list_stage_skill_specs()
        self.assertEqual([s.stage for s in specs], ["synth", "floorplan", "place", "cts", "route", "finish"])
        for spec in specs:
            self.assertTrue(spec.skill_md_path().is_file(), f"Missing SKILL.md for {spec.stage}")

        aes = resolve_profile("aes", "nangate45")
        gcd = resolve_profile("gcd", "nangate45")
        fp_spec = get_stage_skill_spec("floorplan")
        self.assertNotIn("CORE_UTILIZATION", fp_spec.applicable_knobs(aes))
        self.assertIn("CORE_UTILIZATION", fp_spec.applicable_knobs(gcd))

    def test_verify_fail_closed_requires_all_mandatory_metrics(self) -> None:
        v_missing_drc = verify_fail_closed(
            "r1",
            "ok",
            {"worst_slack_ns": 0.05, "hold_slack_ns": 0.02, "drv_total": 0},
        )
        self.assertEqual(v_missing_drc.status, "unverified")
        self.assertFalse(v_missing_drc.passed)

        v_nonzero_drc = verify_fail_closed(
            "r2",
            "ok",
            {"worst_slack_ns": 0.05, "hold_slack_ns": 0.02, "drc_errors": 3, "drv_total": 0},
        )
        self.assertEqual(v_nonzero_drc.status, "failed")
        self.assertFalse(v_nonzero_drc.passed)

        v_ok = verify_fail_closed(
            "r3",
            "ok",
            {"worst_slack_ns": 0.01, "hold_slack_ns": 0.02, "drc_errors": 0, "drv_total": 0},
        )
        self.assertEqual(v_ok.status, "passed")
        self.assertTrue(v_ok.passed)

    def test_judge_orchestrator_hitl_denial_halts_without_executing(self) -> None:
        gcd = resolve_profile("gcd", "nangate45")
        agent = StageAgent(StageName.FINISH, gcd, rag_mode="no_rag")

        def deny_all(prio):
            return HITLApproval(
                proposal_id=prio.proposal.proposal_id,
                approved=False,
                approver="human",
                reason="Operator paused run",
            )

        orch = JudgeOrchestrator(gcd, agent, hitl_fn=deny_all, seed=42)
        summary = orch.run(budget=5)
        self.assertEqual(summary.executed_steps, 0)
        self.assertEqual(summary.total_steps, 1)
        self.assertEqual(summary.tree.nodes()[0].decision.action, JudgeAction.STOP)

    def test_judge_orchestrator_branches_and_rolls_back_on_violation(self) -> None:
        gcd = resolve_profile("gcd", "nangate45")
        agent = StageAgent(StageName.FINISH, gcd, rag_mode="no_rag")
        orch = JudgeOrchestrator(gcd, agent, evaluator=SurrogateEvaluator(seed=42), seed=42)
        summary = orch.run(budget=5)

        self.assertEqual(summary.executed_steps, 5)
        self.assertIsNotNone(summary.best_fmax_mhz)
        self.assertGreaterEqual(summary.valid_steps, 1)
        # Candidate tree must serialize cleanly and preserve lineage
        tree_dict = summary.tree.to_dict()
        self.assertEqual(len(tree_dict["nodes"]), 5)
        best_id = summary.best_node_id
        self.assertIsNotNone(best_id)
        lineage = summary.tree.lineage(best_id)
        self.assertGreaterEqual(len(lineage), 1)
        self.assertEqual(lineage[-1].node_id, best_id)

    def test_stage_agent_respects_aes_floorplan_def_under_all_rag_modes(self) -> None:
        aes = resolve_profile("aes", "nangate45")
        idx = KnowledgeIndex(use_chroma=False)
        ctx = StageContext(
            design_id=aes.id,
            stage=StageName.FINISH,
            setup_wns_ns=-0.04,
            drc_errors=2,
            drv_violations=1,
        )
        for mode in RAG_ABLATION_MODES:
            agent = StageAgent(StageName.FINISH, aes, rag_mode=mode, knowledge_index=idx)
            prop, trace = agent.propose(ctx, proposal_id=f"p_{mode}", step_idx=2)
            self.assertNotIn("CORE_UTILIZATION", prop.params)
            aes.validate_params(prop.params)
            if mode == "no_rag":
                self.assertEqual(trace.context_chars, 0)
                self.assertEqual(trace.doc_ids, ())
            else:
                self.assertGreater(trace.context_chars, 0)
                self.assertGreater(len(trace.doc_ids), 0)

    def test_three_way_rag_ablation_harness_reproducible_and_writes_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "ablation"
            rep1 = run_rag_ablation(designs=DEFAULT_DESIGNS, budget=5, seed=42, output_dir=out)
            rep2 = run_rag_ablation(designs=DEFAULT_DESIGNS, budget=5, seed=42)

            self.assertEqual(len(rep1.rows), len(DEFAULT_DESIGNS) * len(RAG_ABLATION_MODES))
            self.assertEqual([r.best_fmax_mhz for r in rep1.rows], [r.best_fmax_mhz for r in rep2.rows])

            no_rag_rows = [r for r in rep1.rows if r.rag_mode == "no_rag"]
            rag_rows = [r for r in rep1.rows if r.rag_mode != "no_rag"]
            self.assertTrue(all(r.avg_context_chars == 0.0 for r in no_rag_rows))
            self.assertTrue(all(r.avg_context_chars > 0.0 for r in rag_rows))
            self.assertTrue(all(r.best_fmax_mhz is not None for r in rep1.rows))

            j_path = out / "rag_ablation_report.json"
            m_path = out / "rag_ablation_report.md"
            self.assertTrue(j_path.is_file())
            self.assertTrue(m_path.is_file())
            parsed = json.loads(j_path.read_text(encoding="utf-8"))
            self.assertEqual(len(parsed["rows"]), 9)


if __name__ == "__main__":
    unittest.main()
