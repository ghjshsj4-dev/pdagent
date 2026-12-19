"""PDAgentDaemon: owns sessions, EventBus, JobScheduler, and OpenROADShell pool."""
from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
import re
import threading
import time
import uuid
from typing import Any

from pdagent.execution.or_shell import OpenROADShell
from pdagent.execution.orfs_backend import ORFSBackend
from pdagent.server.bus import EventBus
from pdagent.server.governor import JobScheduler, MemoryGovernor
from pdagent.session.flow_session import FlowSession
from pdagent.v1.analyst import Analyst, compare_checkpoints
from pdagent.v1.conductor import Conductor
from pdagent.v1.eco_operator import ECOOperation, ECOOperator, build_eco_command

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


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

    def list_sessions(self) -> list[str]:
        disk = [p.name for p in self.sessions_root.iterdir() if p.is_dir() and (p / "state.json").is_file()]
        with self._lock:
            return sorted(set(disk) | set(self._sessions.keys()))

    def get_or_create_session(
        self, session_id: str, *, design: str = "gcd", platform: str = "nangate45"
    ) -> FlowSession:
        if not _SAFE_ID.match(session_id):
            raise ValueError(f"Invalid session_id: {session_id!r}")
        with self._lock:
            if session_id in self._sessions:
                return self._sessions[session_id]
            sdir = self.sessions_root / session_id
            if (sdir / "state.json").is_file():
                sess = FlowSession.load(sdir, backend=self.backend)
            else:
                sess = FlowSession.create(sdir, session_id=session_id, platform=platform, design=design, backend=self.backend)
            self._sessions[session_id] = sess
        self.bus.publish("session_ready", session_id=session_id, design=design, platform=platform)
        return sess

    def get_state(self, session_id: str) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        return {
            "session_id": session_id,
            "state": sess.mental_model.state,
            "branches": [b.to_dict() for b in sess.ledger.list_branches()],
            "checkpoints": [c.to_dict() for c in sess.ledger.list_checkpoints()],
            "recent_events": sess.mental_model.read_events()[-50:],
            "mission_log": self.conductor.mission_logs.get(session_id, [])[-100:],
            "gate_results": self.conductor.gate_results,
            "resources": self.scheduler.snapshot().to_dict(),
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
            out = res_q.stdout if hasattr(res_q, "stdout") else (res_q.output if hasattr(res_q, "output") else (res_q.get("stdout", res_q.get("output", str(res_q))) if isinstance(res_q, dict) else str(res_q)))
            dur = round(time.monotonic() - t0, 4)
            payload = {"session_id": session_id, "checkpoint_id": checkpoint_id, "command": command, "output": out, "duration_s": dur}
            self.bus.publish("tcl_executed", **payload)
            return payload

        return self.scheduler.submit_light(_query).result(timeout=30)

    def shutdown(self) -> None:
        self.close_all_shells()
        self.scheduler.shutdown()

    def propose_plan(self, session_id: str, *, goal: str, mode: str = "guided") -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        return self.conductor.propose_plan(sess, goal=goal, mode=mode).to_dict()

    def approve_async(self, session_id: str, *, plan_id: str | None = None, change_id: str | None = None) -> dict[str, Any]:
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

    def stop_run(self, session_id: str) -> dict[str, Any]:
        self.conductor.request_stop(session_id)
        return {"status": "stop_requested", "session_id": session_id}

    def analyze_checkpoint(self, session_id: str, *, checkpoint_id: str, question: str = "Analyze timing and power") -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        cp = sess.ledger.get_checkpoint(checkpoint_id)
        def _q(cmd: str) -> str:
            return str(self.run_tcl_query(session_id, checkpoint_id=checkpoint_id, command=cmd).get("output", ""))
        result = Analyst().analyze(checkpoint=cp, query_fn=_q, orfs_flow=self.backend.orfs_flow, question=question)
        ev = self.bus.publish("analysis_posted", session_id=session_id, analysis=result)
        self.conductor.mission_logs.setdefault(session_id, []).append(ev)
        return result

    def compare_session_checkpoints(self, session_id: str, *, cp_a: str, cp_b: str) -> dict[str, Any]:
        sess = self.get_or_create_session(session_id)
        comp = compare_checkpoints(sess.ledger.get_checkpoint(cp_a), sess.ledger.get_checkpoint(cp_b), self.backend.orfs_flow)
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
            out = ECOOperator().run_setup_eco(session=sess, base_checkpoint_id=checkpoint_id, operation=op_value, flags=flags)
            ev = self.bus.publish("comparison_posted", session_id=session_id, comparison={"cp_a": checkpoint_id, "cp_b": out.get("new_checkpoint_id") or "eco_failed", "rows": out["rows"]})
            self.conductor.mission_logs.setdefault(session_id, []).append(ev)
            return out

        self.scheduler.submit_heavy(f"{session_id}:eco:{checkpoint_id}", _exec)
        return {"status": "queued", "checkpoint_id": checkpoint_id, "operation": op_value, "eco_command": eco_cmd}
