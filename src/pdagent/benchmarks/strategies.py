"""Four-way benchmark strategies sharing identical budget, seed, and profile guards."""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any, Protocol

from pdagent.benchmarks.schema import TrialRecord
from pdagent.design.profile import DesignProfile


@dataclass(frozen=True)
class Proposal:
    params: dict[str, Any]
    rationale: str = ""
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model_id: str | None = None
    rag_mode: str = "off"
    rag_hits: tuple[str, ...] = ()
    skill_specs: tuple[str, ...] = ()


class BenchmarkStrategy(Protocol):
    name: str

    def max_trials(self, budget: int) -> int: ...

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal: ...


def _default_params(profile: DesignProfile, clock_period_ns: float | None = None) -> dict[str, Any]:
    params: dict[str, Any] = {
        "clock_period_ns": round(
            float(clock_period_ns if clock_period_ns is not None else profile.clock.default_period_ns),
            4,
        )
    }
    for key in profile.parameters.applicable:
        if key == "clock_period_ns":
            continue
        if key in profile.parameters.defaults:
            params[key] = profile.parameters.defaults[key]
    return params


def _clock_search_window(profile: DesignProfile) -> tuple[float, float]:
    """Reasonable search window around a design's default clock period, clamped to profile bounds."""
    lo_b, hi_b = profile.parameters.bounds.get("clock_period_ns", (0.10, 10.0))
    default_p = profile.clock.default_period_ns
    # Default ORFS periods (e.g. gcd=0.25ns) are often tighter than achievable Fmax,
    # so span [max(lo_b, 0.85*default), min(hi_b, max(default*2.8, default+0.45))].
    lo = max(lo_b, round(default_p * 0.85, 4))
    hi = min(hi_b, round(max(default_p * 2.8, default_p + 0.45), 4))
    if hi <= lo:
        hi = min(hi_b, round(lo + 0.5, 4))
    return lo, hi


def _clamp_param(profile: DesignProfile, key: str, value: float) -> Any:
    lo, hi = profile.parameters.bounds.get(key, (value, value))
    clamped = min(max(value, lo), hi)
    if key in {"CORE_UTILIZATION", "ABC_AREA", "TNS_END_PERCENT"}:
        return int(round(clamped))
    return round(clamped, 4)


class DefaultORFSStrategy:
    """Baseline 1: Stock ORFS default configuration (single-shot un-tuned reference)."""

    name = "default_orfs"

    def max_trials(self, budget: int) -> int:
        return 1 if budget >= 1 else 0

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal:
        return Proposal(
            params=_default_params(profile),
            rationale="Stock ORFS config.mk defaults and default SDC clock period.",
        )


class SeededAutoTunerStrategy:
    """Baseline 2: Seeded random/stratified parameter search over applicable profile knobs."""

    name = "seeded_autotuner"

    def max_trials(self, budget: int) -> int:
        return budget

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal:
        lo_clk, hi_clk = _clock_search_window(profile)
        # Stratified clock bucket per trial so small budgets still cover the feasible region.
        seg = (hi_clk - lo_clk) / max(budget, 1)
        seg_lo = lo_clk + (trial_idx - 1) * seg
        seg_hi = min(hi_clk, seg_lo + seg)
        clk = round(rng.uniform(seg_lo, seg_hi), 4)

        params: dict[str, Any] = {"clock_period_ns": _clamp_param(profile, "clock_period_ns", clk)}
        for key in profile.parameters.applicable:
            if key == "clock_period_ns":
                continue
            lo, hi = profile.parameters.bounds.get(key, (0.0, 1.0))
            if key == "ABC_AREA":
                params[key] = rng.choice([0, 1])
            elif key in {"CORE_UTILIZATION", "TNS_END_PERCENT"}:
                params[key] = int(rng.randint(int(lo), int(hi)))
            else:
                params[key] = round(rng.uniform(lo, hi), 4)
        return Proposal(
            params=params,
            rationale=f"Seeded AutoTuner stratified sample #{trial_idx}/{budget}.",
        )


