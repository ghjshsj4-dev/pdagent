"""Stage-by-stage FlowSession coordinating MentalModel, CheckpointLedger, and ORFSBackend."""
from __future__ import annotations

from pathlib import Path
import os
import shutil
from typing import Any

from pdagent.checkpoints.ledger import BranchRecord, CheckpointLedger, CheckpointRecord
from pdagent.design.registry import resolve_profile
from pdagent.execution.orfs_backend import ORFSBackend, StageExecutionResult
from pdagent.execution.stage_catalog import STAGE_ORDER, get_stage_spec
from pdagent.session.mental_model import MentalModel


class FlowSession:
    """Persistent, checkpoint-driven Physical Design session for pdagent v0.9."""

    def __init__(
        self,
        session_dir: Path,
        mental_model: MentalModel,
        ledger: CheckpointLedger,
        backend: ORFSBackend | None = None,
    ) -> None:
        self.session_dir = Path(session_dir)
        self.mental_model = mental_model
        self.ledger = ledger
        self.backend = backend or ORFSBackend()

    @classmethod
    def create(
        cls,
        session_dir: Path,
        *,
        session_id: str,
        platform: str = "nangate45",
        design: str = "gcd",
        backend: ORFSBackend | None = None,
    ) -> "FlowSession":
        profile = resolve_profile(design=design, platform=platform)
        sdir = Path(session_dir)
        mm = MentalModel.create(
            session_dir=sdir,
            session_id=session_id,
            profile_id=f"{design}_{platform}",
            platform=platform,
            design=design,
            top_module=getattr(profile, "top_module", getattr(profile, "design", design)),
            has_macros=False,
            has_voltage_domains=False,
            has_power_grid=True,
        )
        ledger = CheckpointLedger(sdir / "checkpoints.json")
        ledger.register_branch(
            BranchRecord(
                branch_id="branch_001",
                parent_branch_id=None,
                parent_checkpoint_id=None,
                reason="initial_session",
                status="active",
            )
        )
        return cls(session_dir=sdir, mental_model=mm, ledger=ledger, backend=backend)

    @classmethod
    def load(cls, session_dir: Path, backend: ORFSBackend | None = None) -> "FlowSession":
        sdir = Path(session_dir)
        mm = MentalModel.load(sdir)
        ledger = CheckpointLedger(sdir / "checkpoints.json")
        return cls(session_dir=sdir, mental_model=mm, ledger=ledger, backend=backend)

    @property
    def active_branch_id(self) -> str:
        return str(self.mental_model.state["active_branch"]["branch_id"])

    def latest_checkpoint(self, stage: str | None = None) -> CheckpointRecord | None:
        stages = self.mental_model.state["stages"]
        if stage is not None:
            cp_id = stages[stage].get("accepted_checkpoint_id")
            return self.ledger.get_checkpoint(cp_id) if cp_id else None
        for st in reversed(STAGE_ORDER):
            cp_id = stages[st].get("accepted_checkpoint_id")
            if cp_id:
                return self.ledger.get_checkpoint(cp_id)
        return None

    def run_stage(
        self,
        *,
        stage: str,
        params: dict[str, Any] | None = None,
        parent_checkpoint_id: str | None = None,
        metrics: dict[str, Any] | None = None,
        timeout_s: int | None = None,
        verification_status: str = "unverified",
    ) -> tuple[StageExecutionResult, CheckpointRecord | None]:
        spec = get_stage_spec(stage)
        state = self.mental_model.state
        budget = state["execution_budget"]
        if budget["total_attempts_used"] >= budget["max_total_attempts"]:
            msg = f"Execution budget exhausted ({budget['total_attempts_used']}/{budget['max_total_attempts']})."
            self.mental_model.append_event("budget_exhausted", stage=stage, branch_id=self.active_branch_id, error=msg)
            return StageExecutionResult(stage=stage, platform=state["design"]["platform"], design=state["design"]["design"], variant="", input_variant=None, config_fingerprint="", command=[], returncode=1, status="budget_exhausted", duration_s=0.0, odb_path=None, odb_sha256=None, sdc_path=None, sdc_sha256=None, results_dir="", log_dir="", output_tail="", fidelity=spec.fidelity, is_full_foundry_signoff=False, error=msg), None

        # Resolve parent checkpoint for stages after synth.
        parent_cp: CheckpointRecord | None = None
        if parent_checkpoint_id:
            parent_cp = self.ledger.get_checkpoint(parent_checkpoint_id)
        elif spec.parent_stage is not None:
            parent_cp = self.latest_checkpoint(spec.parent_stage)
            if parent_cp is None:
                raise RuntimeError(
                    f"Cannot run stage {stage!r}: required parent stage {spec.parent_stage!r} has no accepted checkpoint."
                )

        attempt_num = len(state["attempts"]) + 1
        attempt_id = f"attempt_{attempt_num:03d}"
        branch_id = self.active_branch_id
        session_id = state["session_id"]
        variant = f"{session_id}_a{attempt_num:03d}"
        input_variant = None
        use_do_target = False
        if parent_cp is not None:
            src_dir = Path(parent_cp.odb_path).parent
            dest_dir = self.backend.orfs_flow / "results" / state["design"]["platform"] / state["design"]["design"] / variant
            dest_dir.mkdir(parents=True, exist_ok=True)
            if src_dir.is_dir():
                for src_file in src_dir.iterdir():
                    if src_file.is_file():
                        dst = dest_dir / src_file.name
                        if not dst.exists():
                            try:
                                os.link(src_file, dst)
                            except OSError:
                                shutil.copy2(src_file, dst)

        state["stages"][stage]["status"] = "running"
        state["stages"][stage]["last_attempt_id"] = attempt_id
        state["active_branch"]["current_stage"] = stage
        self.mental_model.save()
        self.mental_model.append_event(
            "stage_started",
            stage=stage,
            branch_id=branch_id,
            attempt_id=attempt_id,
            variant=variant,
            input_variant=input_variant,
        )

        res = self.backend.run_stage(
            stage=stage,
            platform=state["design"]["platform"],
            design=state["design"]["design"],
            variant=variant,
            params=params,
            input_variant=input_variant,
            use_do_target=use_do_target,
            timeout_s=timeout_s,
        )

        budget["total_attempts_used"] += 1
        attempt_record = {
            "attempt_id": attempt_id,
            "stage": stage,
            "branch_id": branch_id,
            "variant": variant,
            "input_variant": input_variant,
            "parent_checkpoint_id": parent_cp.checkpoint_id if parent_cp else None,
            "config_fingerprint": res.config_fingerprint,
            "status": res.status,
            "duration_s": res.duration_s,
            "error": res.error,
        }
        state["attempts"].append(attempt_record)

        cp: CheckpointRecord | None = None
        if res.status == "ok":
            cp = self.ledger.record_from_stage_result(
                result=res,
                branch_id=branch_id,
                attempt_id=attempt_id,
                parent_checkpoint_id=parent_cp.checkpoint_id if parent_cp else None,
                metrics=metrics or {},
                verification_status=verification_status,
            )
            state["stages"][stage].update({
                "status": "passed",
                "accepted_checkpoint_id": cp.checkpoint_id,
                "duration_s": res.duration_s,
                "metrics": dict(metrics or {}),
                "error": None,
            })
            self.mental_model.save()
            self.mental_model.append_event(
                "checkpoint_created",
                stage=stage,
                branch_id=branch_id,
                attempt_id=attempt_id,
                checkpoint_id=cp.checkpoint_id,
                odb_sha256=cp.odb_sha256,
                parent_checkpoint_id=parent_cp.checkpoint_id if parent_cp else None,
                config_fingerprint=res.config_fingerprint,
            )
        else:
            state["stages"][stage].update({
                "status": "failed",
                "duration_s": res.duration_s,
                "error": res.error,
            })
            self.mental_model.save()
            self.mental_model.append_event(
                "stage_failed",
                stage=stage,
                branch_id=branch_id,
                attempt_id=attempt_id,
                error=res.error,
                parent_checkpoint_id=parent_cp.checkpoint_id if parent_cp else None,
                config_fingerprint=res.config_fingerprint,
            )
        return res, cp

    def rollback_to_checkpoint(self, checkpoint_id: str, *, reason: str) -> BranchRecord:
        """Create a new child branch rooted at an earlier checkpoint without mutating history."""
        target_cp = self.ledger.get_checkpoint(checkpoint_id)
        old_branch_id = self.active_branch_id
        new_branch = self.ledger.create_rollback_branch(
            from_checkpoint_id=checkpoint_id,
            parent_branch_id=old_branch_id,
            reason=reason,
        )
        state = self.mental_model.state
        target_idx = STAGE_ORDER.index(target_cp.stage)
        for idx, st in enumerate(STAGE_ORDER):
            if idx == target_idx:
                state["stages"][st]["status"] = "passed"
                state["stages"][st]["accepted_checkpoint_id"] = target_cp.checkpoint_id
                state["stages"][st]["error"] = None
            elif idx > target_idx:
                state["stages"][st]["status"] = "not_started"
                state["stages"][st]["accepted_checkpoint_id"] = None
                state["stages"][st]["error"] = None

        state["active_branch"] = {
            "branch_id": new_branch.branch_id,
            "current_stage": target_cp.stage,
            "parent_branch_id": old_branch_id,
            "parent_checkpoint_id": target_cp.checkpoint_id,
        }
        state["execution_budget"]["global_rollbacks_used"] += 1
        self.mental_model.save()
        self.mental_model.append_event(
            "rollback_created",
            branch_id=new_branch.branch_id,
            parent_branch_id=old_branch_id,
            parent_checkpoint_id=target_cp.checkpoint_id,
            reason=reason,
        )
        return new_branch
