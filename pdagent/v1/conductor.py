"""Deterministic Flow Conductor and SignoffJudge for pdagent v1.0."""
from __future__ import annotations

import json
from pathlib import Path
import uuid
from typing import Any

from pdagent.correction import CorrectionEngine, OscillationDetector, classify_failure
from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.server.bus import EventBus
from pdagent.session.flow_session import FlowSession
from pdagent.v1.contracts import ChangeSet, FlowPlan, GateResult, Incident, STAGE_UI_NAMES
from pdagent.v1.planner import Planner


class SignoffJudge:
    """Deterministic signoff gate evaluator; missing metrics stay 'not_reported', never green."""

    @staticmethod
    def evaluate(log_dir: str | None) -> tuple[str, list[GateResult]]:
        report = Path(log_dir) / "6_report.json" if log_dir else None
        data: dict[str, Any] = {}
        src = str(report) if report and report.is_file() else "6_report.json"
        if report and report.is_file():
            try:
                data = json.loads(report.read_text(encoding="utf-8"))
            except Exception:
                data = {}

        def _gate(name: str, key: str, thr: str, check) -> GateResult:
            val = data.get(key)
            if val is None:
                return GateResult(name, "not_reported", None, thr, src)
            return GateResult(name, "pass" if check(val) else "fail", val, thr, src)

        gates = [
            _gate("STA Setup WNS", "finish__timing__setup__ws", ">= 0.0 ns", lambda v: float(v) >= 0.0),
            _gate("STA Hold WNS", "finish__timing__hold__ws", ">= 0.0 ns", lambda v: float(v) >= 0.0),
            _gate("DRC Violations", "detailedroute__route__drc_errors", "== 0", lambda v: int(v) == 0),
            _gate("Total Power", "finish__power__total", "reported", lambda v: v is not None),
        ]
        if any(g.status == "fail" for g in gates):
            return "failed", gates
        if any(g.status == "not_reported" for g in gates[:2]):
            return "unverified", gates
        return "passed", gates