class NoLLMOptimizerStrategy:
    """Baseline 3: Deterministic safeguarded secant clock-bracketing on default physical knobs."""

    name = "no_llm_optimizer"

    def max_trials(self, budget: int) -> int:
        return budget

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal:
        lo_clk, hi_clk = _clock_search_window(profile)
        params = _default_params(profile)

        if not history:
            mid = round((lo_clk + hi_clk) / 2.0, 4)
            params["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", mid)
            return Proposal(params=params, rationale="Initial midpoint bracket probe on default knobs.")

        # Maintain [best_fail, best_pass] bracket from observed trials.
        lo = lo_clk
        hi = hi_clk
        last_t_star: float | None = None
        for rec in history:
            if rec.setup_wns_ns is not None:
                last_t_star = round(rec.clock_period_ns - rec.setup_wns_ns, 4)
            if rec.valid:
                hi = min(hi, rec.clock_period_ns)
            else:
                lo = max(lo, rec.clock_period_ns)

        if lo >= hi:
            # All runs failed so far — expand upward within profile bounds.
            _, max_b = profile.parameters.bounds.get("clock_period_ns", (0.1, 10.0))
            target = min(max_b, round((last_t_star or hi) + 0.02, 4))
            params["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", target)
            return Proposal(params=params, rationale="Expanding upper clock bracket after failed probe.")

        mid = round((lo + hi) / 2.0, 4)
        if last_t_star is not None:
            margin = max(0.004, round((hi - lo) * 0.03, 4))
            target = round(last_t_star + margin, 4)
            pad = max(0.002, round((hi - lo) * 0.08, 4))
            clamped = min(max(target, round(lo + pad, 4)), round(hi - pad, 4))
            clk = round(clamped, 4) if lo < clamped < hi else mid
        else:
            clk = mid

        params["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", clk)
        return Proposal(
            params=params,
            rationale=f"Safeguarded secant step inside [{lo:.4f}, {hi:.4f}] ns.",
        )


