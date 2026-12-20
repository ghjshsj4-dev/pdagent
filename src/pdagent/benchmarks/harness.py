"""Reproducible 4-way benchmark harness supporting surrogate and live ORFS modes."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import random
from typing import Any, Protocol

from pdagent.benchmarks.schema import (
    BenchmarkConfig,
    BenchmarkSuiteReport,
    StrategyReport,
    TrialRecord,
)
from pdagent.benchmarks.strategies import BenchmarkStrategy, get_strategy
from pdagent.benchmarks.surrogate import SurrogateEvaluator
from pdagent.design.constraints import write_modified_sdc
from pdagent.design.profile import DesignProfile
from pdagent.design.registry import get_registry
from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.state import DEFAULT_STATE_DIR


class EvaluatorProtocol(Protocol):
    def evaluate(
        self,
        profile: DesignProfile,
        params: dict[str, Any],
        *,
        strategy: str,
        trial_idx: int,
    ) -> dict[str, Any]: ...


class LiveORFSEvaluator:
    """Executes real ORFS flows via run_orfs() with peak RSS tracking and SDC management."""

    def __init__(
        self,
        orfs_flow: Path = DEFAULT_ORFS_FLOW,
        state_dir: Path = DEFAULT_STATE_DIR,
        timeout_s: int = 600,
        num_cores: int = 2,
    ) -> None:
        self.orfs_flow = Path(orfs_flow)
        self.state_dir = Path(state_dir)
        self.timeout_s = int(timeout_s)
        self.num_cores = int(num_cores)

    def evaluate(
        self,
        profile: DesignProfile,
        params: dict[str, Any],
        *,
        strategy: str,
        trial_idx: int,
    ) -> dict[str, Any]:
        validated = profile.validate_params(params)
        clk = float(validated["clock_period_ns"])
        make_overrides: dict[str, Any] = {
            k: v for k, v in validated.items() if k != "clock_period_ns"
        }

        # Write isolated modified SDC for the requested clock period when different from default.
        if abs(clk - profile.clock.default_period_ns) > 1e-6:
            sdc_dir = self.state_dir / "bench_sdc" / profile.id / strategy
            sdc_dir.mkdir(parents=True, exist_ok=True)
            ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
            out_sdc = sdc_dir / f"t{trial_idx:02d}_{ts}.sdc"
            write_modified_sdc(profile.sdc_path(self.orfs_flow), out_sdc, new_period_ns=clk)
            make_overrides["SDC_FILE"] = str(out_sdc.resolve())

        from pdagent.runner import run_orfs

        rec = run_orfs(
            platform=profile.platform,
            design=profile.design,
            params=make_overrides,
            orfs_flow=self.orfs_flow,
            state_dir=self.state_dir,
            timeout_s=float(max(self.timeout_s, profile.default_timeout_s)),
            num_cores=self.num_cores,
        )
        metrics = rec.get("metrics") or {}
        drc = metrics.get("drc_errors")
        reasons = list(rec.get("validity_reasons") or [])
        if drc is None:
            reasons.append("drc_errors=missing")
        elif int(drc) != 0:
            reasons.append(f"drc_errors={drc}")
        valid = bool(rec.get("valid")) and drc is not None and int(drc) == 0

        return {
            "run_id": rec["run_id"],
            "status": rec["status"],
            "valid": valid,
            "validity_reasons": tuple(reasons),
            "clock_period_ns": clk,
            "params": dict(validated),
            "metrics": metrics,
            "duration_s": float(rec.get("duration_s", 0.0)),
            "peak_rss_mb": float(rec.get("peak_rss_mb", 0.0)),
            "reused_upstream": False,
            "fidelity": str(rec.get("fidelity", "detailed_route")),
        }


class BenchmarkHarness:
    """Runs reproducible 4-way benchmark comparisons across qualified design profiles."""

    def __init__(
        self,
        config: BenchmarkConfig,
        *,
        evaluator: EvaluatorProtocol | None = None,
        strategies: dict[str, BenchmarkStrategy] | None = None,
    ) -> None:
        config.validate()
        self.config = config
        self.registry = get_registry()
        self._custom_strategies = dict(strategies or {})
        if evaluator is not None:
            self.evaluator = evaluator
        elif config.mode == "surrogate":
            self.evaluator = SurrogateEvaluator(seed=config.seed)
        else:
            self.evaluator = LiveORFSEvaluator(
                timeout_s=config.timeout_s,
                num_cores=config.num_cores,
            )

    def _resolve_strategy(self, name: str) -> BenchmarkStrategy:
        if name in self._custom_strategies:
            return self._custom_strategies[name]
        return get_strategy(name, rag_mode=self.config.rag_mode)

    def _resolve_profile(self, design_id: str) -> DesignProfile:
        return self.registry.get(design_id)

    def _run_strategy(self, profile: DesignProfile, strategy: BenchmarkStrategy) -> StrategyReport:
        # Derive a deterministic per-(design, strategy) RNG so adding/removing strategies
        # never shifts random draws of other strategies.
        seed_material = f"{self.config.seed}:{profile.id}:{strategy.name}"
        rng = random.Random(seed_material)

        max_trials = strategy.max_trials(self.config.budget)
        trials: list[TrialRecord] = []
        policy_rejections = 0

        for idx in range(1, max_trials + 1):
            proposal = strategy.propose(profile, trials, idx, self.config.budget, rng)
            clk = float(proposal.params.get("clock_period_ns", profile.clock.default_period_ns))
            try:
                if self.config.mode == "live_orfs":
                    knobs = {k: v for k, v in proposal.params.items() if k != "clock_period_ns"}
                    print(
                        f"[bench] {profile.id} | {strategy.name} trial {idx}/{max_trials} "
                        f"clk={clk:.4f}ns knobs={knobs} ...",
                        flush=True,
                    )
                res = self.evaluator.evaluate(
                    profile,
                    proposal.params,
                    strategy=strategy.name,
                    trial_idx=idx,
                )
                if self.config.mode == "live_orfs":
                    m = res.get("metrics") or {}
                    print(
                        f"[bench] {profile.id} | {strategy.name} trial {idx}/{max_trials} -> "
                        f"status={res.get('status')} valid={res.get('valid')} "
                        f"wns={m.get('worst_slack_ns')}ns fmax={m.get('fmax_mhz')}MHz "
                        f"drc={m.get('drc_errors')} rss={res.get('peak_rss_mb', 0.0):.1f}MB "
                        f"({res.get('duration_s', 0.0):.1f}s)"
                    + (f" llm={proposal.llm_calls} tok={proposal.total_tokens} model={proposal.model_id}" if proposal.llm_calls else ""),
                        flush=True,
                    )
                metrics = res.get("metrics") or {}
                rec = TrialRecord(
                    trial_idx=idx,
                    run_id=str(res["run_id"]),
                    strategy=strategy.name,
                    design_id=profile.id,
                    params=dict(res.get("params") or proposal.params),
                    status=str(res.get("status", "ok")),
                    valid=bool(res.get("valid", False)),
                    validity_reasons=tuple(res.get("validity_reasons") or ()),
                    clock_period_ns=float(res.get("clock_period_ns", clk)),
                    setup_wns_ns=metrics.get("worst_slack_ns"),
                    hold_wns_ns=metrics.get("hold_slack_ns"),
                    drc_errors=metrics.get("drc_errors"),
                    drv_violations=metrics.get("drv_total", metrics.get("drv_violations")),
                    fmax_mhz=metrics.get("fmax_mhz"),
                    core_area_um2=metrics.get("core_area_um2"),
                    power_total_w=metrics.get("power_total_w"),
                    duration_s=float(res.get("duration_s", 0.0)),
                    peak_rss_mb=float(res.get("peak_rss_mb", 0.0)),
                    reused_upstream=bool(res.get("reused_upstream", False)),
                    fidelity=str(res.get("fidelity", "detailed_route")),
                    rationale=proposal.rationale,
                    llm_calls=proposal.llm_calls,
                    prompt_tokens=proposal.prompt_tokens,
                    completion_tokens=proposal.completion_tokens,
                    total_tokens=proposal.total_tokens,
                    model_id=proposal.model_id,
                    rag_mode=proposal.rag_mode if proposal.llm_calls else self.config.rag_mode,
                    rag_hits=proposal.rag_hits,
                    skill_specs=proposal.skill_specs,
                )
            except ValueError as exc:
                policy_rejections += 1
                rec = TrialRecord(
                    trial_idx=idx,
                    run_id=f"rejected_{profile.id}_{strategy.name}_t{idx:02d}",
                    strategy=strategy.name,
                    design_id=profile.id,
                    params=dict(proposal.params),
                    status="policy_rejected",
                    valid=False,
                    validity_reasons=(f"policy_rejected:{exc}",),
                    clock_period_ns=clk,
                    setup_wns_ns=None,
                    hold_wns_ns=None,
                    drc_errors=None,
                    drv_violations=None,
                    fmax_mhz=None,
                    core_area_um2=None,
                    power_total_w=None,
                    duration_s=0.0,
                    peak_rss_mb=0.0,
                    rationale=proposal.rationale,
                    llm_calls=proposal.llm_calls,
                    prompt_tokens=proposal.prompt_tokens,
                    completion_tokens=proposal.completion_tokens,
                    total_tokens=proposal.total_tokens,
                    model_id=proposal.model_id,
                    rag_mode=proposal.rag_mode if proposal.llm_calls else self.config.rag_mode,
                    rag_hits=proposal.rag_hits,
                    skill_specs=proposal.skill_specs,
                )
            trials.append(rec)

        valid_trials = [t for t in trials if t.valid]
        best = min(valid_trials, key=lambda t: t.clock_period_ns) if valid_trials else None
        max_rss = max((t.peak_rss_mb for t in trials), default=0.0)
        total_dur = round(sum(t.duration_s for t in trials), 3)
        tot_llm_calls = sum(t.llm_calls for t in trials)
        tot_prompt_tok = sum(t.prompt_tokens for t in trials)
        tot_comp_tok = sum(t.completion_tokens for t in trials)
        tot_tok = sum(t.total_tokens for t in trials)
        model_ids = [t.model_id for t in trials if t.model_id]
        resolved_model = model_ids[-1] if model_ids else None

        return StrategyReport(
            strategy=strategy.name,
            design_id=profile.id,
            platform=profile.platform,
            design=profile.design,
            seed=self.config.seed,
            budget=self.config.budget,
            total_trials=len(trials),
            valid_trials=len(valid_trials),
            policy_rejections=policy_rejections,
            valid_rate=round(len(valid_trials) / len(trials), 4) if trials else 0.0,
            best_run_id=best.run_id if best else None,
            best_passing_period_ns=best.clock_period_ns if best else None,
            best_fmax_mhz=round(1000.0 / best.clock_period_ns, 2) if best else None,
            best_area_um2=best.core_area_um2 if best else None,
            best_power_w=best.power_total_w if best else None,
            total_duration_s=total_dur,
            max_peak_rss_mb=round(max_rss, 2),
            memory_budget_ok=(max_rss <= self.config.memory_limit_mb),
            trials=tuple(trials),
            llm_calls=tot_llm_calls,
            prompt_tokens=tot_prompt_tok,
            completion_tokens=tot_comp_tok,
            total_tokens=tot_tok,
            model_id=resolved_model,
            rag_mode=self.config.rag_mode,
        )

    def run(self) -> BenchmarkSuiteReport:
        results: dict[str, dict[str, StrategyReport]] = {}
        for design_id in self.config.designs:
            profile = self._resolve_profile(design_id)
            results[design_id] = {}
            for strat_name in self.config.strategies:
                strat = self._resolve_strategy(strat_name)
                results[design_id][strat_name] = self._run_strategy(profile, strat)

        report = BenchmarkSuiteReport(
            suite_id=BenchmarkSuiteReport.new_suite_id(self.config.mode, self.config.seed),
            created_at_utc=datetime.now(timezone.utc).isoformat(),
            mode=self.config.mode,
            seed=self.config.seed,
            budget=self.config.budget,
            memory_limit_mb=self.config.memory_limit_mb,
            designs=self.config.designs,
            strategies=self.config.strategies,
            results=results,
            rag_mode=self.config.rag_mode,
        )
        if self.config.output_dir:
            report.write(Path(self.config.output_dir))
        return report
