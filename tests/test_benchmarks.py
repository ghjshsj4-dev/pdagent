import json
import random
from pathlib import Path
import sys
import tempfile
import unittest

from pdagent.benchmarks import (
    DEFAULT_DESIGNS,
    DEFAULT_STRATEGIES,
    BenchmarkConfig,
    BenchmarkHarness,
    SurrogateEvaluator,
)
from pdagent.benchmarks.cli import main as bench_cli_main
from pdagent.benchmarks.strategies import Proposal
from pdagent.design import get_registry, resolve_profile
from pdagent.runner import run_process_with_killpg


class _BadCoreUtilStrategy:
    """Deliberately proposes CORE_UTILIZATION to verify policy rejection on aes."""

    name = "bad_core_util"

    def max_trials(self, budget: int) -> int:
        return 1

    def propose(self, profile, history, trial_idx, budget, rng):
        return Proposal(
            params={"clock_period_ns": 0.85, "CORE_UTILIZATION": 55},
            rationale="Intentional FLOORPLAN_DEF violation test.",
        )


class TestBenchmarkFoundation(unittest.TestCase):
    def test_sky130hd_gcd_profile_registered_and_valid(self) -> None:
        reg = get_registry()
        ids = [p.id for p in reg.list_profiles()]
        self.assertIn("gcd_sky130hd", ids)
        p = resolve_profile("gcd", "sky130hd")
        self.assertEqual(p.platform, "sky130hd")
        self.assertEqual(p.design, "gcd")
        self.assertEqual(p.clock.primary_name, "core_clock")
        self.assertFalse(p.has_floorplan_def)
        self.assertTrue(p.is_param_applicable("CORE_UTILIZATION"))
        ok = p.validate_params({"clock_period_ns": 1.3, "CORE_UTILIZATION": 45, "ABC_AREA": 0})
        self.assertEqual(ok["CORE_UTILIZATION"], 45)

    def test_runner_process_group_peak_rss_measured(self) -> None:
        res = run_process_with_killpg(
            [sys.executable, "-c", "x = bytearray(4 * 1024 * 1024); import time; time.sleep(0.12)"],
            cwd=Path("."),
            timeout_s=10.0,
        )
        self.assertEqual(res["status"], "ok")
        self.assertIn("peak_rss_mb", res)
        self.assertGreater(res["peak_rss_mb"], 0.0)

    def test_surrogate_enforces_aes_floorplan_guard_and_fail_closed_drc(self) -> None:
        aes = resolve_profile("aes", "nangate45")
        ev = SurrogateEvaluator(seed=42)
        with self.assertRaisesRegex(ValueError, "FLOORPLAN_DEF"):
            ev.evaluate(aes, {"clock_period_ns": 0.90, "CORE_UTILIZATION": 55}, strategy="test", trial_idx=1)

        # Extreme density triggers DRC errors -> must fail-closed (valid == False)
        gcd = resolve_profile("gcd", "nangate45")
        res = ev.evaluate(
            gcd,
            {"clock_period_ns": 0.80, "CORE_UTILIZATION": 84, "PLACE_DENSITY_LB_ADDON": 0.40},
            strategy="test",
            trial_idx=2,
        )
        self.assertGreater(res["metrics"]["drc_errors"], 0)
        self.assertFalse(res["valid"])
        self.assertTrue(any("drc_errors=" in r for r in res["validity_reasons"]))

    def test_four_way_harness_reproducible_across_three_designs(self) -> None:
        cfg = BenchmarkConfig(
            designs=DEFAULT_DESIGNS,
            strategies=DEFAULT_STRATEGIES,
            budget=5,
            seed=42,
            mode="surrogate",
            memory_limit_mb=6144.0,
        )
        rep1 = BenchmarkHarness(cfg).run()
        rep2 = BenchmarkHarness(cfg).run()

        self.assertEqual(tuple(rep1.results.keys()), DEFAULT_DESIGNS)
        for did in DEFAULT_DESIGNS:
            self.assertEqual(tuple(rep1.results[did].keys()), DEFAULT_STRATEGIES)
            for strat in DEFAULT_STRATEGIES:
                s1 = rep1.results[did][strat]
                s2 = rep2.results[did][strat]
                # Exact reproducibility under identical seed
                self.assertEqual(s1.best_passing_period_ns, s2.best_passing_period_ns)
                self.assertEqual(s1.best_fmax_mhz, s2.best_fmax_mhz)
                self.assertEqual(s1.valid_trials, s2.valid_trials)
                self.assertEqual(s1.max_peak_rss_mb, s2.max_peak_rss_mb)
                self.assertTrue(s1.memory_budget_ok)
                self.assertEqual(s1.policy_rejections, 0)

            # Default ORFS is single-shot (1 trial); search strategies use full budget (5)
            self.assertEqual(rep1.results[did]["default_orfs"].total_trials, 1)
            self.assertEqual(rep1.results[did]["seeded_autotuner"].total_trials, 5)
            self.assertEqual(rep1.results[did]["no_llm_optimizer"].total_trials, 5)
            self.assertEqual(rep1.results[did]["stage_aware_agent"].total_trials, 5)

            # Both structured optimizers must find valid closing runs and outperform seeded_autotuner
            agent_rep = rep1.results[did]["stage_aware_agent"]
            nollm_rep = rep1.results[did]["no_llm_optimizer"]
            auto_rep = rep1.results[did]["seeded_autotuner"]
            self.assertIsNotNone(agent_rep.best_fmax_mhz)
            self.assertIsNotNone(nollm_rep.best_fmax_mhz)
            if auto_rep.best_fmax_mhz is not None:
                self.assertGreater(agent_rep.best_fmax_mhz, auto_rep.best_fmax_mhz)
                self.assertGreater(nollm_rep.best_fmax_mhz, auto_rep.best_fmax_mhz)

    def test_harness_records_policy_rejection_without_crashing(self) -> None:
        cfg = BenchmarkConfig(
            designs=("aes_nangate45",),
            strategies=("bad_core_util",),
            budget=1,
            seed=7,
            mode="surrogate",
        )
        rep = BenchmarkHarness(cfg, strategies={"bad_core_util": _BadCoreUtilStrategy()}).run()
        s = rep.results["aes_nangate45"]["bad_core_util"]
        self.assertEqual(s.policy_rejections, 1)
        self.assertEqual(s.valid_trials, 0)
        self.assertEqual(s.trials[0].status, "policy_rejected")

    def test_cli_writes_json_and_markdown_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "bench_out"
            rc = bench_cli_main(
                [
                    "--designs",
                    "gcd_nangate45",
                    "aes_nangate45",
                    "gcd_sky130hd",
                    "--budget",
                    "5",
                    "--seed",
                    "42",
                    "--mode",
                    "surrogate",
                    "--out",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            json_path = out_dir / "benchmark_report.json"
            md_path = out_dir / "benchmark_report.md"
            self.assertTrue(json_path.is_file())
            self.assertTrue(md_path.is_file())
            data = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(data["mode"], "surrogate")
            self.assertEqual(data["seed"], 42)
            self.assertIn("gcd_sky130hd", data["results"])
            md = md_path.read_text(encoding="utf-8")
            self.assertIn("| Design | Strategy |", md)
            self.assertIn("`stage_aware_agent`", md)


    def test_ordered_liberty_files_avoids_sky130_dummy_io_first(self) -> None:
        from pdagent.metrics import ordered_liberty_files

        with tempfile.TemporaryDirectory() as tmp:
            lib_dir = Path(tmp)
            (lib_dir / "sky130_dummy_io.lib").write_text("dummy", encoding="utf-8")
            (lib_dir / "sky130_fd_sc_hd__tt_025C_1v80.lib").write_text("x" * 2048, encoding="utf-8")
            ordered = [p.name for p in ordered_liberty_files(lib_dir)]
            self.assertEqual(ordered[0], "sky130_fd_sc_hd__tt_025C_1v80.lib")
            self.assertEqual(ordered[1], "sky130_dummy_io.lib")

        reg = get_registry()
        sky = reg.get("gcd_sky130hd")
        self.assertEqual(sky.clock.primary_name, "core_clock")
        self.assertAlmostEqual(sky.clock.latency_ns, 0.290, places=3)

    def test_llm_stage_agent_fails_loudly_without_api_key(self) -> None:
        import os
        from unittest.mock import patch
        from pdagent.benchmarks.llm_strategy import LLMStageAgentStrategy

        reg = get_registry()
        prof = reg.get("gcd_nangate45")
        strat = LLMStageAgentStrategy(rag_mode="off")
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENAI_API_KEY": ""}, clear=False):
            with self.assertRaises(RuntimeError) as ctx:
                strat.propose(prof, [], 1, 3, random.Random(42))
            self.assertIn("No API key found", str(ctx.exception))

    def test_llm_stage_agent_telemetry_and_rag_modes_in_report(self) -> None:
        from pdagent.benchmarks.llm_strategy import LLMCallResult, LLMStageAgentStrategy

        for mode in ("off", "curated", "history"):
            seen_prompts: list[str] = []

            def fake_llm(messages: list[dict[str, str]]) -> LLMCallResult:
                seen_prompts.append(messages[-1]["content"])
                # Propose a valid gcd_nangate45 parameter set with realistic usage
                return LLMCallResult(
                    content=json.dumps({
                        "params": {
                            "clock_period_ns": 0.48,
                            "CORE_UTILIZATION": 50,
                            "PLACE_DENSITY_LB_ADDON": 0.20,
                            "ABC_AREA": 1,
                            "TNS_END_PERCENT": 100,
                        },
                        "rationale": f"Mocked LLM trial ({mode})",
                    }),
                    model_id="gemini-2.5-flash",
                    prompt_tokens=200,
                    completion_tokens=45,
                    total_tokens=245,
                )

            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp) / f"bench_{mode}"
                cfg = BenchmarkConfig(
                    designs=("gcd_nangate45",),
                    strategies=("default_orfs", "llm_stage_agent"),
                    budget=2,
                    seed=42,
                    mode="surrogate",
                    rag_mode=mode,
                    output_dir=str(out_dir),
                )
                strat = LLMStageAgentStrategy(rag_mode=mode, llm_fn=fake_llm)
                report = BenchmarkHarness(cfg, strategies={"llm_stage_agent": strat}).run()

                data = json.loads((out_dir / "benchmark_report.json").read_text(encoding="utf-8"))
                md = (out_dir / "benchmark_report.md").read_text(encoding="utf-8")
                self.assertEqual(data["rag_mode"], mode)

                def_rep = data["results"]["gcd_nangate45"]["default_orfs"]
                self.assertEqual(def_rep["llm_calls"], 0)
                self.assertEqual(def_rep["total_tokens"], 0)
                self.assertIsNone(def_rep["model_id"])

                llm_rep = data["results"]["gcd_nangate45"]["llm_stage_agent"]
                self.assertEqual(llm_rep["llm_calls"], 2)
                self.assertEqual(llm_rep["prompt_tokens"], 400)
                self.assertEqual(llm_rep["completion_tokens"], 90)
                self.assertEqual(llm_rep["total_tokens"], 490)
                self.assertEqual(llm_rep["model_id"], "gemini-2.5-flash")
                self.assertEqual(llm_rep["rag_mode"], mode)
                self.assertIn("gemini-2.5-flash", md)
                self.assertIn("490", md)

                if mode == "off":
                    self.assertNotIn("curated_pd_knowledge", seen_prompts[0])
                    self.assertNotIn("history_rationales", seen_prompts[-1])
                elif mode == "curated":
                    self.assertIn("curated_pd_knowledge", seen_prompts[0])
                    self.assertNotIn("history_rationales", seen_prompts[-1])
                elif mode == "history":
                    self.assertIn("curated_pd_knowledge", seen_prompts[0])
                    self.assertIn("history_rationales", seen_prompts[-1])

if __name__ == "__main__":
    unittest.main()
