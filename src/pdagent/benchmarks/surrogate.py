"""Deterministic physics-grounded surrogate evaluator for offline 4-way benchmarks."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any

from pdagent.design.profile import DesignProfile
from pdagent.metrics import evaluate_validity


@dataclass(frozen=True)
class _DesignPhysics:
    base_delay_ns: float
    optimal_util: float | None  # None when FLOORPLAN_DEF locks utilization (e.g. aes)
    optimal_density: float
    abc_delay_gain_ns: float  # Timing speedup when ABC_AREA=0 vs ABC_AREA=1
    base_area_um2: float
    base_power_w: float
    base_rss_mb: float
    base_duration_s: float
    drc_density_threshold: float
    drc_util_threshold: float
    hold_margin_ns: float


_PHYSICS_BY_DESIGN: dict[str, _DesignPhysics] = {
    "gcd_nangate45": _DesignPhysics(
        base_delay_ns=0.432,
        optimal_util=48.0,
        optimal_density=0.22,
        abc_delay_gain_ns=0.018,
        base_area_um2=980.0,
        base_power_w=0.0014,
        base_rss_mb=420.0,
        base_duration_s=18.5,
        drc_density_threshold=0.37,
        drc_util_threshold=78.0,
        hold_margin_ns=0.025,
    ),
    "aes_nangate45": _DesignPhysics(
        base_delay_ns=0.795,
        optimal_util=None,  # FLOORPLAN_DEF locked
        optimal_density=0.18,
        abc_delay_gain_ns=0.032,
        base_area_um2=38500.0,
        base_power_w=0.042,
        base_rss_mb=1850.0,
        base_duration_s=145.0,
        drc_density_threshold=0.34,
        drc_util_threshold=999.0,
        hold_margin_ns=0.018,
    ),
    "gcd_sky130hd": _DesignPhysics(
        base_delay_ns=1.240,
        optimal_util=44.0,
        optimal_density=0.19,
        abc_delay_gain_ns=0.055,
        base_area_um2=5400.0,
        base_power_w=0.0038,
        base_rss_mb=780.0,
        base_duration_s=42.0,
        drc_density_threshold=0.33,
        drc_util_threshold=72.0,
        hold_margin_ns=0.040,
    ),
}


def _deterministic_jitter(design_id: str, params: dict[str, Any], seed: int) -> float:
    payload = json.dumps({"d": design_id, "p": params, "s": seed}, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    # Map first 8 hex chars to [-1.0, +1.0]
    frac = int(digest[:8], 16) / float(0xFFFFFFFF)
    return (frac * 2.0) - 1.0


class SurrogateEvaluator:
    """Deterministic offline evaluator enforcing DesignProfile guards and fail-closed signoff."""

    def __init__(self, seed: int = 42) -> None:
        self.seed = int(seed)
        self._counter = 0

    def _physics_for(self, profile: DesignProfile) -> _DesignPhysics:
        if profile.id in _PHYSICS_BY_DESIGN:
            return _PHYSICS_BY_DESIGN[profile.id]
        return _DesignPhysics(
            base_delay_ns=round(profile.clock.default_period_ns * 1.05, 4),
            optimal_util=None if profile.has_floorplan_def else 48.0,
            optimal_density=0.20,
            abc_delay_gain_ns=round(profile.clock.default_period_ns * 0.04, 4),
            base_area_um2=2500.0,
            base_power_w=0.005,
            base_rss_mb=600.0,
            base_duration_s=30.0,
            drc_density_threshold=0.35,
            drc_util_threshold=75.0,
            hold_margin_ns=0.02,
        )

    def evaluate(
        self,
        profile: DesignProfile,
        params: dict[str, Any],
        *,
        strategy: str,
        trial_idx: int,
    ) -> dict[str, Any]:
        """Validate params against profile, simulate ORFS metrics, and apply fail-closed gates."""
        self._counter += 1
        run_id = f"surr_{profile.id}_{strategy}_t{trial_idx:02d}_{self._counter:03d}"

        # Enforce DesignProfile applicability & bounds (e.g. FLOORPLAN_DEF blocks CORE_UTILIZATION on aes).
        validated = profile.validate_params(params)

        phys = self._physics_for(profile)
        clk = float(validated["clock_period_ns"])
        density = float(
            validated.get(
                "PLACE_DENSITY_LB_ADDON",
                profile.parameters.defaults.get("PLACE_DENSITY_LB_ADDON", 0.20),
            )
        )
        abc_area = int(
            validated.get(
                "ABC_AREA",
                profile.parameters.defaults.get("ABC_AREA", 1),
            )
        )
        tns_pct = int(
            validated.get(
                "TNS_END_PERCENT",
                profile.parameters.defaults.get("TNS_END_PERCENT", 100),
            )
        )
        util: float | None = None
        if profile.is_param_applicable("CORE_UTILIZATION"):
            util = float(
                validated.get(
                    "CORE_UTILIZATION",
                    profile.parameters.defaults.get("CORE_UTILIZATION", 50),
                )
            )

        # Effective critical path delay model
        delay_ns = phys.base_delay_ns
        if abc_area == 0:
            delay_ns -= phys.abc_delay_gain_ns
        # Density effect: quadratic penalty away from optimal_density
        delay_ns += 0.35 * ((density - phys.optimal_density) ** 2)
        # Utilization effect (only when applicable)
        if util is not None and phys.optimal_util is not None:
            delay_ns += 0.000045 * ((util - phys.optimal_util) ** 2)
        # TNS_END_PERCENT mild timing recovery
        if tns_pct >= 80:
            delay_ns -= 0.004
        elif tns_pct < 30:
            delay_ns += 0.008

        # Deterministic tiny tool-noise jitter (±0.3% of base delay)
        jitter = _deterministic_jitter(profile.id, validated, self.seed) * (phys.base_delay_ns * 0.003)
        delay_ns = max(0.05, delay_ns + jitter)

        setup_wns = round(clk - delay_ns, 4)
        hold_wns = round(phys.hold_margin_ns - (0.015 if density > 0.36 else 0.0), 4)

        # Congestion-induced DRC and DRV errors at extreme density/utilization
        drc_errors = 0
        if density > phys.drc_density_threshold:
            drc_errors += int(round((density - phys.drc_density_threshold) * 120))
        if util is not None and util > phys.drc_util_threshold:
            drc_errors += int(round((util - phys.drc_util_threshold) * 3))

        drv_slew = 1 if (density > phys.drc_density_threshold + 0.015 or setup_wns < -0.25) else 0
        drv_cap = 1 if (util is not None and util > phys.drc_util_threshold + 2.0) else 0
        drv_fanout = 0
        drv_total = drv_slew + drv_cap + drv_fanout

        # Area and power trade-offs
        area_scale = 1.0 + (0.04 if abc_area == 0 else 0.0)
        if util is not None and phys.optimal_util is not None:
            area_scale *= (phys.optimal_util / max(util, 20.0)) ** 0.35
        core_area = round(phys.base_area_um2 * area_scale, 2)

        freq_ratio = profile.clock.default_period_ns / max(clk, 0.05)
        power_scale = (0.7 + 0.3 * freq_ratio) * (1.06 if abc_area == 0 else 1.0)
        power_w = round(phys.base_power_w * power_scale, 6)

        # Calibrated RSS & runtime model
        rss_mb = round(phys.base_rss_mb * (1.0 + 0.08 * (1 if abc_area == 0 else 0) + 0.02 * abs(jitter)), 2)
        duration_s = round(phys.base_duration_s * (1.0 + (0.12 if tns_pct >= 80 else 0.0)), 2)

        metrics = {
            "worst_slack_ns": setup_wns,
            "hold_slack_ns": hold_wns,
            "drc_errors": drc_errors,
            "drv_max_slew": drv_slew,
            "drv_max_cap": drv_cap,
            "drv_max_fanout": drv_fanout,
            "drv_total": drv_total,
            "drv_violations": drv_total,
            "flow_errors": 0,
            "fmax_mhz": round(1000.0 / clk, 2) if setup_wns >= 0.0 else round(1000.0 / delay_ns, 2),
            "core_area_um2": core_area,
            "power_total_w": power_w,
            "estimated_t_star_ns": round(delay_ns, 4),
        }

        # Fail-closed validity: V1 evaluate_validity + explicit DRC == 0
        validity = evaluate_validity("ok", metrics)
        reasons = list(validity["reasons"])
        if drc_errors != 0:
            reasons.append(f"drc_errors={drc_errors}")
        valid = bool(validity["valid"]) and drc_errors == 0

        return {
            "run_id": run_id,
            "status": "ok",
            "valid": valid,
            "validity_reasons": tuple(reasons),
            "clock_period_ns": clk,
            "params": dict(validated),
            "metrics": metrics,
            "duration_s": duration_s,
            "peak_rss_mb": rss_mb,
            "reused_upstream": False,
            "fidelity": "detailed_route",
        }
