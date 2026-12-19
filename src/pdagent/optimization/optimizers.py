"""Sequential optimizers: Random, AutoTunerAdapter, and Sequential GP-BO."""

from __future__ import annotations

from dataclasses import dataclass
import random
import shutil
from typing import Any

from pdagent.benchmarks.schema import TrialRecord
from pdagent.benchmarks.strategies import Proposal
from pdagent.design.profile import DesignProfile
from pdagent.optimization.gp_bo import GaussianProcessRegressor, maximize_ei
from pdagent.optimization.space import SearchSpace


@dataclass(frozen=True)
class OptimizationSuggestion:
    params: dict[str, Any]
    acquisition_value: float | None = None
    rationale: str = ""


def _trial_objective_score(rec: TrialRecord) -> float:
    """Feasibility-aware scalar objective (higher is better) for sequential optimizers.

    Valid closing runs receive their exact Fmax (MHz) + 5000 bonus so any valid run
    strictly dominates invalid runs while infeasible runs still expose a smooth
    slack-guided gradient toward the feasible boundary.
    """
    if rec.valid and rec.clock_period_ns > 0:
        return 5000.0 + (1000.0 / rec.clock_period_ns)

    # Smooth slack-guided proxy for infeasible runs
    if rec.setup_wns_ns is not None:
        est_t_star = max(0.05, rec.clock_period_ns - rec.setup_wns_ns)
        # Penalize distance from est_t_star + DRC/DRV violations
        slack_penalty = abs(min(0.0, rec.setup_wns_ns)) * 1200.0
        drc_penalty = float(rec.drc_errors or 0) * 50.0 + float(rec.drv_violations or 0) * 150.0
        return (1000.0 / est_t_star) - slack_penalty - drc_penalty
    return -1000.0


