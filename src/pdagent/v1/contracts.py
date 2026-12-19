"""Typed contracts and AutonomyEnvelope for pdagent v1.0."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

STAGE_UI_NAMES: dict[str, str] = {
    "synth": "Synthesis",
    "floorplan": "Floorplan & PDN",
    "place": "Placement",
    "cts": "Clock tree",
    "route": "Routing",
    "finish": "Signoff",
}

ALWAYS_ASK_KINDS = frozenset({"sdc_patch", "eco", "gc", "promote", "oscillation", "config_edit"})


@dataclass
class AutonomyEnvelope:
    mode: str = "guided"  # "supervised" | "guided" | "autonomous"
    knob_bounds: dict[str, list[float]] = field(
        default_factory=lambda: {"CORE_UTILIZATION": [35.0, 75.0], "CORE_MARGIN": [1.0, 10.0], "PLACE_DENSITY_LB_ADDON": [0.0, 0.35]}
    )
    max_local_retries: int = 2
    max_rollbacks: int = 1
    max_attempts: int = 10

    @classmethod
    def for_mode(cls, mode: str) -> "AutonomyEnvelope":
        m = mode.lower().strip()
        if m == "supervised":
            return cls(mode="supervised", max_local_retries=0, max_rollbacks=0)
        if m == "autonomous":
            return cls(mode="autonomous", max_local_retries=2, max_rollbacks=2)
        return cls(mode="guided", max_local_retries=2, max_rollbacks=1)

    def is_inside(self, cs: "ChangeSet") -> tuple[bool, str]:
        if cs.kind in ALWAYS_ASK_KINDS:
            return False, f"Action kind {cs.kind!r} is on the always-ask list."
        if self.mode == "supervised":
            return False, "Supervised mode requires approval for every ChangeSet."
        if cs.kind == "rollback" and self.mode != "autonomous":
            return False, "Guided mode requires approval before rolling back to an earlier stage."
        for k, v in cs.params_delta.items():
            bounds = self.knob_bounds.get(k)
            if bounds is not None:
                fv = float(v)
                if fv < bounds[0] or fv > bounds[1]:
                    return False, f"{k}={fv} is outside envelope bounds [{bounds[0]}, {bounds[1]}]."
        return True, "inside_envelope"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class FlowPlan:
    plan_id: str
    goal: str
    design: str
    platform: str
    stages: list[str]
    knobs: dict[str, Any] = field(default_factory=dict)
    gates: list[dict[str, Any]] = field(default_factory=list)
    envelope: AutonomyEnvelope = field(default_factory=AutonomyEnvelope)
    status: str = "pending_approval"  # "pending_approval" | "approved" | "running" | "completed" | "stopped"
    planner_source: str = "deterministic"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stage_labels"] = [STAGE_UI_NAMES.get(s, s) for s in self.stages]
        return d


@dataclass
class Incident:
    incident_id: str
    attempt_id: str
    stage: str
    error_codes: list[str]
    log_refs: list[str]
    output_tail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RootCause:
    hypothesis: str
    category: str
    upstream_stage: str | None
    confidence: float
    evidence: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ChangeSet:
    change_id: str
    kind: str  # "retry" | "rollback" | "sdc_patch" | "eco" | "stop" | "escalate"
    target_stage: str | None
    base_checkpoint_id: str | None
    params_delta: dict[str, Any] = field(default_factory=dict)
    est_cost_stages: int = 1
    inside_envelope: bool = False
    rationale: str = ""
    status: str = "pending"  # "pending" | "approved" | "rejected" | "applied"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GateResult:
    gate: str
    status: str  # "pass" | "fail" | "not_reported"
    value: float | int | None
    threshold: str
    source: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
