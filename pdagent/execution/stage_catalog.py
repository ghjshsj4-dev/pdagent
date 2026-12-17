"""Verified ORFS stage definitions and Make-variable sanitization for pdagent v0.9."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

OPENROAD_BIN = Path("/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad")

# Allowed ORFS Make variables that may be passed on the `make` command line.
ALLOWED_MAKE_VARS: frozenset[str] = frozenset({
    "CORE_UTILIZATION",
    "CORE_ASPECT_RATIO",
    "CORE_MARGIN",
    "PLACE_DENSITY",
    "PLACE_DENSITY_LB_ADDON",
    "ABC_AREA",
    "TNS_END_PERCENT",
    "SDC_FILE",
    "CTS_CLUSTER_SIZE",
    "CTS_CLUSTER_DIAMETER",
    "ROUTING_LAYER_ADJUSTMENT",
    "MIN_ROUTING_LAYER",
    "MAX_ROUTING_LAYER",
    "SKIP_REPORT_METRICS",
    "REMOVE_ABC_BUFFERS",
})

# Characters that Make or shells could evaluate or split on.
_UNSAFE_VALUE_RE = re.compile(r"[\$`\\;|&<>!\n\r\t\x00]")
_VAR_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")
_SAFE_VARIANT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")


@dataclass(frozen=True)
class StageSpec:
    name: str
    make_target: str
    parent_stage: str | None
    odb_filename: str
    sdc_filename: str
    primary_log: str
    fidelity: str
    default_timeout_s: int
    is_full_foundry_signoff: bool = False


STAGES: dict[str, StageSpec] = {
    "synth": StageSpec(
        name="synth",
        make_target="synth",
        parent_stage=None,
        odb_filename="1_synth.odb",
        sdc_filename="1_synth.sdc",
        primary_log="1_1_yosys.log",
        fidelity="synthesis_estimate",
        default_timeout_s=300,
    ),
    "floorplan": StageSpec(
        name="floorplan",
        make_target="floorplan",
        parent_stage="synth",
        odb_filename="2_floorplan.odb",
        sdc_filename="2_floorplan.sdc",
        primary_log="2_1_floorplan.log",
        fidelity="floorplan_estimate",
        default_timeout_s=300,
    ),
    "place": StageSpec(
        name="place",
        make_target="place",
        parent_stage="floorplan",
        odb_filename="3_place.odb",
        sdc_filename="3_place.sdc",
        primary_log="3_5_place_dp.log",
        fidelity="placement_estimate",
        default_timeout_s=600,
    ),
    "cts": StageSpec(
        name="cts",
        make_target="cts",
        parent_stage="place",
        odb_filename="4_cts.odb",
        sdc_filename="4_cts.sdc",
        primary_log="4_1_cts.log",
        fidelity="cts_estimate",
        default_timeout_s=600,
    ),
    "route": StageSpec(
        name="route",
        make_target="route",
        parent_stage="cts",
        odb_filename="5_route.odb",
        sdc_filename="5_route.sdc",
        primary_log="5_2_route.log",
        fidelity="detailed_route",
        default_timeout_s=1800,
    ),
    "finish": StageSpec(
        name="finish",
        make_target="finish",
        parent_stage="route",
        odb_filename="6_final.odb",
        sdc_filename="6_final.sdc",
        primary_log="6_report.log",
        fidelity="detailed_route",
        default_timeout_s=600,
        is_full_foundry_signoff=False,
    ),
}

STAGE_ORDER: tuple[str, ...] = ("synth", "floorplan", "place", "cts", "route", "finish")


def get_stage_spec(stage: str) -> StageSpec:
    if stage not in STAGES:
        raise ValueError(f"Unknown ORFS stage {stage!r}. Allowed: {list(STAGE_ORDER)}")
    return STAGES[stage]


def validate_variant_name(variant: str) -> str:
    if not isinstance(variant, str) or not _SAFE_VARIANT_RE.match(variant):
        raise ValueError(f"Invalid FLOW_VARIANT name: {variant!r}")
    return variant


def sanitize_make_params(params: dict[str, Any] | None) -> dict[str, str]:
    """Validate Make variable names against whitelist and reject Make/shell metacharacters."""
    if not params:
        return {}
    clean: dict[str, str] = {}
    for key, raw_val in sorted(params.items()):
        if not isinstance(key, str) or not _VAR_NAME_RE.match(key):
            raise ValueError(f"Invalid Make variable name: {key!r}")
        if key not in ALLOWED_MAKE_VARS:
            raise ValueError(f"Make variable {key!r} is not in ALLOWED_MAKE_VARS")
        if raw_val is None or isinstance(raw_val, bool):
            raise ValueError(f"Make variable {key!r} has invalid value: {raw_val!r}")
        val_str = str(raw_val).strip()
        if not val_str or _UNSAFE_VALUE_RE.search(val_str):
            raise ValueError(f"Unsafe characters in Make variable {key!r}: {val_str!r}")
        clean[key] = val_str
    return clean