class RandomOptimizer:
    """Seeded uniform random search over a profile-constrained SearchSpace."""

    name = "random_search"

    def suggest(
        self,
        space: SearchSpace,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> OptimizationSuggestion:
        vec = space.sample_uniform(rng)
        params = space.decode(vec)
        return OptimizationSuggestion(
            params=params,
            acquisition_value=None,
            rationale=f"Random uniform sample #{trial_idx}/{budget} over {space.ndim}D profile space.",
        )


class AutoTunerAdapter:
    """ORFS AutoTuner config exporter + seeded TPE-style sequential proposer."""

    name = "autotuner_adapter"

    @staticmethod
    def detect_orfs_autotuner() -> str | None:
        """Return path to ORFS AutoTuner executable if available in environment."""
        return shutil.which("autotuner")

    @staticmethod
    def export_autotuner_config(profile: DesignProfile) -> dict[str, Any]:
        """Export an ORFS AutoTuner-compatible JSON config dict respecting profile guards."""
        space = SearchSpace.from_profile(profile)
        cfg: dict[str, Any] = {}
        for dim in space.dims:
            if dim.name == "clock_period_ns":
                cfg["_SDC_CLK_PERIOD"] = {
                    "type": "float",
                    "minmax": [dim.low, dim.high],
                    "step": round((dim.high - dim.low) / 20.0, 4),
                }
            elif dim.kind == "binary":
                cfg[dim.name] = {"type": "int", "minmax": [0, 1], "step": 1}
            elif dim.kind == "int":
                cfg[dim.name] = {
                    "type": "int",
                    "minmax": [int(dim.low), int(dim.high)],
                    "step": 1,
                }
            else:
                cfg[dim.name] = {
                    "type": "float",
                    "minmax": [dim.low, dim.high],
                    "step": 0.01,
                }
        return {
            "design": profile.design,
            "platform": profile.platform,
            "config_mk": profile.config_mk,
            "parameters": cfg,
            "excluded_parameters": dict(profile.parameters.inapplicable_reasons),
        }

    def suggest(
        self,
        space: SearchSpace,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> OptimizationSuggestion:
        # Warmup: first 2 trials explore globally with stratified clock buckets.
        if len(history) < 2:
            vec = space.sample_uniform(rng)
            if space.dims and space.dims[0].name == "clock_period_ns":
                vec[0] = 0.25 + 0.50 * len(history) + rng.uniform(-0.08, 0.08)
                vec[0] = min(max(vec[0], 0.0), 1.0)
            params = space.decode(vec)
            return OptimizationSuggestion(
                params=params,
                rationale=f"AutoTunerAdapter warmup sample #{trial_idx}/{budget}.",
            )

        # TPE-style good-quantile local refinement around top observed trial.
        scored = sorted(
            ((_trial_objective_score(r), r) for r in history),
            key=lambda pair: pair[0],
            reverse=True,
        )
        top_k = max(1, len(scored) // 2)
        anchor_rec = rng.choice([r for _, r in scored[:top_k]])
        anchor_vec = space.encode(anchor_rec.params)

        # If we have a setup_wns_ns reading, bias clock dimension toward estimated T* + margin.
        vec = [min(max(v + rng.gauss(0.0, 0.12), 0.0), 1.0) for v in anchor_vec]
        if anchor_rec.setup_wns_ns is not None and space.dims and space.dims[0].name == "clock_period_ns":
            est_t = anchor_rec.clock_period_ns - anchor_rec.setup_wns_ns
            target_clk = est_t + max(0.004, est_t * 0.01)
            vec[0] = space.dims[0].encode(target_clk)

        params = space.decode(vec)
        return OptimizationSuggestion(
            params=params,
            rationale=f"AutoTunerAdapter TPE-guided local refinement around {anchor_rec.run_id}.",
        )


class SequentialGPBOOptimizer:
    """Sequential Gaussian Process Bayesian Optimization with Expected Improvement."""

    name = "gp_bo"

    def __init__(self, *, lengthscale: float = 0.35, n_candidates: int = 256) -> None:
        self.lengthscale = float(lengthscale)
        self.n_candidates = int(n_candidates)

    def suggest(
        self,
        space: SearchSpace,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> OptimizationSuggestion:
        # 2-point empirical warm start: Trial 1 uses profile default ABC_AREA;
        # Trial 2 flips ABC_AREA to the opposite mode so GP-BO observes both 0 and 1 empirically.
        if len(history) == 0:
            vec = [0.55 if d.name == "clock_period_ns" else 0.5 for d in space.dims]
            for i, d in enumerate(space.dims):
                if d.name == "ABC_AREA":
                    vec[i] = d.encode(d.default)
                elif d.name == "TNS_END_PERCENT":
                    vec[i] = 1.0
            params = space.decode(vec)
            return OptimizationSuggestion(
                params=params,
                acquisition_value=None,
                rationale="GP-BO warm-start #1: profile-default ABC_AREA midpoint probe.",
            )

        if len(history) == 1:
            first = history[0]
            vec = space.encode(first.params)
            if first.setup_wns_ns is not None and space.dims and space.dims[0].name == "clock_period_ns":
                est_t = first.clock_period_ns - first.setup_wns_ns
                vec[0] = space.dims[0].encode(est_t + max(0.005, est_t * 0.015))
            # Flip ABC_AREA empirically and perturb continuous knobs for GP gradient diversity
            for i, d in enumerate(space.dims):
                if d.name == "ABC_AREA":
                    vec[i] = 0.0 if vec[i] >= 0.5 else 1.0
                elif d.name not in {"clock_period_ns", "TNS_END_PERCENT"}:
                    vec[i] = min(max(vec[i] + rng.uniform(-0.15, 0.15), 0.0), 1.0)
            params = space.decode(vec)
            return OptimizationSuggestion(
                params=params,
                acquisition_value=None,
                rationale="GP-BO warm-start #2: opposite ABC_AREA + slack-guided boundary probe.",
            )

        # Fit exact GP over all observed trials and maximize Expected Improvement.
        X = [space.encode(r.params) for r in history]
        y = [_trial_objective_score(r) for r in history]
        gp = GaussianProcessRegressor(lengthscale=self.lengthscale)
        gp.fit(X, y)

        best_y = max(y)
        top_indices = sorted(range(len(y)), key=lambda i: y[i], reverse=True)[:2]
        anchors = [X[i] for i in top_indices]
        # Add slack-guided anchor for the best valid (or closest) run so EI searches near T*.
        best_rec = history[top_indices[0]]
        if best_rec.setup_wns_ns is not None and space.dims and space.dims[0].name == "clock_period_ns":
            slack_anchor = list(X[top_indices[0]])
            est_t = best_rec.clock_period_ns - best_rec.setup_wns_ns
            slack_anchor[0] = space.dims[0].encode(est_t + max(0.002, est_t * 0.006))
            anchors.append(slack_anchor)

        best_vec, ei_val = maximize_ei(
            gp,
            ndim=space.ndim,
            best_y=best_y,
            rng=rng,
            n_candidates=self.n_candidates,
            anchor_vectors=anchors,
            xi=0.01,
        )
        params = space.decode(best_vec)
        return OptimizationSuggestion(
            params=params,
            acquisition_value=ei_val,
            rationale=f"GP-BO (RBF+EI={ei_val:.4f}) proposal #{trial_idx}/{budget}.",
        )


class OptimizerBenchmarkStrategy:
    """Adapts any Phase 2 SequentialOptimizer into a Phase 1 BenchmarkStrategy."""

    def __init__(self, optimizer: RandomOptimizer | AutoTunerAdapter | SequentialGPBOOptimizer) -> None:
        self.optimizer = optimizer
        self.name = optimizer.name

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
        space = SearchSpace.from_profile(profile)
        sugg = self.optimizer.suggest(space, history, trial_idx, budget, rng)
        return Proposal(params=sugg.params, rationale=sugg.rationale)
