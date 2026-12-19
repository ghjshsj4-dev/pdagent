"""Typed V2 core contracts for the 8-step PDAgent execution loop.

Loop:
  1. Propose -> ExperimentProposal
  2. Policy Validate -> PolicyValidationResult
  3. Prioritize -> PrioritizedProposal
  4. HITL Approve -> HITLApproval
  5. Execute -> ExecutionReceipt
  6. Fail-Closed Verify -> SignoffVerification
  7. Record Manifest / Checkpoint (via CheckpointLedger + Manifest)
  8. Judge Decide -> JudgeDecision
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class StageName(str, Enum):
    SYNTH = "synth"
    FLOORPLAN = "floorplan"
    PLACE = "place"
    CTS = "cts"
    ROUTE = "route"
    FINISH = "finish"


class ProposalSource(str, Enum):
    RANDOM = "random"
    AUTOTUNER = "autotuner"
    GP_BO = "gp_bo"
    NO_LLM = "no_llm"
    STAGE_AGENT = "stage_agent"
    DIAGNOSTICIAN = "diagnostician"
    HUMAN = "human"


class JudgeAction(str, Enum):
    ADVANCE = "advance"
    BRANCH = "branch"
    RETRY = "retry"
    ROLLBACK = "rollback"
    ACCEPT = "accept"
    STOP = "stop"


@dataclass(frozen=True)
class ExperimentProposal:
    proposal_id: str
    design_id: str
    stage: StageName
    params: dict[str, Any]
    source: ProposalSource
    rationale: str = ""
    parent_checkpoint_id: str | None = None
    expected_fmax_mhz: float | None = None
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stage"] = self.stage.value
        d["source"] = self.source.value
        return d


@dataclass(frozen=True)
class PolicyValidationResult:
    proposal_id: str
    approved: bool
    sanitized_params: dict[str, Any]
    violations: tuple[str, ...] = ()
    tier: str = "W1"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PrioritizedProposal:
    proposal: ExperimentProposal
    priority_score: float
    acquisition_value: float | None = None
    reusable_stage: str | None = None
    reusable_checkpoint_id: str | None = None
    stages_skipped: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "proposal": self.proposal.to_dict(),
            "priority_score": self.priority_score,
            "acquisition_value": self.acquisition_value,
            "reusable_stage": self.reusable_stage,
            "reusable_checkpoint_id": self.reusable_checkpoint_id,
            "stages_skipped": list(self.stages_skipped),
        }


@dataclass(frozen=True)
class HITLApproval:
    proposal_id: str
    approved: bool
    approver: str = "human"
    reason: str = ""
    timestamp_utc: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExecutionReceipt:
    run_id: str
    proposal_id: str
    design_id: str
    stage: StageName
    status: str  # "ok" | "failed" | "timeout"
    duration_s: float
    peak_rss_mb: float
    reused_upstream_stage: str | None = None
    reused_checkpoint_id: str | None = None
    odb_sha256: str | None = None
    sdc_sha256: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stage"] = self.stage.value
        return d


@dataclass(frozen=True)
class SignoffVerification:
    run_id: str
    status: str  # "passed" | "failed" | "unverified" (strictly fail-closed)
    reasons: tuple[str, ...]
    fidelity: str = "detailed_route"
    setup_wns_ns: float | None = None
    hold_wns_ns: float | None = None
    drc_errors: int | None = None
    drv_violations: int | None = None

    @property
    def passed(self) -> bool:
        return self.status == "passed"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class JudgeDecision:
    action: JudgeAction
    target_stage: StageName | None = None
    selected_checkpoint_id: str | None = None
    reason: str = ""
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["action"] = self.action.value
        d["target_stage"] = self.target_stage.value if self.target_stage else None
        return d
