"""Deterministic Sandbox ECO Operator: runs approved ECO on a copied ODB and records a new branch."""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
from typing import Any

from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.execution.orfs_backend import StageExecutionResult, compute_config_fingerprint, sha256_file
from pdagent.execution.stage_catalog import OPENROAD_BIN
from pdagent.runner import _load_orfs_env, openroad_lock
from pdagent.session.flow_session import FlowSession

_WNS_RE = re.compile(r"wns\s+(?:max\s+)?([+-]?\d+(?:\.\d+)?)")
_TNS_RE = re.compile(r"tns\s+(?:max\s+)?([+-]?\d+(?:\.\d+)?)")


def _parse_wns_tns(text: str) -> tuple[float | None, float | None]:
    wm = _WNS_RE.search(text or "")
    tm = _TNS_RE.search(text or "")
    return (float(wm.group(1)) if wm else None, float(tm.group(1)) if tm else None)


class ECOOperator:
    """Applies approved setup-timing ECO on a copied checkpoint inside an isolated sandbox variant."""

    def run_setup_eco(
        self,
        *,
        session: FlowSession,
        base_checkpoint_id: str,
        eco_tcl: str = "repair_timing -setup",
        timeout_s: int = 120,
    ) -> dict[str, Any]:
        base_cp = session.ledger.get_checkpoint(base_checkpoint_id)
        state = session.mental_model.state
        attempt_num = len(state["attempts"]) + 1
        attempt_id = f"attempt_{attempt_num:03d}"
        variant = f"{state['session_id']}_eco_{attempt_num:03d}"
        platform, design = base_cp.platform, base_cp.design

        # Fork a non-destructive ECO branch from base_cp
        br = session.ledger.create_rollback_branch(
            from_checkpoint_id=base_cp.checkpoint_id,
            parent_branch_id=session.active_branch_id,
            reason=f"Sandbox ECO: {eco_tcl}",
        )
        out_dir = session.backend.orfs_flow / "results" / platform / design / variant
        out_dir.mkdir(parents=True, exist_ok=True)
        out_odb = out_dir / Path(base_cp.odb_path).name
        out_sdc = out_dir / Path(base_cp.sdc_path).name if base_cp.sdc_path else None
        shutil.copy2(base_cp.odb_path, out_odb)
        if base_cp.sdc_path and out_sdc and Path(base_cp.sdc_path).is_file():
            shutil.copy2(base_cp.sdc_path, out_sdc)

        # Find platform liberty files for STA inside OpenROAD
        lib_dir = session.backend.orfs_flow / "platforms" / platform / "lib"
        libs = sorted(lib_dir.glob("*.lib")) if lib_dir.is_dir() else []
        lib_cmds = "\n".join(f"read_liberty {p}" for p in libs)
        script = (
            f"{lib_cmds}\n"
            f"read_db {out_odb}\n"
            + (f"read_sdc {out_sdc}\n" if out_sdc and out_sdc.is_file() else "")
            + "puts {=== BEFORE ===}\nreport_wns\nreport_tns\n"
            + f"{eco_tcl}\n"
            + f"write_db {out_odb}\n"
            + "puts {=== AFTER ===}\nreport_wns\nreport_tns\nexit\n"
        )
        tcl_path = out_dir / "sandbox_eco.tcl"
        tcl_path.write_text(script, encoding="utf-8")

        env = _load_orfs_env()
        with openroad_lock(session.backend.lock_path):
            proc = subprocess.run(
                [OPENROAD_BIN, "-no_init", "-exit", str(tcl_path)],
                capture_output=True, text=True, timeout=timeout_s, env=env, check=False,
            )
        combined = (proc.stdout or "") + "\n" + (proc.stderr or "")
        before_part, _, after_part = combined.partition("=== AFTER ===")
        wns_before, tns_before = _parse_wns_tns(before_part)
        wns_after, tns_after = _parse_wns_tns(after_part)

        res = StageExecutionResult(
            stage=base_cp.stage, platform=platform, design=design, variant=variant,
            input_variant=base_cp.variant,
            config_fingerprint=compute_config_fingerprint(platform, design, base_cp.stage, {"ECO": eco_tcl}, base_cp.variant),
            command=[OPENROAD_BIN, "-no_init", "-exit", str(tcl_path)],
            returncode=proc.returncode, status="ok" if proc.returncode == 0 else "failed",
            duration_s=0.0, results_dir=str(out_dir), log_dir=str(out_dir),
            odb_path=str(out_odb), odb_sha256=sha256_file(out_odb),
            sdc_path=str(out_sdc) if out_sdc else None, sdc_sha256=sha256_file(out_sdc) if out_sdc else None,
            output_tail=combined[-800:], fidelity=base_cp.fidelity, is_full_foundry_signoff=False,
            error=None if proc.returncode == 0 else f"Sandbox ECO exited with {proc.returncode}",
        )
        new_cp: CheckpointRecord | None = None
        if res.status == "ok":
            new_cp = session.ledger.record_from_stage_result(
                result=res, branch_id=br.branch_id, attempt_id=attempt_id,
                parent_checkpoint_id=base_cp.checkpoint_id,
                metrics={"wns_ns": wns_after, "tns_ns": tns_after, "eco": eco_tcl},
                verification_status="unverified",
            )
            state["active_branch"]["branch_id"] = br.branch_id
            session.mental_model.save()
        return {
            "status": res.status,
            "branch_id": br.branch_id,
            "base_checkpoint_id": base_cp.checkpoint_id,
            "new_checkpoint_id": new_cp.checkpoint_id if new_cp else None,
            "eco_tcl": eco_tcl,
            "rows": [
                {"metric": "Setup WNS (ns)", "before": wns_before, "after": wns_after, "delta": round(wns_after - wns_before, 4) if wns_before is not None and wns_after is not None else None},
                {"metric": "Setup TNS (ns)", "before": tns_before, "after": tns_after, "delta": round(tns_after - tns_before, 4) if tns_before is not None and tns_after is not None else None},
            ],
            "error": res.error,
        }