class Conductor:
    """Walks an approved FlowPlan deterministically; agents only propose."""

    def __init__(self, bus: EventBus, planner: Planner | None = None) -> None:
        self.bus = bus
        self.planner = planner or Planner(use_llm=False)
        self.plans: dict[str, FlowPlan] = {}
        self.pending_changes: dict[str, tuple[FlowPlan, ChangeSet]] = {}
        self.mission_logs: dict[str, list[dict[str, Any]]] = {}
        self.gate_results: dict[str, list[dict[str, Any]]] = {}
        self._stop_flags: set[str] = set()

    def _emit(self, session_id: str, card_type: str, **payload: Any) -> dict[str, Any]:
        ev = self.bus.publish(card_type, session_id=session_id, **payload)
        self.mission_logs.setdefault(session_id, []).append(ev)
        return ev

    def request_stop(self, session_id: str) -> None:
        self._stop_flags.add(session_id)
        self._emit(session_id, "stop_requested", message="Stop requested by engineer.")

    def propose_plan(self, session: FlowSession, goal: str, mode: str = "guided") -> FlowPlan:
        sid = session.mental_model.state["session_id"]
        design = session.mental_model.state["design"]["design"]
        platform = session.mental_model.state["design"]["platform"]
        completed = [s for s, info in session.mental_model.state["stages"].items() if info.get("accepted_checkpoint_id")]
        plan = self.planner.plan(goal, design=design, platform=platform, mode=mode, completed_stages=completed)
        self.plans[plan.plan_id] = plan
        self._emit(sid, "plan_proposed", plan=plan.to_dict())
        return plan

    def _stage_params(self, stage: str, knobs: dict[str, Any]) -> dict[str, Any]:
        allowed = {"floorplan": {"CORE_UTILIZATION", "CORE_MARGIN", "CORE_ASPECT_RATIO"}, "place": {"PLACE_DENSITY_LB_ADDON"}}
        return {k: v for k, v in knobs.items() if k in allowed.get(stage, set())}

    def execute_plan(self, session: FlowSession, plan_id: str) -> dict[str, Any]:
        plan = self.plans[plan_id]
        sid = session.mental_model.state["session_id"]
        self._stop_flags.discard(sid)
        plan.status = "running"
        self._emit(sid, "plan_approved", plan_id=plan.plan_id, goal=plan.goal, stages=plan.stages, mode=plan.envelope.mode)
        return self._walk_stages(session, plan, list(plan.stages), dict(plan.knobs))

    def _walk_stages(self, session: FlowSession, plan: FlowPlan, stages: list[str], knobs: dict[str, Any]) -> dict[str, Any]:
        sid = session.mental_model.state["session_id"]
        for idx, st in enumerate(stages):
            if sid in self._stop_flags:
                plan.status = "stopped"
                self._emit(sid, "run_stopped", plan_id=plan.plan_id, stage=st)
                return {"status": "stopped", "stage": st}

            st_params = self._stage_params(st, knobs)
            self._emit(sid, "stage_started", stage=st, stage_label=STAGE_UI_NAMES.get(st, st), branch_id=session.active_branch_id, params=st_params)
            res, cp = session.run_stage(stage=st, params=st_params)

            if res.status == "budget_exhausted":
                plan.status = "stopped"
                self._emit(sid, "budget_exhausted", stage=st, error=res.error)
                return {"status": "budget_exhausted", "stage": st}

            if res.status == "ok" and cp is not None:
                v_status = cp.verification_status
                if st == "finish":
                    v_status, gates = SignoffJudge.evaluate(res.log_dir)
                    cp = session.ledger.set_verification_status(cp.checkpoint_id, v_status)
                    g_dicts = [g.to_dict() for g in gates]
                    self.gate_results[cp.checkpoint_id] = g_dicts
                    self._emit(sid, "signoff_judged", checkpoint_id=cp.checkpoint_id, verification_status=v_status, gates=g_dicts)
                self._emit(
                    sid, "stage_finished", stage=st, stage_label=STAGE_UI_NAMES.get(st, st),
                    status="ok", branch_id=cp.branch_id, checkpoint_id=cp.checkpoint_id,
                    variant=res.variant, duration_s=res.duration_s, verification_status=v_status,
                    command=res.command,
                )
                continue

            # Failure -> Incident -> CorrectionEngine -> ChangeSet -> Envelope check
            fc = classify_failure(st, res.output_tail or (res.error or ""), log_dir=res.log_dir)
            inc = Incident(f"inc_{uuid.uuid4().hex[:6]}", f"attempt_{len(session.mental_model.state['attempts']):03d}", st, [fc.code], [res.log_dir] if res.log_dir else [], (res.output_tail or "")[-400:])
            self._emit(sid, "incident_opened", incident=inc.to_dict(), category=fc.category, upstream_stage=fc.upstream_root_cause_stage)

            det = OscillationDetector.from_events(session.mental_model.read_events())
            dec = CorrectionEngine(detector=det).decide(session=session, stage=st, log_text=res.output_tail or "", current_params=knobs, log_dir=res.log_dir)
            kind = {"local_retry": "retry", "global_rollback": "rollback", "stop": "stop"}.get(dec.action, "escalate")
            base_cp = None
            if kind == "rollback" and dec.target_stage:
                t_idx = STAGE_ORDER.index(dec.target_stage)
                parent_st = STAGE_ORDER[t_idx - 1] if t_idx > 0 else None
                p_cp = session.latest_checkpoint(parent_st) if parent_st else None
                base_cp = p_cp.checkpoint_id if p_cp else None

            cs = ChangeSet(
                change_id=f"chg_{uuid.uuid4().hex[:6]}",
                kind=kind,
                target_stage=dec.target_stage,
                base_checkpoint_id=base_cp,
                params_delta=dict(dec.suggested_params),
                est_cost_stages=len(stages) - idx if kind == "retry" else len(STAGE_ORDER) - (STAGE_ORDER.index(dec.target_stage) if dec.target_stage in STAGE_ORDER else idx),
                rationale=dec.reason,
            )
            inside, reason = plan.envelope.is_inside(cs)
            cs.inside_envelope = inside and kind in ("retry", "rollback")
            if cs.inside_envelope:
                self._emit(sid, "change_auto_applied", change=cs.to_dict(), reason=reason)
                return self._apply_change(session, plan, cs)
            self.pending_changes[cs.change_id] = (plan, cs)
            self._emit(sid, "approval_requested", change=cs.to_dict(), envelope_reason=reason)
            return {"status": "awaiting_approval", "change_id": cs.change_id, "incident": inc.to_dict()}

        plan.status = "completed"
        last_cp = session.latest_checkpoint()
        self._emit(sid, "run_completed", plan_id=plan.plan_id, branch_id=session.active_branch_id, checkpoint_id=last_cp.checkpoint_id if last_cp else None)
        return {"status": "completed", "checkpoint_id": last_cp.checkpoint_id if last_cp else None}

    def approve_change(self, session: FlowSession, change_id: str) -> dict[str, Any]:
        plan, cs = self.pending_changes.pop(change_id)
        cs.status = "approved"
        self._emit(session.mental_model.state["session_id"], "change_approved", change=cs.to_dict())
        return self._apply_change(session, plan, cs)

    def _apply_change(self, session: FlowSession, plan: FlowPlan, cs: ChangeSet) -> dict[str, Any]:
        new_knobs = {**plan.knobs, **cs.params_delta}
        if cs.kind == "rollback" and cs.base_checkpoint_id:
            session.rollback_to_checkpoint(cs.base_checkpoint_id, reason=cs.rationale)
            start_idx = STAGE_ORDER.index(cs.target_stage) if cs.target_stage in STAGE_ORDER else 0
            end_idx = STAGE_ORDER.index(plan.stages[-1])
            rem = list(STAGE_ORDER[start_idx : end_idx + 1])
            return self._walk_stages(session, plan, rem, new_knobs)
        if cs.kind == "retry" and cs.target_stage:
            start_idx = STAGE_ORDER.index(cs.target_stage)
            end_idx = STAGE_ORDER.index(plan.stages[-1])
            rem = list(STAGE_ORDER[start_idx : end_idx + 1])
            return self._walk_stages(session, plan, rem, new_knobs)
        plan.status = "stopped"
        return {"status": "stopped", "reason": cs.rationale}
