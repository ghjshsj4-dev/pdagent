"""v0.9 Workbench backend controller: FlowSession + SuperAgent + CorrectionEngine + OpenROADShell."""
from __future__ import annotations

from pathlib import Path
import threading
from typing import Any

from pdagent.agents.super_agent import SuperAgent
from pdagent.correction import CorrectionEngine
from pdagent.execution.or_shell import OpenROADShell
from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.session import FlowSession

DEFAULT_SESSION_ROOT = Path("runs/sessions")


class WorkbenchV09Controller:
    """Thread-safe controller backing the v0.9 Stage Pipeline Bar and Live Tcl Console."""

    def __init__(self, session_root: Path = DEFAULT_SESSION_ROOT) -> None:
        self.session_root = Path(session_root)
        self._lock = threading.Lock()
        self._sessions: dict[str, FlowSession] = {}
        self._agent = SuperAgent()
        self._corr = CorrectionEngine()
        self._shell = OpenROADShell(access_mode="READ_ONLY")

    def _get_session(self, design: str = "gcd", platform: str = "nangate45") -> FlowSession:
        key = f"{platform}_{design}"
        if key in self._sessions:
            return self._sessions[key]
        sdir = self.session_root / f"ui_{key}"
        if (sdir / "state.json").exists():
            sess = FlowSession.load(sdir)
        else:
            sess = FlowSession.create(sdir, session_id=f"ui_{design}", platform=platform, design=design)
        self._sessions[key] = sess
        return sess

    def get_state(self, design: str = "gcd", platform: str = "nangate45") -> dict[str, Any]:
        with self._lock:
            sess = self._get_session(design=design, platform=platform)
            st = sess.mental_model.state
            latest = sess.latest_checkpoint()
            if latest:
                self._shell.mark_stale_if_changed(latest.checkpoint_id, latest.odb_sha256)
            return {
                "session_id": st["session_id"],
                "design": design,
                "platform": platform,
                "active_branch": st["active_branch"],
                "stage_order": list(STAGE_ORDER),
                "stages": st["stages"],
                "latest_checkpoint": latest.to_dict() if latest else None,
                "checkpoints": [c.to_dict() for c in sess.ledger.list_checkpoints()],
                "branches": [b.to_dict() for b in sess.ledger.list_branches()],
                "shell": self._shell.status(),
            }

    def run_stage(
        self,
        *,
        stage: str,
        design: str = "gcd",
        platform: str = "nangate45",
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            sess = self._get_session(design=design, platform=platform)
            # Release inspector process during heavy stage write to keep RAM low on 8GB Codespaces.
            if self._shell.is_alive():
                self._shell.close()
            try:
                res, cp = sess.run_stage(stage=stage, params=params or {})
            except Exception as exc:
                return {"ok": False, "error": str(exc), "state": self._snapshot_unlocked(sess)}

            correction = None
            if res.status != "ok":
                dec = self._corr.decide(
                    session=sess,
                    stage=stage,
                    log_text=res.output_tail,
                    log_dir=res.log_dir,
                    current_params=params or {},
                )
                correction = {
                    "action": dec.action,
                    "target_stage": dec.target_stage,
                    "suggested_params": dec.suggested_params,
                    "requires_hitl": dec.requires_hitl,
                    "reason": dec.reason,
                    "failure_code": dec.failure_code,
                }
            return {
                "ok": res.status == "ok",
                "result": res.to_dict(),
                "checkpoint": cp.to_dict() if cp else None,
                "correction": correction,
                "state": self._snapshot_unlocked(sess),
            }

    def rollback(
        self,
        *,
        checkpoint_id: str,
        reason: str = "User-approved rollback from Workbench UI",
        design: str = "gcd",
        platform: str = "nangate45",
    ) -> dict[str, Any]:
        with self._lock:
            sess = self._get_session(design=design, platform=platform)
            if self._shell.is_alive():
                self._shell.close()
            br = sess.rollback_to_checkpoint(checkpoint_id, reason=reason)
            return {"ok": True, "branch": br.to_dict(), "state": self._snapshot_unlocked(sess)}

    def tcl_query(self, *, command: str, design: str = "gcd", platform: str = "nangate45") -> dict[str, Any]:
        with self._lock:
            sess = self._get_session(design=design, platform=platform)
            latest = sess.latest_checkpoint()
            if latest is None:
                return {
                    "ok": False,
                    "error": "No accepted checkpoint yet. Run at least 'synth' or 'floorplan' first.",
                    "shell": self._shell.status(),
                }
            self._shell.mark_stale_if_changed(latest.checkpoint_id, latest.odb_sha256)
            if not self._shell.is_alive() or self._shell.is_stale or self._shell.loaded_checkpoint_id != latest.checkpoint_id:
                lr = self._shell.load_checkpoint(latest)
                if not lr.ok:
                    return {"ok": False, "error": lr.error or "Failed to load checkpoint.", "shell": self._shell.status()}
            try:
                qr = self._shell.query(command)
                return {"ok": qr.ok, "result": qr.to_dict(), "shell": self._shell.status()}
            except Exception as exc:
                return {"ok": False, "error": str(exc), "shell": self._shell.status()}

    def _snapshot_unlocked(self, sess: FlowSession) -> dict[str, Any]:
        st = sess.mental_model.state
        latest = sess.latest_checkpoint()
        return {
            "session_id": st["session_id"],
            "active_branch": st["active_branch"],
            "stage_order": list(STAGE_ORDER),
            "stages": st["stages"],
            "latest_checkpoint": latest.to_dict() if latest else None,
            "shell": self._shell.status(),
        }
