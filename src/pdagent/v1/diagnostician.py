"""Deterministic error-code skill loader, Diagnostician, and ranked Strategist (P4)."""
from __future__ import annotations

from pathlib import Path
import re
import uuid
from typing import Any

from pdagent.correction import OscillationDetector, classify_failure
from pdagent.design.registry import resolve_profile
from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.session.flow_session import FlowSession
from pdagent.v1.contracts import ChangeSet, Incident, RootCause

_SKILLS_ROOT = Path(__file__).resolve().parent.parent / "skills"


def load_error_skill(error_code: str, skills_root: Path = _SKILLS_ROOT) -> dict[str, Any] | None:
    if not skills_root.is_dir():
        return None
    for smd in sorted(skills_root.glob("err-*/SKILL.md")):
        txt = smd.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"error_codes:\s*\[([^\]]+)\]", txt)
        if m and error_code in [c.strip().strip("'\"") for c in m.group(1).split(",")]:
            return {"name": smd.parent.name, "path": str(smd), "body": txt}
    return None


def extract_error_lines(stage: str, log_dir: str | None, fallback_text: str = "") -> list[str]:
    hits: list[str] = []
    if log_dir and Path(log_dir).is_dir():
        prefix = {"synth": "1_", "floorplan": "2_", "place": "3_", "cts": "4_", "route": "5_", "finish": "6_"}.get(stage, "")
        for lf in sorted(Path(log_dir).glob(f"{prefix}*.log")):
            for lineno, line in enumerate(lf.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
                if "[ERROR" in line or "overflow" in line.lower():
                    hits.append(f"{lf.name}:{lineno}: {line.strip()[:140]}")
                    if len(hits) >= 6:
                        return hits
    if not hits and fallback_text:
        for line in fallback_text.splitlines():
            if "[ERROR" in line:
                hits.append(line.strip()[:140])
    return hits[:6]


class Diagnostician:
    def diagnose(self, incident: Incident, log_dir: str | None = None) -> tuple[RootCause, dict[str, Any] | None]:
        fc = classify_failure(incident.stage, incident.output_tail, log_dir=log_dir)
        skill = load_error_skill(fc.code)
        ev = extract_error_lines(incident.stage, log_dir, incident.output_tail)
        if skill:
            ev.append(f"skill:{skill['name']}")
        hyp = f"{fc.code} ({fc.category}) in {incident.stage}" + (f"; likely upstream cause in {fc.upstream_root_cause_stage}" if fc.upstream_root_cause_stage else "")
        conf = 0.85 if skill else 0.45
        return RootCause(hypothesis=hyp, category=fc.category, upstream_stage=fc.upstream_root_cause_stage, confidence=conf, evidence=ev), skill


class Strategist:
    """Produces ranked ChangeSet options from error-code skills, design guards, and oscillation history."""

    def propose(
        self,
        *,
        session: FlowSession,
        incident: Incident,
        root_cause: RootCause,
        current_knobs: dict[str, Any],
        target_end_stage: str = "finish",
    ) -> list[ChangeSet]:
        design = session.mental_model.state["design"]["design"]
        platform = session.mental_model.state["design"]["platform"]
        profile = resolve_profile(design=design, platform=platform)
        fixed_fp = bool(getattr(profile, "floorplan_def", None) or current_knobs.get("FLOORPLAN_DEF"))
        code = (incident.error_codes or ["UNKNOWN"])[0]
        end_idx = STAGE_ORDER.index(target_end_stage) if target_end_stage in STAGE_ORDER else len(STAGE_ORDER) - 1

        def _parent_cp(stage: str) -> str | None:
            idx = STAGE_ORDER.index(stage)
            if idx == 0:
                return None
            cp = session.latest_checkpoint(STAGE_ORDER[idx - 1])
            return cp.checkpoint_id if cp else None

        options: list[ChangeSet] = []
        if code == "GRT-0118":
            addon = max(0.0, round(float(current_knobs.get("PLACE_DENSITY_LB_ADDON", 0.20)) - 0.05, 2))
            options.append(ChangeSet(
                change_id=f"chg_{uuid.uuid4().hex[:6]}", kind="rollback", target_stage="place",
                base_checkpoint_id=_parent_cp("place"), params_delta={"PLACE_DENSITY_LB_ADDON": addon},
                est_cost_stages=end_idx - STAGE_ORDER.index("place") + 1,
                rationale=f"Option 1: Fork from Placement with PLACE_DENSITY_LB_ADDON={addon} to relieve routing congestion.",
            ))
            if not fixed_fp:
                util = max(35.0, round(float(current_knobs.get("CORE_UTILIZATION", 60.0)) - 10.0, 1))
                options.append(ChangeSet(
                    change_id=f"chg_{uuid.uuid4().hex[:6]}", kind="rollback", target_stage="floorplan",
                    base_checkpoint_id=_parent_cp("floorplan"), params_delta={"CORE_UTILIZATION": util},
                    est_cost_stages=end_idx - STAGE_ORDER.index("floorplan") + 1,
                    rationale=f"Option 2: Fork from Floorplan with CORE_UTILIZATION={util}% for extra routing tracks.",
                ))
        elif code == "DPL-0033":
            if not fixed_fp:
                util = max(35.0, round(float(current_knobs.get("CORE_UTILIZATION", 60.0)) - 10.0, 1))
                kind = "retry" if incident.stage == "floorplan" else "rollback"
                options.append(ChangeSet(
                    change_id=f"chg_{uuid.uuid4().hex[:6]}", kind=kind, target_stage="floorplan",
                    base_checkpoint_id=_parent_cp("floorplan"), params_delta={"CORE_UTILIZATION": util},
                    est_cost_stages=end_idx - STAGE_ORDER.index("floorplan") + 1,
                    rationale=f"Option 1: Lower CORE_UTILIZATION to {util}% to give legalizer headroom.",
                ))
            addon = max(0.0, round(float(current_knobs.get("PLACE_DENSITY_LB_ADDON", 0.20)) - 0.05, 2))
            options.append(ChangeSet(
                change_id=f"chg_{uuid.uuid4().hex[:6]}", kind="rollback" if incident.stage != "place" else "retry",
                target_stage="place", base_checkpoint_id=_parent_cp("place"),
                params_delta={"PLACE_DENSITY_LB_ADDON": addon},
                est_cost_stages=end_idx - STAGE_ORDER.index("place") + 1,
                rationale=f"Option 2: Spread cells in Placement with PLACE_DENSITY_LB_ADDON={addon}.",
            ))

        if not options:
            options.append(ChangeSet(
                change_id=f"chg_{uuid.uuid4().hex[:6]}", kind="escalate", target_stage=root_cause.upstream_stage,
                base_checkpoint_id=None, params_delta={}, est_cost_stages=0,
                rationale=f"{code} ({root_cause.category}) requires targeted manual review (not an automatic utilization knob).",
            ))
        return options
