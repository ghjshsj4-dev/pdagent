"""PDAgentDaemon: owns sessions, EventBus, JobScheduler, and OpenROADShell pool."""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import random
import re
import threading
import time
import uuid
from typing import Any, Callable

from pdagent.benchmarks.schema import VALID_RAG_MODES, TrialRecord
from pdagent.design.registry import get_registry, resolve_profile
from pdagent.execution.or_shell import OpenROADShell
from pdagent.execution.orfs_backend import ORFSBackend
from pdagent.server.bus import EventBus
from pdagent.server.governor import JobScheduler, MemoryGovernor
from pdagent.session.flow_session import FlowSession
from pdagent.v1.analyst import Analyst, compare_checkpoints
from pdagent.v1.conductor import Conductor
from pdagent.v1.eco_operator import ECOOperation, ECOOperator, build_eco_command

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
WORKBENCH_V2_STRATEGIES = ("gp_bo", "stage_aware_agent", "llm_stage_agent")


class PDAgentDaemon:
    def __init__(
        self,
        sessions_root: Path = Path("state/sessions"),
        backend: ORFSBackend | None = None,
        governor: MemoryGovernor | None = None,
        max_shells: int = 1,
    ) -> None:
        if max_shells < 1:
            raise ValueError(f"max_shells must be >= 1, got {max_shells}")
        self.sessions_root = Path(sessions_root)
        self.sessions_root.mkdir(parents=True, exist_ok=True)
        self.backend = backend or ORFSBackend()
        self.bus = EventBus()
        self.scheduler = JobScheduler(governor=governor)
        self.conductor = Conductor(bus=self.bus)
        self.max_shells = int(max_shells)
        self._lock = threading.Lock()
        self._sessions: dict[str, FlowSession] = {}
        self._shells: OrderedDict[str, OpenROADShell] = OrderedDict()
        self._pending_optimizations: dict[str, dict[str, Any]] = {}
        self._v2_optimize_results: dict[str, dict[str, Any]] = {}

    def close_all_shells(self) -> int:
        """Close and clear all active OpenROAD inspection shells to free RAM before heavy ORFS jobs."""
        with self._lock:
            shells = list(self._shells.values())
            self._shells.clear()
        for sh in shells:
            try:
                sh.close()
            except Exception:
                pass
        return len(shells)

    def health(self) -> dict[str, Any]:
        snap = self.scheduler.snapshot().to_dict()
        with self._lock:
            snap["sessions"] = sorted(self._sessions.keys())
            snap["open_shells"] = sorted(self._shells.keys())
            snap["max_shells"] = self.max_shells
        return snap

    def list_profiles(self) -> list[dict[str, Any]]:
        """List all registered design/PDK TOML profiles from designs/profiles/."""
        reg = get_registry()
        out: list[dict[str, Any]] = []
        for p in reg.list_profiles():
            out.append(
                {
                    "id": p.id,
                    "design": p.design,
                    "platform": p.platform,
                    "display_name": f"{p.design} / {p.platform}",
                    "default_clock_period_ns": p.clock.default_period_ns,
                    "has_floorplan_def": p.has_floorplan_def,
                    "applicable_params": list(p.parameters.applicable),
                    "inapplicable_params": list(p.parameters.inapplicable),
                }
            )
        return out

    def list_sessions(self) -> list[str]:
        disk = [p.name for p in self.sessions_root.iterdir() if p.is_dir() and (p / "state.json").is_file()]
        with self._lock:
            return sorted(set(disk) | set(self._sessions.keys()))

    def get_or_create_session(
        self,
        session_id: str,
        *,
        design: str = "gcd",
        platform: str = "nangate45",
        profile_id: str | None = None,
    ) -> FlowSession:
        if not _SAFE_ID.match(session_id):
            raise ValueError(f"Invalid session_id: {session_id!r}")
        if profile_id:
            prof = get_registry().get(profile_id)
            design = prof.design
            platform = prof.platform
        with self._lock:
            if session_id in self._sessions:
                return self._sessions[session_id]
            sdir = self.sessions_root / session_id
            if (sdir / "state.json").is_file():
                sess = FlowSession.load(sdir, backend=self.backend)
            else:
                sess = FlowSession.create(
                    sdir,
                    session_id=session_id,
                    platform=platform,
                    design=design,
                    backend=self.backend,
                )
            self._sessions[session_id] = sess
        self.bus.publish("session_ready", session_id=session_id, design=design, platform=platform)
        return sess

    def get_state(self, session_id: str) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        with self._lock:
            v2_opt = self._v2_optimize_results.get(session_id)
        return {
            "session_id": session_id,
            "state": sess.mental_model.state,
            "branches": [b.to_dict() for b in sess.ledger.list_branches()],
            "checkpoints": [c.to_dict() for c in sess.ledger.list_checkpoints()],
            "recent_events": sess.mental_model.read_events()[-50:],
            "mission_log": self.conductor.mission_logs.get(session_id, [])[-100:],
            "gate_results": self.conductor.gate_results,
            "resources": self.scheduler.snapshot().to_dict(),
            "v2_optimize": v2_opt,
        }

    def run_stage_async(
        self,
        session_id: str,
        *,
        stage: str,
        params: dict[str, Any] | None = None,
        parent_checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        self.bus.publish("job_queued", job_id=job_id, session_id=session_id, stage=stage, params=params or {})

        def _exec() -> dict[str, Any]:
            self.close_all_shells()
            self.bus.publish("stage_started", job_id=job_id, session_id=session_id, stage=stage, params=params or {})
            try:
                res, cp = sess.run_stage(stage=stage, params=params, parent_checkpoint_id=parent_checkpoint_id)
                self.bus.publish(
                    "stage_finished",
                    job_id=job_id,
                    session_id=session_id,
                    stage=stage,
                    status=res.status,
                    variant=res.variant,
                    checkpoint_id=cp.checkpoint_id if cp else None,
                    duration_s=res.duration_s,
                    command=res.command,
                    error=res.error,
                )
                return {"status": res.status, "checkpoint_id": cp.checkpoint_id if cp else None, "error": res.error}
            except Exception as exc:
                self.bus.publish("stage_error", job_id=job_id, session_id=session_id, stage=stage, error=str(exc))
                return {"status": "error", "error": str(exc)}

        self.scheduler.submit_heavy(f"{session_id}:{stage}", _exec)
        return {"job_id": job_id, "status": "queued", "session_id": session_id, "stage": stage}

    def run_tcl_query(self, session_id: str, *, checkpoint_id: str, command: str) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        cp = sess.ledger.get_checkpoint(checkpoint_id)

        def _query() -> dict[str, Any]:
            t0 = time.monotonic()
            key = f"{session_id}:{checkpoint_id}"
            with self._lock:
                shell = self._shells.get(key)
                if shell is not None:
                    self._shells.move_to_end(key)
                else:
                    while len(self._shells) >= self.max_shells:
                        _, evicted = self._shells.popitem(last=False)
                        try:
                            evicted.close()
                        except Exception:
                            pass
                    shell = OpenROADShell()
                    shell.load_checkpoint(cp)
                    self._shells[key] = shell
            res_q = shell.query(command)
            out = (
                res_q.stdout
                if hasattr(res_q, "stdout")
                else (
                    res_q.output
                    if hasattr(res_q, "output")
                    else (res_q.get("stdout", res_q.get("output", str(res_q))) if isinstance(res_q, dict) else str(res_q))
                )
            )
            dur = round(time.monotonic() - t0, 4)
            payload = {
                "session_id": session_id,
                "checkpoint_id": checkpoint_id,
                "command": command,
                "output": out,
                "duration_s": dur,
            }
            self.bus.publish("tcl_executed", **payload)
            return payload

        return self.scheduler.submit_light(_query).result(timeout=30)

    def shutdown(self) -> None:
        self.close_all_shells()
        self.scheduler.shutdown()

    def propose_plan(self, session_id: str, *, goal: str, mode: str = "guided") -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        return self.conductor.propose_plan(sess, goal=goal, mode=mode).to_dict()

    def approve_async(
        self, session_id: str, *, plan_id: str | None = None, change_id: str | None = None
    ) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        if plan_id:
            def _run_plan():
                self.close_all_shells()
                return self.conductor.execute_plan(sess, plan_id)
            self.scheduler.submit_heavy(f"{session_id}:{plan_id}", _run_plan)
            return {"status": "queued", "plan_id": plan_id}
        if change_id:
            def _run_change():
                self.close_all_shells()
                return self.conductor.approve_change(sess, change_id)
            self.scheduler.submit_heavy(f"{session_id}:{change_id}", _run_change)
            return {"status": "queued", "change_id": change_id}
        raise ValueError("Provide plan_id or change_id")

    def reject_item(
        self,
        session_id: str,
        *,
        plan_id: str | None = None,
        change_id: str | None = None,
        opt_id: str | None = None,
        reason: str = "Rejected by user",
    ) -> dict[str, Any]:
        if opt_id:
            return self.decide_optimize(session_id, opt_id=opt_id, decision="reject", reason=reason)
        if not plan_id and not change_id:
            raise ValueError("Provide plan_id, change_id, or opt_id")
        target = plan_id or change_id
        kind = "plan" if plan_id else "change"
        ev = self.bus.publish(
            "item_rejected",
            session_id=session_id,
            kind=kind,
            target_id=target,
            reason=reason,
        )
        self.conductor.mission_logs.setdefault(session_id, []).append(ev)
        return {"status": "rejected", "kind": kind, "target_id": target}

    def optimize_session(
        self,
        session_id: str,
        *,
        goal: str = "Maximize valid Fmax with 0 DRC",
        strategy: str = "stage_aware_agent",
        budget: int = 3,
        rag_mode: str = "off",
        eval_mode: str = "auto",
        autonomy_mode: str = "guided",
        seed: int = 42,
        num_cores: int = 2,
        auto_approve: bool = False,
        llm_fn: Callable | None = None,
    ) -> dict[str, Any]:
        if strategy not in WORKBENCH_V2_STRATEGIES:
            raise ValueError(f"Unsupported strategy {strategy!r}; choose from {WORKBENCH_V2_STRATEGIES}")
        if rag_mode not in VALID_RAG_MODES:
            raise ValueError(f"Unsupported rag_mode {rag_mode!r}; choose from {VALID_RAG_MODES}")
        budget_int = max(1, min(int(budget), 10))
        if eval_mode not in {"auto", "live_orfs", "surrogate"}:
            raise ValueError(f"Unsupported eval_mode {eval_mode!r}; expected auto|live_orfs|surrogate")
        resolved_eval = (
            ("live_orfs" if (self.backend.orfs_flow / "Makefile").is_file() else "surrogate")
            if eval_mode == "auto"
            else eval_mode
        )

        sess = self.get_or_create_session(session_id)
        d = sess.mental_model.state["design"]
        profile = resolve_profile(design=str(d["design"]), platform=str(d["platform"]))
        opt_id = f"opt_{uuid.uuid4().hex[:8]}"
        proposal = {
            "opt_id": opt_id,
            "session_id": session_id,
            "profile_id": profile.id,
            "design": profile.design,
            "platform": profile.platform,
            "goal": goal.strip() or "Maximize valid Fmax with 0 DRC",
            "strategy": strategy,
            "budget": budget_int,
            "rag_mode": rag_mode,
            "eval_mode": resolved_eval,
            "autonomy_mode": autonomy_mode,
            "seed": int(seed),
            "num_cores": max(1, int(num_cores)),
        }

        if autonomy_mode == "guided" and not auto_approve:
            with self._lock:
                self._pending_optimizations[opt_id] = {"proposal": proposal, "llm_fn": llm_fn}
            ev = self.bus.publish("optimize_proposed", session_id=session_id, proposal=proposal)
            self.conductor.mission_logs.setdefault(session_id, []).append(ev)
            return {"status": "awaiting_approval", "opt_id": opt_id, "proposal": proposal}

        self._queue_optimization(sess, proposal, llm_fn=llm_fn)
        return {"status": "queued", "opt_id": opt_id, "proposal": proposal}

    def decide_optimize(
        self,
        session_id: str,
        *,
        opt_id: str,
        decision: str,
        reason: str = "Rejected by user",
    ) -> dict[str, Any]:
        dec = decision.strip().lower()
        if dec not in {"approve", "reject"}:
            raise ValueError(f"decision must be 'approve' or 'reject', got {decision!r}")
        with self._lock:
            entry = self._pending_optimizations.pop(opt_id, None)
        if entry is None:
            raise KeyError(f"Unknown or already decided optimization proposal: {opt_id!r}")
        proposal = entry["proposal"]
        if proposal["session_id"] != session_id:
            raise ValueError(f"opt_id {opt_id!r} does not belong to session {session_id!r}")
        if dec == "reject":
            ev = self.bus.publish(
                "optimize_rejected",
                session_id=session_id,
                opt_id=opt_id,
                proposal=proposal,
                reason=reason,
            )
            self.conductor.mission_logs.setdefault(session_id, []).append(ev)
            return {"status": "rejected", "opt_id": opt_id}

        sess = self.get_or_create_session(session_id)
        ev = self.bus.publish("optimize_approved", session_id=session_id, opt_id=opt_id, proposal=proposal)
        self.conductor.mission_logs.setdefault(session_id, []).append(ev)
        self._queue_optimization(sess, proposal, llm_fn=entry.get("llm_fn"))
        return {"status": "queued", "opt_id": opt_id, "proposal": proposal}

    def _queue_optimization(
        self,
        sess: FlowSession,
        proposal: dict[str, Any],
        *,
        llm_fn: Callable | None = None,
    ) -> None:
        session_id = proposal["session_id"]
        opt_id = proposal["opt_id"]

        def _run_opt() -> dict[str, Any]:
            from pdagent.benchmarks.harness import LiveORFSEvaluator
            from pdagent.benchmarks.llm_strategy import LLMStageAgentStrategy
            from pdagent.benchmarks.strategies import get_strategy
            from pdagent.benchmarks.surrogate import SurrogateEvaluator

            self.close_all_shells()
            self.conductor._stop_flags.discard(session_id)
            profile = get_registry().get(proposal["profile_id"])
            strategy_name = proposal["strategy"]
            rag_mode = proposal["rag_mode"]
            eval_mode = proposal["eval_mode"]
            budget = int(proposal["budget"])
            rng = random.Random(int(proposal["seed"]))

            if strategy_name == "llm_stage_agent" and llm_fn is not None:
                strat = LLMStageAgentStrategy(rag_mode=rag_mode, llm_fn=llm_fn)
            else:
                strat = get_strategy(strategy_name, rag_mode=rag_mode)

            if eval_mode == "live_orfs":
                evaluator = LiveORFSEvaluator(
                    orfs_flow=self.backend.orfs_flow,
                    state_dir=self.sessions_root.parent,
                    num_cores=int(proposal["num_cores"]),
                )
            else:
                evaluator = SurrogateEvaluator(seed=int(proposal["seed"]))

            ev_start = self.bus.publish("optimize_started", session_id=session_id, proposal=proposal)
            self.conductor.mission_logs.setdefault(session_id, []).append(ev_start)

            history: list[TrialRecord] = []
            trials_out: list[dict[str, Any]] = []
            stopped = False
            total_llm_calls = 0
            total_tokens = 0
            peak_rss_mb = 0.0
            resolved_model_id = "deterministic"

            try:
                for trial_idx in range(1, budget + 1):
                    if session_id in self.conductor._stop_flags:
                        stopped = True
                        break
                    prop = strat.propose(profile, history, trial_idx, budget, rng)
                    res = evaluator.evaluate(profile, prop.params, strategy=strategy_name, trial_idx=trial_idx)
                    metrics = res.get("metrics") or {}
                    wns = metrics.get("worst_slack_ns")
                    hold = metrics.get("hold_slack_ns")
                    fmax = metrics.get("fmax_mhz")
                    area = metrics.get("core_area_um2")
                    power_w = metrics.get("power_total_w")
                    power_mw = round(float(power_w) * 1000.0, 4) if power_w is not None else None
                    drc = metrics.get("drc_errors")
                    drv = metrics.get("drv_total")
                    rss = float(res.get("peak_rss_mb", 0.0) or 0.0)
                    dur = round(float(res.get("duration_s", 0.0) or 0.0), 3)
                    clk = float(res.get("clock_period_ns", prop.params.get("clock_period_ns", profile.clock.default_period_ns)))

                    rec = TrialRecord(
                        trial_idx=trial_idx,
                        run_id=str(res.get("run_id") or f"{opt_id}_t{trial_idx:02d}"),
                        design_id=profile.id,
                        strategy=strategy_name,
                        clock_period_ns=clk,
                        params=dict(res.get("params") or prop.params),
                        status=str(res.get("status", "ok")),
                        valid=bool(res.get("valid", False)),
                        validity_reasons=tuple(res.get("validity_reasons") or ()),
                        setup_wns_ns=float(wns) if wns is not None else None,
                        hold_wns_ns=float(hold) if hold is not None else None,
                        fmax_mhz=float(fmax) if fmax is not None else None,
                        core_area_um2=float(area) if area is not None else None,
                        power_total_w=float(power_w) if power_w is not None else None,
                        drc_errors=int(drc) if drc is not None else None,
                        drv_violations=int(drv) if drv is not None else None,
                        duration_s=dur,
                        peak_rss_mb=rss,
                        fidelity=str(res.get("fidelity", eval_mode)),
                        rationale=prop.rationale,
                        llm_calls=prop.llm_calls,
                        prompt_tokens=prop.prompt_tokens,
                        completion_tokens=prop.completion_tokens,
                        total_tokens=prop.total_tokens,
                        model_id=prop.model_id,
                        rag_mode=rag_mode,
                        rag_hits=prop.rag_hits,
                        skill_specs=prop.skill_specs,
                    )
                    history.append(rec)

                    total_llm_calls += int(prop.llm_calls)
                    total_tokens += int(prop.total_tokens)
                    peak_rss_mb = max(peak_rss_mb, rss)
                    trial_model = prop.model_id or "deterministic"
                    if prop.model_id:
                        resolved_model_id = prop.model_id

                    rep_dir = self.backend.orfs_flow / "reports" / profile.platform / profile.design / rec.run_id
                    trial_imgs = (
                        sorted(f.name for f in rep_dir.glob("*") if f.suffix.lower() in (".webp", ".png"))
                        if rep_dir.is_dir()
                        else []
                    )
                    trial_dict = {
                        "trial_idx": trial_idx,
                        "budget": budget,
                        "run_id": rec.run_id,
                        "platform": profile.platform,
                        "design": profile.design,
                        "images": trial_imgs,
                        "branch_label": f"cand_{trial_idx:02d}",
                        "clock_period_ns": round(clk, 4),
                        "params": dict(rec.params),
                        "status": rec.status,
                        "valid": rec.valid,
                        "wns_ns": round(float(wns), 6) if wns is not None else None,
                        "fmax_mhz": round(float(fmax), 2) if fmax is not None else None,
                        "area_um2": round(float(area), 2) if area is not None else None,
                        "power_mw": power_mw,
                        "drc_errors": int(drc) if drc is not None else None,
                        "drv_violations": int(drv) if drv is not None else None,
                        "peak_rss_mb": round(rss, 1),
                        "duration_s": dur,
                        "llm_calls": int(prop.llm_calls),
                        "total_tokens": int(prop.total_tokens),
                        "model_id": trial_model,
                        "rationale": prop.rationale,
                        "rag_hits": list(prop.rag_hits),
                        "skill_specs": list(prop.skill_specs),
                    }
                    trials_out.append(trial_dict)

                    snapshot = {
                        "opt_id": opt_id,
                        "status": "running",
                        "profile_id": profile.id,
                        "strategy": strategy_name,
                        "rag_mode": rag_mode,
                        "eval_mode": eval_mode,
                        "budget": budget,
                        "model_id": resolved_model_id,
                        "llm_calls": total_llm_calls,
                        "total_tokens": total_tokens,
                        "peak_rss_mb": round(peak_rss_mb, 1),
                        "rag_hits": sorted({h for tr in trials_out for h in tr.get("rag_hits", [])}),
                        "skill_specs": sorted({s for tr in trials_out for s in tr.get("skill_specs", [])}),
                        "trials": list(trials_out),
                        "best_trial": None,
                        "stopped": False,
                    }
                    with self._lock:
                        self._v2_optimize_results[session_id] = snapshot

                    ev_trial = self.bus.publish(
                        "optimize_trial_finished",
                        session_id=session_id,
                        opt_id=opt_id,
                        strategy=strategy_name,
                        rag_mode=rag_mode,
                        eval_mode=eval_mode,
                        trial=trial_dict,
                    )
                    self.conductor.mission_logs.setdefault(session_id, []).append(ev_trial)

                valid_trials = [t for t in trials_out if t["valid"]]
                best_trial = (
                    min(valid_trials, key=lambda t: t["clock_period_ns"])
                    if valid_trials
                    else None
                )
                summary = {
                    "opt_id": opt_id,
                    "status": "stopped" if stopped else "completed",
                    "profile_id": profile.id,
                    "strategy": strategy_name,
                    "rag_mode": rag_mode,
                    "eval_mode": eval_mode,
                    "budget": budget,
                    "valid_count": len(valid_trials),
                    "total_count": len(trials_out),
                    "model_id": resolved_model_id,
                    "llm_calls": total_llm_calls,
                    "total_tokens": total_tokens,
                    "peak_rss_mb": round(peak_rss_mb, 1),
                    "rag_hits": sorted({h for tr in trials_out for h in tr.get("rag_hits", [])}),
                    "skill_specs": sorted({s for tr in trials_out for s in tr.get("skill_specs", [])}),
                    "best_trial": best_trial,
                    "trials": trials_out,
                    "stopped": stopped,
                }
                with self._lock:
                    self._v2_optimize_results[session_id] = summary
                ev_done = self.bus.publish("optimize_completed", session_id=session_id, summary=summary)
                self.conductor.mission_logs.setdefault(session_id, []).append(ev_done)
                return summary
            except Exception as exc:
                ev_err = self.bus.publish(
                    "optimize_error",
                    session_id=session_id,
                    opt_id=opt_id,
                    strategy=strategy_name,
                    error=str(exc),
                )
                self.conductor.mission_logs.setdefault(session_id, []).append(ev_err)
                return {"status": "error", "opt_id": opt_id, "error": str(exc)}

        self.scheduler.submit_heavy(f"{session_id}:opt:{proposal['strategy']}", _run_opt)

    def stop_run(self, session_id: str) -> dict[str, Any]:
        self.conductor.request_stop(session_id)
        return {"status": "stop_requested", "session_id": session_id}

    def analyze_checkpoint(
        self, session_id: str, *, checkpoint_id: str, question: str = "Analyze timing and power"
    ) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        cp = sess.ledger.get_checkpoint(checkpoint_id)

        def _q(cmd: str) -> str:
            return str(self.run_tcl_query(session_id, checkpoint_id=checkpoint_id, command=cmd).get("output", ""))

        result = Analyst().analyze(
            checkpoint=cp, query_fn=_q, orfs_flow=self.backend.orfs_flow, question=question
        )
        ev = self.bus.publish("analysis_posted", session_id=session_id, analysis=result)
        self.conductor.mission_logs.setdefault(session_id, []).append(ev)
        return result

    def compare_session_checkpoints(self, session_id: str, *, cp_a: str, cp_b: str) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        comp = compare_checkpoints(
            sess.ledger.get_checkpoint(cp_a), sess.ledger.get_checkpoint(cp_b), self.backend.orfs_flow
        )
        ev = self.bus.publish("comparison_posted", session_id=session_id, comparison=comp)
        self.conductor.mission_logs.setdefault(session_id, []).append(ev)
        return comp

    def fork_async(self, session_id: str, *, stage: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        from pdagent.execution.stage_catalog import STAGE_ORDER

        idx = STAGE_ORDER.index(stage)
        parent_cp = sess.latest_checkpoint(STAGE_ORDER[idx - 1]) if idx > 0 else None
        if parent_cp is None:
            raise ValueError(f"No parent checkpoint available before {stage!r}")
        sess.rollback_to_checkpoint(parent_cp.checkpoint_id, reason=f"Manual fork at {stage} with {params or {}}")
        plan = self.conductor.propose_plan(sess, f"Fork from {stage} to signoff with {params or {}}", mode="guided")
        plan.stages = list(STAGE_ORDER[idx:])
        plan.knobs.update(params or {})

        def _run_fork():
            self.close_all_shells()
            return self.conductor.execute_plan(sess, plan.plan_id)

        self.scheduler.submit_heavy(f"{session_id}:fork:{stage}", _run_fork)
        return {"status": "queued", "plan_id": plan.plan_id, "branch_id": sess.active_branch_id}

    def run_eco_async(
        self,
        session_id: str,
        *,
        checkpoint_id: str,
        operation: ECOOperation | str = ECOOperation.REPAIR_TIMING_SETUP,
        flags: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        eco_cmd = build_eco_command(operation, flags=flags)
        op_value = operation.value if isinstance(operation, ECOOperation) else ECOOperation(operation.strip()).value
        sess = self.get_or_create_session(session_id)

        def _exec():
            self.close_all_shells()
            out = ECOOperator().run_setup_eco(
                session=sess, base_checkpoint_id=checkpoint_id, operation=op_value, flags=flags
            )
            ev = self.bus.publish(
                "comparison_posted",
                session_id=session_id,
                comparison={
                    "cp_a": checkpoint_id,
                    "cp_b": out.get("new_checkpoint_id") or "eco_failed",
                    "rows": out["rows"],
                },
            )
            self.conductor.mission_logs.setdefault(session_id, []).append(ev)
            return out

        self.scheduler.submit_heavy(f"{session_id}:eco:{checkpoint_id}", _exec)
        return {"status": "queued", "checkpoint_id": checkpoint_id, "operation": op_value, "eco_command": eco_cmd}
