"""Deterministic Flow Conductor and SignoffJudge for pdagent v1.0."""
from __future__ import annotations

import json
from pathlib import Path
import uuid
from typing import Any

from pdagent.correction import CorrectionEngine, OscillationDetector, classify_failure
from pdagent.execution.orfs_backend import compute_config_fingerprint
from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.server.bus import EventBus
from pdagent.session.flow_session import FlowSession
from pdagent.v1.contracts import ChangeSet, FlowPlan, GateResult, Incident, STAGE_UI_NAMES
from pdagent.v1.diagnostician import Diagnostician, Strategist
from pdagent.v1.planner import Planner


class SignoffJudge:
    """Deterministic fail-closed signoff gate evaluator; any missing mandatory metric stays 'unverified'."""

    @staticmethod
    def evaluate(log_dir: str | None) -> tuple[str, list[GateResult]]:
        report = Path(log_dir) / "6_report.json" if log_dir else None
        data: dict[str, Any] = {}
        src = str(report) if report and report.is_file() else "6_report.json"
        if report and report.is_file():
            try:
                loaded = json.loads(report.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}

        # Fallback to 5_2_route.json for DRC count only if absent from 6_report.json (still fail-closed if missing in both).
        if data.get("detailedroute__route__drc_errors") is None and log_dir:
            route_json = Path(log_dir) / "5_2_route.json"
            if route_json.is_file():
                try:
                    r_loaded = json.loads(route_json.read_text(encoding="utf-8"))
                    if isinstance(r_loaded, dict) and r_loaded.get("detailedroute__route__drc_errors") is not None:
                        data["detailedroute__route__drc_errors"] = r_loaded["detailedroute__route__drc_errors"]
                except Exception:
                    pass

        def _gate(name: str, key: str, thr: str, check) -> GateResult:
            val = data.get(key)
            if val is None:
                return GateResult(name, "not_reported", None, thr, src)
            try:
                passed = bool(check(val))
            except (TypeError, ValueError):
                return GateResult(name, "not_reported", val, thr, src)
            return GateResult(name, "pass" if passed else "fail", val, thr, src)

        mandatory_gates = [
            _gate("STA Setup WNS", "finish__timing__setup__ws", ">= 0.0 ns", lambda v: float(v) >= 0.0),
            _gate("STA Hold WNS", "finish__timing__hold__ws", ">= 0.0 ns", lambda v: float(v) >= 0.0),
            _gate("DRC Violations", "detailedroute__route__drc_errors", "== 0", lambda v: int(v) == 0),
            _gate("DRV Max Slew", "finish__timing__drv__max_slew", "== 0", lambda v: int(v) == 0),
            _gate("DRV Max Cap", "finish__timing__drv__max_cap", "== 0", lambda v: int(v) == 0),
            _gate("DRV Max Fanout", "finish__timing__drv__max_fanout", "== 0", lambda v: int(v) == 0),
        ]
        informational_gates = [
            _gate("Total Power", "finish__power__total", "reported", lambda v: v is not None),
        ]
        gates = mandatory_gates + informational_gates
        if any(g.status == "fail" for g in gates):
            return "failed", gates
        if any(g.status == "not_reported" for g in mandatory_gates):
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
        self._detectors: dict[str, OscillationDetector] = {}

    def _get_detector(self, session: FlowSession) -> OscillationDetector:
        sid = session.mental_model.state["session_id"]
        det = self._detectors.get(sid)
        if det is None:
            det = OscillationDetector.from_events(session.mental_model.read_events())
            self._detectors[sid] = det
        return det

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

    def _stage_fingerprint(
        self,
        session: FlowSession,
        stage: str,
        st_params: dict[str, Any],
        parent_checkpoint_id: str | None = None,
    ) -> str:
        d_info = session.mental_model.state["design"]
        platform, design = d_info["platform"], d_info["design"]
        parent_cp = None
        if parent_checkpoint_id:
            try:
                parent_cp = session.ledger.get_checkpoint(parent_checkpoint_id)
            except KeyError:
                parent_cp = None
        elif stage in STAGE_ORDER:
            s_idx = STAGE_ORDER.index(stage)
            if s_idx > 0:
                parent_cp = session.latest_checkpoint(STAGE_ORDER[s_idx - 1])
        cfg_fp = compute_config_fingerprint(
            platform,
            design,
            stage,
            st_params,
            parent_cp.variant if parent_cp else None,
        )
        return OscillationDetector.fingerprint(
            parent_cp.checkpoint_id if parent_cp else parent_checkpoint_id,
            stage,
            cfg_fp,
        )

    def execute_plan(self, session: FlowSession, plan_id: str) -> dict[str, Any]:
        plan = self.plans[plan_id]
        sid = session.mental_model.state["session_id"]
        self._stop_flags.discard(sid)
        plan.status = "running"
        self._emit(sid, "plan_approved", plan_id=plan.plan_id, goal=plan.goal, stages=plan.stages, mode=plan.envelope.mode)
        return self._walk_stages(session, plan, list(plan.stages), dict(plan.knobs))

    def _walk_stages(self, session: FlowSession, plan: FlowPlan, stages: list[str], knobs: dict[str, Any]) -> dict[str, Any]:
        sid = session.mental_model.state["session_id"]
        detector = self._get_detector(session)
        correction_engine = CorrectionEngine(detector=detector)

        for idx, st in enumerate(stages):
            if sid in self._stop_flags:
                plan.status = "stopped"
                self._emit(sid, "run_stopped", plan_id=plan.plan_id, stage=st)
                return {"status": "stopped", "stage": st}

            st_params = self._stage_params(st, knobs)
            stage_fp = self._stage_fingerprint(session, st, st_params)
            if detector.is_duplicate_or_oscillating(stage_fp):
                plan.status = "stopped"
                reason = f"Oscillation/duplicate configuration blocked before running stage {st!r}."
                self._emit(sid, "oscillation_detected", stage=st, fingerprint=stage_fp, reason=reason)
                return {"status": "stopped", "reason": "oscillation_detected", "stage": st, "fingerprint": stage_fp}

            self._emit(sid, "stage_started", stage=st, stage_label=STAGE_UI_NAMES.get(st, st), branch_id=session.active_branch_id, params=st_params)
            res, cp = session.run_stage(stage=st, params=st_params)

            if res.status == "budget_exhausted":
                plan.status = "stopped"
                self._emit(sid, "budget_exhausted", stage=st, error=res.error)
                return {"status": "budget_exhausted", "stage": st}

            detector.record(stage_fp)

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

            # Failure -> Incident -> CorrectionEngine policy -> Diagnostician -> ranked Strategist -> Envelope check
            fc = classify_failure(st, res.output_tail or (res.error or ""), log_dir=res.log_dir)
            inc = Incident(f"inc_{uuid.uuid4().hex[:6]}", f"attempt_{len(session.mental_model.state['attempts']):03d}", st, [fc.code], [res.log_dir] if res.log_dir else [], (res.output_tail or "")[-400:])
            self._emit(sid, "incident_opened", incident=inc.to_dict(), category=fc.category, upstream_stage=fc.upstream_root_cause_stage)

            corr = correction_engine.decide(
                session=session,
                stage=st,
                log_text=res.output_tail or (res.error or ""),
                current_params=knobs,
                log_dir=res.log_dir,
            )
            if corr.action == "stop":
                plan.status = "stopped"
                self._emit(sid, "correction_stopped", stage=st, reason=corr.reason, failure_code=corr.failure_code)
                return {"status": "stopped", "reason": corr.reason, "stage": st, "incident": inc.to_dict()}

            rc, skill = Diagnostician().diagnose(inc, log_dir=res.log_dir)
            self._emit(sid, "diagnosis_posted", root_cause=rc.to_dict(), skill=skill["name"] if skill else None)

            options = Strategist().propose(session=session, incident=inc, root_cause=rc, current_knobs=knobs, target_end_stage=plan.stages[-1])
            primary = options[0]

            # Check proposed candidate against CorrectionEngine + OscillationDetector before applying/proposing
            if primary.kind in ("retry", "rollback") and primary.target_stage:
                proposed_knobs = {**knobs, **primary.params_delta}
                cand_fp = self._stage_fingerprint(
                    session,
                    primary.target_stage,
                    self._stage_params(primary.target_stage, proposed_knobs),
                    parent_checkpoint_id=primary.base_checkpoint_id,
                )
                cand_decision = correction_engine.decide(
                    session=session,
                    stage=st,
                    log_text=res.output_tail or (res.error or ""),
                    current_params=knobs,
                    candidate_fingerprint=cand_fp,
                    log_dir=res.log_dir,
                )
                if cand_decision.action == "stop":
                    plan.status = "stopped"
                    self._emit(sid, "oscillation_detected", stage=primary.target_stage, fingerprint=cand_fp, reason=cand_decision.reason)
                    return {"status": "stopped", "reason": cand_decision.reason, "stage": st, "incident": inc.to_dict()}

            inside, reason = plan.envelope.is_inside(primary)
            if corr.action == "escalate_hitl":
                primary.inside_envelope = False
                reason = corr.reason
            else:
                primary.inside_envelope = inside and primary.kind in ("retry", "rollback")
            if primary.inside_envelope:
                self._emit(sid, "change_auto_applied", change=primary.to_dict(), reason=reason)
                return self._apply_change(session, plan, primary)
            for opt in options:
                self.pending_changes[opt.change_id] = (plan, opt)
            self._emit(sid, "approval_requested", change=primary.to_dict(), options=[o.to_dict() for o in options], envelope_reason=reason)
            return {"status": "awaiting_approval", "change_id": primary.change_id, "options": [o.to_dict() for o in options], "incident": inc.to_dict()}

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
