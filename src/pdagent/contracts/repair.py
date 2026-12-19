"""Typed repair contracts for Phase 4 Diagnosis & Verified Repair."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pdagent.contracts.core import ExecutionReceipt, SignoffVerification, StageName


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class RepairKind(str, Enum):
    LOCAL_RETRY = "local_retry"
    UPSTREAM_ROLLBACK = "upstream_rollback"
    ECO_REPAIR = "eco_repair"
    ESCALATE = "escalate"


@dataclass(frozen=True)
class RepairProposal:
    repair_id: str
    design_id: str
    failed_stage: StageName
    target_stage: StageName | None
    kind: RepairKind
    failure_code: str
    category: str
    params_delta: dict[str, Any] = field(default_factory=dict)
    proposed_params: dict[str, Any] = field(default_factory=dict)
    requires_hitl: bool = True
    rationale: str = ""
    evidence: tuple[str, ...] = ()
    skill_name: str | None = None
    base_checkpoint_id: str | None = None
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["failed_stage"] = self.failed_stage.value
        d["target_stage"] = self.target_stage.value if self.target_stage else None
        d["kind"] = self.kind.value
        return d


@dataclass(frozen=True)
class RepairOutcome:
    repair_id: str
    applied: bool
    verified: bool
    rolled_back: bool
    rollback_checkpoint_id: str | None = None
    blocked_by: str | None = None  # None | "escalate" | "policy" | "oscillation" | "hitl" | "budget"
    receipt: ExecutionReceipt | None = None
    verification: SignoffVerification | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "repair_id": self.repair_id,
            "applied": self.applied,
            "verified": self.verified,
            "rolled_back": self.rolled_back,
            "rollback_checkpoint_id": self.rollback_checkpoint_id,
            "blocked_by": self.blocked_by,
            "receipt": self.receipt.to_dict() if self.receipt else None,
            "verification": self.verification.to_dict() if self.verification else None,
            "reason": self.reason,
        }