class StageAwareAgentStrategy:
    """Strategy 4: Stage-aware, profile-constrained evidence-driven optimizer."""

    name = "stage_aware_agent"

    def max_trials(self, budget: int) -> int:
        return budget

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal:
        lo_clk, hi_clk = _clock_search_window(profile)
        params = _default_params(profile)

        # Trial 1: Start from design profile default ABC_AREA (no hardcoded synthesis prior)
        # + conservative feasible clock probe for an unbiased initial timing + physical digest.
        if not history:
            if profile.is_param_applicable("TNS_END_PERCENT"):
                params["TNS_END_PERCENT"] = 100
            probe_clk = round(lo_clk + 0.55 * (hi_clk - lo_clk), 4)
            params["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", probe_clk)
            return Proposal(
                params=params,
                rationale="Stage-aware Trial 1: profile-default ABC_AREA midpoint probe for initial timing digest.",
            )

        last = history[-1]
        best_valid = min((r for r in history if r.valid), key=lambda r: r.clock_period_ns, default=None)
        if best_valid is not None:
            best_ref = best_valid
        else:
            best_ref = min(
                history,
                key=lambda r: (
                    (r.clock_period_ns - r.setup_wns_ns)
                    if r.setup_wns_ns is not None
                    else r.clock_period_ns
                ),
            )
        base = dict(best_ref.params)

        # Diagnose congestion / DRC / DRV first.
        if (last.drc_errors or 0) > 0 or (last.drv_violations or 0) > 0:
            if profile.is_param_applicable("PLACE_DENSITY_LB_ADDON"):
                cur_d = float(base.get("PLACE_DENSITY_LB_ADDON", 0.20))
                base["PLACE_DENSITY_LB_ADDON"] = _clamp_param(profile, "PLACE_DENSITY_LB_ADDON", cur_d - 0.05)
            if profile.is_param_applicable("CORE_UTILIZATION"):
                cur_u = float(base.get("CORE_UTILIZATION", 50))
                base["CORE_UTILIZATION"] = _clamp_param(profile, "CORE_UTILIZATION", cur_u - 8)
            if last.setup_wns_ns is not None:
                est_t = last.clock_period_ns - last.setup_wns_ns
                base["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", est_t + 0.015)
            return Proposal(
                params=base,
                rationale="Congestion/DRC detected: relaxing density/utilization (respecting profile guards).",
            )

        # Estimate achievable T* from the best empirical reference so far.
        est_t_star = (
            round(best_ref.clock_period_ns - best_ref.setup_wns_ns, 4)
            if best_ref.setup_wns_ns is not None
            else best_ref.clock_period_ns
        )

        # Trial 2: Empirically probe the opposite ABC_AREA mode (0 vs 1) alongside
        # the primary applicable floorplan/placement knob so Trial 3+ exploits the real winner.
        if trial_idx == 2:
            if profile.is_param_applicable("ABC_AREA"):
                first_abc = int(history[0].params.get("ABC_AREA", profile.parameters.defaults.get("ABC_AREA", 1)))
                base["ABC_AREA"] = 0 if first_abc == 1 else 1
            if profile.is_param_applicable("CORE_UTILIZATION"):
                base["CORE_UTILIZATION"] = _clamp_param(profile, "CORE_UTILIZATION", 46)
            elif profile.is_param_applicable("PLACE_DENSITY_LB_ADDON"):
                base["PLACE_DENSITY_LB_ADDON"] = _clamp_param(profile, "PLACE_DENSITY_LB_ADDON", 0.18)
            margin = max(0.003, round(est_t_star * 0.008, 4))
            base["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", est_t_star + margin)
            return Proposal(
                params=base,
                rationale="Stage-aware Trial 2: empirically probe opposite ABC_AREA and primary physical knob at slack-guided T*.",
            )

        if trial_idx == 3 and profile.is_param_applicable("PLACE_DENSITY_LB_ADDON"):
            base["PLACE_DENSITY_LB_ADDON"] = _clamp_param(profile, "PLACE_DENSITY_LB_ADDON", 0.20)
            margin = max(0.002, round(est_t_star * 0.005, 4))
            base["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", est_t_star + margin)
            return Proposal(
                params=base,
                rationale="Stage-aware Trial 3: refine placement density addon and tighten clock toward T*.",
            )

        # Subsequent trials: exploit best_valid knob set and tighten clock period cleanly.
        seen_clocks = {round(r.clock_period_ns, 4) for r in history}
        if best_valid is not None:
            best_est = (
                round(best_valid.clock_period_ns - best_valid.setup_wns_ns, 4)
                if best_valid.setup_wns_ns is not None
                else best_valid.clock_period_ns
            )
            # Step halfway from best_valid toward best_est + tiny safety margin.
            target = round(best_est + max(0.0015, (best_valid.clock_period_ns - best_est) * 0.25), 4)
            if target >= best_valid.clock_period_ns or target in seen_clocks:
                target = round(best_valid.clock_period_ns - 0.003, 4)
        else:
            target = round(est_t_star + max(0.005, est_t_star * 0.015), 4)
            while target in seen_clocks:
                target = round(target + 0.005, 4)

        base["clock_period_ns"] = _clamp_param(profile, "clock_period_ns", target)
        return Proposal(
            params=base,
            rationale=f"Stage-aware exploitation: tighten clock to {base['clock_period_ns']} ns on best valid knobs.",
        )


STRATEGY_REGISTRY: dict[str, BenchmarkStrategy] = {
    "default_orfs": DefaultORFSStrategy(),
    "seeded_autotuner": SeededAutoTunerStrategy(),
    "no_llm_optimizer": NoLLMOptimizerStrategy(),
    "stage_aware_agent": StageAwareAgentStrategy(),
}


def get_strategy(name: str, *, rag_mode: str = "off") -> BenchmarkStrategy:
    if name in STRATEGY_REGISTRY:
        return STRATEGY_REGISTRY[name]
    if name == "llm_stage_agent":
        from pdagent.benchmarks.llm_strategy import LLMStageAgentStrategy

        return LLMStageAgentStrategy(rag_mode=rag_mode)
    if name in {"random_search", "autotuner_adapter", "gp_bo"}:
        from pdagent.optimization.optimizers import (
            AutoTunerAdapter,
            OptimizerBenchmarkStrategy,
            RandomOptimizer,
            SequentialGPBOOptimizer,
        )

        mapping = {
            "random_search": RandomOptimizer,
            "autotuner_adapter": AutoTunerAdapter,
            "gp_bo": SequentialGPBOOptimizer,
        }
        return OptimizerBenchmarkStrategy(mapping[name]())
    raise KeyError(
        f"Unknown benchmark strategy {name!r}. Available: "
        f"{sorted(list(STRATEGY_REGISTRY) + ['random_search', 'autotuner_adapter', 'gp_bo', 'llm_stage_agent'])}"
    )
