"""Diagnosis & Verified Repair engine with policy/HITL gates, oscillation guard, and rollback."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from pdagent.benchmarks.harness import EvaluatorProtocol
from pdagent.contracts.core import (
    ExecutionReceipt,
    HITLApproval,
    StageName,
)
from pdagent.contracts.repair import RepairKind, RepairOutcome, RepairProposal
from pdagent.correction import OscillationDetector, classify_failure
from pdagent.design.profile import DesignProfile
from pdagent.orchestrator.judge import verify_fail_closed
from pdagent.v1.diagnostician import extract_error_lines, load_error_skill

_ESCALATE_ONLY_CODES: frozenset[str] = frozenset({"PDN-0006", "MPL-0020", "STA-2141"})


def _params_fingerprint(params: dict[str, Any]) -> str:
    raw = json.dumps(params, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def _clamp_param(profile: DesignProfile, key: str, value: float) -> Any:
    lo, hi = profile.parameters.bounds.get(key, (value, value))
    clamped = min(max(value, lo), hi)
    if key in {"CORE_UTILIZATION", "ABC_AREA", "TNS_END_PERCENT"}:
        return int(round(clamped))
    return round(clamped, 4)


class DiagnosisRepairEngine:
    """Proposes typed, profile-guarded repairs and executes them with fail-closed verification."""

    def __init__(
        self,
        *,
        oscillation_detector: OscillationDetector | None = None,
        max_repairs: int = 3,
    ) -> None:
        self.oscillation_detector = oscillation_detector or OscillationDetector()
        self.max_repairs = int(max_repairs)
        self._repairs_attempted = 0
        self._proposal_seq = 0

    @property
    def repairs_attempted(self) -> int:
        return self._repairs_attempted

    def _next_repair_id(self) -> str:
        self._proposal_seq += 1
        return f"rep_{self._proposal_seq:03d}"

    def _osc_key(self, proposal: RepairProposal) -> str:
        target = proposal.target_stage.value if proposal.target_stage else proposal.failed_stage.value
        return self.oscillation_detector.fingerprint(
            proposal.base_checkpoint_id,
            target,
            _params_fingerprint(proposal.proposed_params),
        )

    def propose_repairs(
        self,
        profile: DesignProfile,
        *,
        failed_stage: StageName | str,
        current_params: dict[str, Any],
        log_text: str = "",
        log_dir: str | None = None,
        metrics: dict[str, Any] | None = None,
        base_checkpoint_id: str | None = None,
    ) -> tuple[RepairProposal, ...]:
        """Diagnose a stage failure or signoff violation and return ranked RepairProposals."""
        stage_enum = StageName(failed_stage) if isinstance(failed_stage, str) else failed_stage
        fc = classify_failure(stage_enum.value, log_text, log_dir=log_dir)
        skill = load_error_skill(fc.code)
        skill_name = str(skill["name"]) if skill else None
        ev = tuple(extract_error_lines(stage_enum.value, log_dir, log_text))
        m = dict(metrics or {})

        # Escalate-only root causes never propose automatic utilization/density tweaks.
        if fc.code in _ESCALATE_ONLY_CODES:
            return (
                RepairProposal(
                    repair_id=self._next_repair_id(),
                    design_id=profile.id,
                    failed_stage=stage_enum,
                    target_stage=StageName(fc.upstream_root_cause_stage) if fc.upstream_root_cause_stage else None,
                    kind=RepairKind.ESCALATE,
                    failure_code=fc.code,
                    category=fc.category,
                    params_delta={},
                    proposed_params=dict(current_params),
                    requires_hitl=True,
                    rationale=f"{fc.code} ({fc.category}) requires targeted human review, not automatic knob tuning.",
                    evidence=ev,
                    skill_name=skill_name,
                    base_checkpoint_id=base_checkpoint_id,
                ),
            )

        proposals: list[RepairProposal] = []
        base_params = dict(current_params)
        if "clock_period_ns" not in base_params:
            base_params["clock_period_ns"] = profile.clock.default_period_ns

        drc_errors = int(m.get("drc_errors") or 0)
        drv_violations = int(m.get("drv_total", m.get("drv_violations")) or 0)
        setup_wns = m.get("worst_slack_ns")

        # 1. Routing congestion (GRT-0118) or DRC/DRV congestion failure
        if fc.code == "GRT-0118" or drc_errors > 0 or drv_violations > 0:
            code_label = fc.code if fc.code != "UNKNOWN" else "CONGESTION_DRC"
            if profile.is_param_applicable("PLACE_DENSITY_LB_ADDON"):
                cur_d = float(base_params.get("PLACE_DENSITY_LB_ADDON", profile.parameters.defaults.get("PLACE_DENSITY_LB_ADDON", 0.20)))
                new_d = _clamp_param(profile, "PLACE_DENSITY_LB_ADDON", cur_d - 0.08)
                cand = dict(base_params, PLACE_DENSITY_LB_ADDON=new_d)
                proposals.append(
                    RepairProposal(
                        repair_id=self._next_repair_id(),
                        design_id=profile.id,
                        failed_stage=stage_enum,
                        target_stage=StageName.PLACE,
                        kind=RepairKind.LOCAL_RETRY if stage_enum == StageName.PLACE else RepairKind.UPSTREAM_ROLLBACK,
                        failure_code=code_label,
                        category="routing_congestion",
                        params_delta={"PLACE_DENSITY_LB_ADDON": new_d},
                        proposed_params=cand,
                        requires_hitl=(stage_enum != StageName.PLACE),
                        rationale=f"Relax PLACE_DENSITY_LB_ADDON to {new_d} to relieve routing congestion / DRC.",
                        evidence=ev,
                        skill_name=skill_name,
                        base_checkpoint_id=base_checkpoint_id,
                    )
                )
            if profile.is_param_applicable("CORE_UTILIZATION"):
                cur_u = float(base_params.get("CORE_UTILIZATION", profile.parameters.defaults.get("CORE_UTILIZATION", 55)))
                new_u = _clamp_param(profile, "CORE_UTILIZATION", cur_u - 12)
                cand = dict(base_params, CORE_UTILIZATION=new_u)
                proposals.append(
                    RepairProposal(
                        repair_id=self._next_repair_id(),
                        design_id=profile.id,
                        failed_stage=stage_enum,
                        target_stage=StageName.FLOORPLAN,
                        kind=RepairKind.UPSTREAM_ROLLBACK,
                        failure_code=code_label,
                        category="routing_congestion",
                        params_delta={"CORE_UTILIZATION": new_u},
                        proposed_params=cand,
                        requires_hitl=True,
                        rationale=f"Roll back to floorplan and lower CORE_UTILIZATION to {new_u}% for routing tracks.",
                        evidence=ev,
                        skill_name=skill_name,
                        base_checkpoint_id=base_checkpoint_id,
                    )
                )

        # 2. Detailed placement legality (DPL-0033)
        elif fc.code == "DPL-0033":
            if profile.is_param_applicable("CORE_UTILIZATION"):
                cur_u = float(base_params.get("CORE_UTILIZATION", profile.parameters.defaults.get("CORE_UTILIZATION", 55)))
                new_u = _clamp_param(profile, "CORE_UTILIZATION", cur_u - 10)
                cand = dict(base_params, CORE_UTILIZATION=new_u)
                proposals.append(
                    RepairProposal(
                        repair_id=self._next_repair_id(),
                        design_id=profile.id,
                        failed_stage=stage_enum,
                        target_stage=StageName.FLOORPLAN,
                        kind=RepairKind.LOCAL_RETRY if stage_enum == StageName.FLOORPLAN else RepairKind.UPSTREAM_ROLLBACK,
                        failure_code=fc.code,
                        category=fc.category,
                        params_delta={"CORE_UTILIZATION": new_u},
                        proposed_params=cand,
                        requires_hitl=(stage_enum != StageName.FLOORPLAN),
                        rationale=f"Lower CORE_UTILIZATION to {new_u}% for legalizer headroom.",
                        evidence=ev,
                        skill_name=skill_name,
                        base_checkpoint_id=base_checkpoint_id,
                    )
                )
            if profile.is_param_applicable("PLACE_DENSITY_LB_ADDON"):
                cur_d = float(base_params.get("PLACE_DENSITY_LB_ADDON", profile.parameters.defaults.get("PLACE_DENSITY_LB_ADDON", 0.20)))
                new_d = _clamp_param(profile, "PLACE_DENSITY_LB_ADDON", cur_d - 0.06)
                cand = dict(base_params, PLACE_DENSITY_LB_ADDON=new_d)
                proposals.append(
                    RepairProposal(
                        repair_id=self._next_repair_id(),
                        design_id=profile.id,
                        failed_stage=stage_enum,
                        target_stage=StageName.PLACE,
                        kind=RepairKind.LOCAL_RETRY if stage_enum == StageName.PLACE else RepairKind.UPSTREAM_ROLLBACK,
                        failure_code=fc.code,
                        category=fc.category,
                        params_delta={"PLACE_DENSITY_LB_ADDON": new_d},
                        proposed_params=cand,
                        requires_hitl=(stage_enum != StageName.PLACE),
                        rationale=f"Spread cells with PLACE_DENSITY_LB_ADDON={new_d}.",
                        evidence=ev,
                        skill_name=skill_name,
                        base_checkpoint_id=base_checkpoint_id,
                    )
                )

        # 3. Setup timing violation without hard crash
        elif setup_wns is not None and float(setup_wns) < 0.0:
            cur_clk = float(base_params["clock_period_ns"])
            target_clk = _clamp_param(profile, "clock_period_ns", cur_clk - float(setup_wns) + 0.01)
            delta: dict[str, Any] = {"clock_period_ns": target_clk}
            cand = dict(base_params, clock_period_ns=target_clk)
            if profile.is_param_applicable("ABC_AREA") and int(base_params.get("ABC_AREA", 1)) != 0:
                cand["ABC_AREA"] = 0
                delta["ABC_AREA"] = 0
            proposals.append(
                RepairProposal(
                    repair_id=self._next_repair_id(),
                    design_id=profile.id,
                    failed_stage=stage_enum,
                    target_stage=StageName.SYNTH,
                    kind=RepairKind.UPSTREAM_ROLLBACK,
                    failure_code="SETUP_TIMING",
                    category="timing",
                    params_delta=delta,
                    proposed_params=cand,
                    requires_hitl=True,
                    rationale=f"Close negative setup WNS ({setup_wns} ns) via delay synthesis and clock={target_clk} ns.",
                    evidence=ev,
                    skill_name=skill_name,
                    base_checkpoint_id=base_checkpoint_id,
                )
            )

        if not proposals:
            proposals.append(
                RepairProposal(
                    repair_id=self._next_repair_id(),
                    design_id=profile.id,
                    failed_stage=stage_enum,
                    target_stage=None,
                    kind=RepairKind.ESCALATE,
                    failure_code=fc.code,
                    category=fc.category,
                    params_delta={},
                    proposed_params=base_params,
                    requires_hitl=True,
                    rationale=f"No safe automated repair available for {fc.code} ({fc.category}); escalating.",
                    evidence=ev,
                    skill_name=skill_name,
                    base_checkpoint_id=base_checkpoint_id,
                )
            )
        return tuple(proposals)

    def execute_verified_repair(
        self,
        profile: DesignProfile,
        proposal: RepairProposal,
        *,
        evaluator: EvaluatorProtocol,
        hitl_fn: Callable[[RepairProposal], HITLApproval] | None = None,
        rollback_checkpoint_id: str | None = None,
    ) -> RepairOutcome:
        """Gate a RepairProposal through Escalation -> Budget -> Policy -> Oscillation -> HITL -> Execute -> Fail-Closed Verify."""
        # Gate 1: Escalate-only proposals never execute automatically
        if proposal.kind == RepairKind.ESCALATE:
            return RepairOutcome(
                repair_id=proposal.repair_id,
                applied=False,
                verified=False,
                rolled_back=False,
                rollback_checkpoint_id=rollback_checkpoint_id,
                blocked_by="escalate",
                reason=proposal.rationale,
            )

        # Gate 2: Bounded repair budget
        if self._repairs_attempted >= self.max_repairs:
            return RepairOutcome(
                repair_id=proposal.repair_id,
                applied=False,
                verified=False,
                rolled_back=False,
                rollback_checkpoint_id=rollback_checkpoint_id,
                blocked_by="budget",
                reason=f"Repair budget exhausted ({self._repairs_attempted}/{self.max_repairs}).",
            )

        # Gate 3: Policy validation (DesignProfile applicability & bounds)
        try:
            validated_params = profile.validate_params(proposal.proposed_params)
        except ValueError as exc:
            return RepairOutcome(
                repair_id=proposal.repair_id,
                applied=False,
                verified=False,
                rolled_back=False,
                rollback_checkpoint_id=rollback_checkpoint_id,
                blocked_by="policy",
                reason=f"Policy rejected repair: {exc}",
            )

        # Gate 4: Oscillation / duplicate guard
        osc_fp = self._osc_key(proposal)
        if self.oscillation_detector.is_duplicate_or_oscillating(osc_fp):
            return RepairOutcome(
                repair_id=proposal.repair_id,
                applied=False,
                verified=False,
                rolled_back=False,
                rollback_checkpoint_id=rollback_checkpoint_id,
                blocked_by="oscillation",
                reason=f"Oscillation/duplicate repair blocked ({osc_fp}).",
            )

        # Gate 5: HITL approval gate
        if proposal.requires_hitl or hitl_fn is not None:
            if hitl_fn is None:
                return RepairOutcome(
                    repair_id=proposal.repair_id,
                    applied=False,
                    verified=False,
                    rolled_back=False,
                    rollback_checkpoint_id=rollback_checkpoint_id,
                    blocked_by="hitl",
                    reason="Repair requires HITL approval but no hitl_fn was provided.",
                )
            approval = hitl_fn(proposal)
            if not approval.approved:
                return RepairOutcome(
                    repair_id=proposal.repair_id,
                    applied=False,
                    verified=False,
                    rolled_back=False,
                    rollback_checkpoint_id=rollback_checkpoint_id,
                    blocked_by="hitl",
                    reason=f"HITL denied repair: {approval.reason}",
                )

        # Execute & record attempt in oscillation detector
        self._repairs_attempted += 1
        self.oscillation_detector.record(osc_fp)
        raw = evaluator.evaluate(
            profile,
            validated_params,
            strategy=f"repair_{proposal.failure_code.lower()}",
            trial_idx=self._repairs_attempted,
        )
        metrics = dict(raw.get("metrics") or {})
        receipt = ExecutionReceipt(
            run_id=str(raw["run_id"]),
            proposal_id=proposal.repair_id,
            design_id=profile.id,
            stage=proposal.target_stage or proposal.failed_stage,
            status=str(raw.get("status", "ok")),
            duration_s=float(raw.get("duration_s", 0.0)),
            peak_rss_mb=float(raw.get("peak_rss_mb", 0.0)),
            metrics=metrics,
        )

        # Fail-closed verification + automatic rollback on failure
        verification = verify_fail_closed(
            receipt.run_id,
            receipt.status,
            metrics,
            fidelity=str(raw.get("fidelity", "detailed_route")),
        )
        if verification.passed:
            return RepairOutcome(
                repair_id=proposal.repair_id,
                applied=True,
                verified=True,
                rolled_back=False,
                rollback_checkpoint_id=None,
                blocked_by=None,
                receipt=receipt,
                verification=verification,
                reason="Repair executed and passed fail-closed signoff verification.",
            )

        return RepairOutcome(
            repair_id=proposal.repair_id,
            applied=True,
            verified=False,
            rolled_back=True,
            rollback_checkpoint_id=rollback_checkpoint_id,
            blocked_by=None,
            receipt=receipt,
            verification=verification,
            reason=(
                f"Repair failed verification ({', '.join(verification.reasons)}); "
                f"rolled back to {rollback_checkpoint_id or 'prior_safe_state'}."
            ),
        )
