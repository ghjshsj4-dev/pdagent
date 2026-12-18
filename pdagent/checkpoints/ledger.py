"""Immutable ODB/SDC checkpoint ledger with atomic persistence and branching."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from typing import Any

from pdagent.execution.orfs_backend import StageExecutionResult, sha256_file


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


@dataclass(frozen=True)
class CheckpointRecord:
    checkpoint_id: str
    stage: str
    parent_checkpoint_id: str | None
    branch_id: str
    attempt_id: str
    platform: str
    design: str
    variant: str
    input_variant: str | None
    odb_path: str
    odb_sha256: str
    sdc_path: str | None
    sdc_sha256: str | None
    config_fingerprint: str
    fidelity: str
    is_full_foundry_signoff: bool
    metrics: dict[str, Any] = field(default_factory=dict)
    verification_status: str = "unverified"  # "passed" | "failed" | "unverified"
    archived: bool = False
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CheckpointRecord":
        return cls(**data)


@dataclass(frozen=True)
class BranchRecord:
    branch_id: str
    parent_branch_id: str | None
    parent_checkpoint_id: str | None
    reason: str
    status: str = "active"  # "active" | "rolled_back" | "superseded" | "rejected"
    label: str = ""
    is_golden: bool = False
    created_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BranchRecord":
        return cls(**data)


class CheckpointLedger:
    """Append-only, immutable ledger of stage checkpoints and rollback branches."""

    def __init__(self, ledger_path: Path) -> None:
        self.ledger_path = Path(ledger_path)
        self._checkpoints: dict[str, CheckpointRecord] = {}
        self._branches: dict[str, BranchRecord] = {}
        if self.ledger_path.exists():
            self._load()

    def _load(self) -> None:
        data = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        self._checkpoints = {
            c["checkpoint_id"]: CheckpointRecord.from_dict(c)
            for c in data.get("checkpoints", [])
        }
        self._branches = {
            b["branch_id"]: BranchRecord.from_dict(b)
            for b in data.get("branches", [])
        }

    def _save(self) -> None:
        atomic_write_json(
            self.ledger_path,
            {
                "schema_version": "1.0.0",
                "checkpoints": [c.to_dict() for c in self._checkpoints.values()],
                "branches": [b.to_dict() for b in self._branches.values()],
            },
        )

    def next_checkpoint_id(self, stage: str) -> str:
        return f"cp_{len(self._checkpoints) + 1:03d}_{stage}"

    def next_branch_id(self) -> str:
        return f"branch_{len(self._branches) + 1:03d}"

    def register_branch(self, branch: BranchRecord) -> BranchRecord:
        if branch.branch_id in self._branches:
            raise FileExistsError(f"Branch {branch.branch_id!r} already exists.")
        self._branches[branch.branch_id] = branch
        self._save()
        return branch

    def add_checkpoint(self, record: CheckpointRecord) -> CheckpointRecord:
        if record.checkpoint_id in self._checkpoints:
            raise FileExistsError(f"Checkpoint {record.checkpoint_id!r} is immutable.")
        if record.parent_checkpoint_id and record.parent_checkpoint_id not in self._checkpoints:
            raise KeyError(f"Unknown parent checkpoint: {record.parent_checkpoint_id!r}")
        self._checkpoints[record.checkpoint_id] = record
        self._save()
        return record

    def record_from_stage_result(
        self,
        *,
        result: StageExecutionResult,
        branch_id: str,
        attempt_id: str,
        parent_checkpoint_id: str | None = None,
        metrics: dict[str, Any] | None = None,
        verification_status: str = "unverified",
    ) -> CheckpointRecord:
        if result.status != "ok" or not result.odb_path or not result.odb_sha256:
            raise ValueError(f"Cannot checkpoint failed stage {result.stage!r}: {result.error}")
        rec = CheckpointRecord(
            checkpoint_id=self.next_checkpoint_id(result.stage),
            stage=result.stage,
            parent_checkpoint_id=parent_checkpoint_id,
            branch_id=branch_id,
            attempt_id=attempt_id,
            platform=result.platform,
            design=result.design,
            variant=result.variant,
            input_variant=result.input_variant,
            odb_path=result.odb_path,
            odb_sha256=result.odb_sha256,
            sdc_path=result.sdc_path,
            sdc_sha256=result.sdc_sha256,
            config_fingerprint=result.config_fingerprint,
            fidelity=result.fidelity,
            is_full_foundry_signoff=result.is_full_foundry_signoff,
            metrics=dict(metrics or {}),
            verification_status=verification_status,
        )
        return self.add_checkpoint(rec)

    def create_rollback_branch(
        self,
        *,
        from_checkpoint_id: str,
        parent_branch_id: str | None,
        reason: str,
    ) -> BranchRecord:
        if from_checkpoint_id not in self._checkpoints:
            raise KeyError(f"Cannot roll back to unknown checkpoint: {from_checkpoint_id!r}")
        br = BranchRecord(
            branch_id=self.next_branch_id(),
            parent_branch_id=parent_branch_id,
            parent_checkpoint_id=from_checkpoint_id,
            reason=reason,
            status="active",
        )
        return self.register_branch(br)

    def get_checkpoint(self, checkpoint_id: str) -> CheckpointRecord:
        if checkpoint_id not in self._checkpoints:
            raise KeyError(f"Checkpoint not found: {checkpoint_id!r}")
        return self._checkpoints[checkpoint_id]

    def list_checkpoints(self, branch_id: str | None = None) -> list[CheckpointRecord]:
        items = list(self._checkpoints.values())
        return [c for c in items if branch_id is None or c.branch_id == branch_id]

    def list_branches(self) -> list[BranchRecord]:
        return list(self._branches.values())

    def verify_checkpoint_integrity(self, checkpoint_id: str) -> tuple[bool, list[str]]:
        cp = self.get_checkpoint(checkpoint_id)
        errors: list[str] = []
        actual_odb = sha256_file(Path(cp.odb_path))
        if actual_odb != cp.odb_sha256:
            errors.append(f"ODB hash mismatch for {cp.checkpoint_id}")
        if cp.sdc_path and cp.sdc_sha256:
            actual_sdc = sha256_file(Path(cp.sdc_path))
            if actual_sdc != cp.sdc_sha256:
                errors.append(f"SDC hash mismatch for {cp.checkpoint_id}")
        return (len(errors) == 0), errors

    def set_verification_status(self, checkpoint_id: str, status: str) -> CheckpointRecord:
        if status not in ("unverified", "passed", "failed"):
            raise ValueError(f"Invalid verification status: {status!r}")
        cp = self.get_checkpoint(checkpoint_id)
        updated = CheckpointRecord.from_dict({**cp.to_dict(), "verification_status": status})
        self._checkpoints[checkpoint_id] = updated
        self._save()
        return updated

    def archive_checkpoint(self, checkpoint_id: str) -> CheckpointRecord:
        cp = self.get_checkpoint(checkpoint_id)
        updated = CheckpointRecord.from_dict({**cp.to_dict(), "archived": True})
        self._checkpoints[checkpoint_id] = updated
        self._save()
        return updated

    def promote_branch(self, branch_id: str) -> BranchRecord:
        if branch_id not in self._branches:
            raise KeyError(f"Branch not found: {branch_id!r}")
        for bid, br in list(self._branches.items()):
            self._branches[bid] = BranchRecord.from_dict({**br.to_dict(), "is_golden": bid == branch_id})
        self._save()
        return self._branches[branch_id]
