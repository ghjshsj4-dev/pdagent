"""Deterministic StageSkillSpec definitions for all 6 ORFS physical design stages."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pdagent.design.profile import DesignProfile
from pdagent.execution.stage_catalog import STAGE_ORDER


@dataclass(frozen=True)
class StageSkillSpec:
    stage: str
    skill_name: str
    owned_knobs: tuple[str, ...]
    mandatory_metrics: tuple[str, ...]
    primary_objective: str
    failure_signatures: tuple[str, ...]
    remediation_hints: tuple[str, ...]

    def applicable_knobs(self, profile: DesignProfile) -> tuple[str, ...]:
        return tuple(k for k in self.owned_knobs if profile.is_param_applicable(k))

    def skill_md_path(self) -> Path:
        return Path(__file__).resolve().parent / self.skill_name / "SKILL.md"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


STAGE_SKILL_SPECS: dict[str, StageSkillSpec] = {
    "synth": StageSkillSpec(
        stage="synth",
        skill_name="stage-synth",
        owned_knobs=("clock_period_ns", "ABC_AREA", "REMOVE_ABC_BUFFERS"),
        mandatory_metrics=("worst_slack_ns",),
        primary_objective="Minimize critical-path logic depth and cell delay while keeping area bounded.",
        failure_signatures=("YOSYS", "ABC", "SYNTH"),
        remediation_hints=(
            "Switch ABC_AREA=0 for delay-oriented synthesis when setup WNS is negative.",
            "Relax clock_period_ns if logic depth exceeds target period.",
        ),
    ),
    "floorplan": StageSkillSpec(
        stage="floorplan",
        skill_name="stage-floorplan",
        owned_knobs=("CORE_UTILIZATION", "CORE_ASPECT_RATIO", "CORE_MARGIN"),
        mandatory_metrics=("core_area_um2",),
        primary_objective="Establish congestion-free die/core geometry respecting FLOORPLAN_DEF guards.",
        failure_signatures=("PDN-0006", "IFP-0001", "MPL-0020"),
        remediation_hints=(
            "Lower CORE_UTILIZATION only when FLOORPLAN_DEF is not active.",
            "Escalate PDN-0006 power-grid failures instead of blindly dropping utilization.",
        ),
    ),
    "place": StageSkillSpec(
        stage="place",
        skill_name="stage-place",
        owned_knobs=("PLACE_DENSITY_LB_ADDON", "PLACE_DENSITY", "TNS_END_PERCENT"),
        mandatory_metrics=("worst_slack_ns", "drv_total"),
        primary_objective="Balance wirelength timing closure against placement congestion and slew/cap DRVs.",
        failure_signatures=("DPL-0033", "GPL-0302", "RSZ-0062"),
        remediation_hints=(
            "Reduce PLACE_DENSITY_LB_ADDON when detailed placement or DRV violations occur.",
            "Keep TNS_END_PERCENT=100 for aggressive setup recovery when runtime permits.",
        ),
    ),
    "cts": StageSkillSpec(
        stage="cts",
        skill_name="stage-cts",
        owned_knobs=("CTS_CLUSTER_SIZE", "CTS_CLUSTER_DIAMETER"),
        mandatory_metrics=("worst_slack_ns", "hold_slack_ns"),
        primary_objective="Minimize clock skew and insertion delay without introducing hold violations.",
        failure_signatures=("CTS-0010", "CTS-0083"),
        remediation_hints=(
            "Tune clock tree clustering only after placement timing is stable.",
            "Verify both setup and hold slack after clock tree insertion.",
        ),
    ),
    "route": StageSkillSpec(
        stage="route",
        skill_name="stage-route",
        owned_knobs=("ROUTING_LAYER_ADJUSTMENT", "MIN_ROUTING_LAYER", "MAX_ROUTING_LAYER"),
        mandatory_metrics=("drc_errors", "worst_slack_ns"),
        primary_objective="Achieve zero routing DRC violations with clean post-route timing.",
        failure_signatures=("GRT-0118", "GRT-0119", "DRT-0305"),
        remediation_hints=(
            "On GRT-0118 routing congestion, roll back to place/floorplan to relax density or utilization.",
            "Never accept nonzero detailedroute__route__drc_errors as passing.",
        ),
    ),
    "finish": StageSkillSpec(
        stage="finish",
        skill_name="stage-finish",
        owned_knobs=("clock_period_ns", "ABC_AREA", "CORE_UTILIZATION", "PLACE_DENSITY_LB_ADDON", "TNS_END_PERCENT"),
        mandatory_metrics=("worst_slack_ns", "hold_slack_ns", "drc_errors", "drv_total"),
        primary_objective="Fail-closed signoff verification across Setup WNS, Hold WNS, DRC==0, and DRV==0.",
        failure_signatures=("STA-2141", "FIN-0001"),
        remediation_hints=(
            "Require all mandatory signoff metrics present; missing metrics return 'unverified'.",
            "Target clock_period_ns from observed T* + safety margin once DRC and DRV are zero.",
        ),
    ),
}


def get_stage_skill_spec(stage: str) -> StageSkillSpec:
    if stage not in STAGE_SKILL_SPECS:
        raise ValueError(f"Unknown stage {stage!r}. Expected one of {STAGE_ORDER}")
    return STAGE_SKILL_SPECS[stage]


def list_stage_skill_specs() -> tuple[StageSkillSpec, ...]:
    return tuple(STAGE_SKILL_SPECS[s] for s in STAGE_ORDER)
