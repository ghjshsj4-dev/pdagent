"""Failure classifier, oscillation detector, and Local/Global correction policy."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from pdagent.session.flow_session import FlowSession

_ERROR_CODE_RE = re.compile(r"\[ERROR\s+([A-Z]+-\d+)\]")


@dataclass(frozen=True)
class FailureClassification:
    code: str
    category: str  # "placement_legality" | "routing_congestion" | "power_grid" | "macro_placement" | "sta_env" | "unknown"
    stage: str
    upstream_root_cause_stage: str | None
    evidence: str


@dataclass(frozen=True)
class CorrectionDecision:
    action: str  # "local_retry" | "global_rollback" | "escalate_hitl" | "stop"
    target_stage: str | None
    suggested_params: dict[str, Any] = field(default_factory=dict)
    requires_hitl: bool = False
    reason: str = ""
    failure_code: str = "UNKNOWN"


def classify_failure(stage: str, log_text: str, log_dir: str | None = None) -> FailureClassification:
    """Classify real OpenROAD errors from stage logs (checking real log files before output_tail)."""
    from pathlib import Path
    combined = log_text or ""
    if log_dir and Path(log_dir).is_dir():
        stage_prefix = {"synth": "1_", "floorplan": "2_", "place": "3_", "cts": "4_", "route": "5_", "finish": "6_"}.get(stage, "")
        for lf in sorted(Path(log_dir).glob(f"{stage_prefix}*.log")):
            try:
                combined = lf.read_text(encoding="utf-8", errors="ignore") + "\n" + combined
            except OSError:
                pass
    codes = _ERROR_CODE_RE.findall(combined)
    preferred = [c for c in codes if c in ("DPL-0033", "GRT-0118", "PDN-0006", "MPL-0020", "STA-2141")]
    code = preferred[0] if preferred else (codes[0] if codes else "UNKNOWN")
    evidence = combined.strip()[-240:]

    if code == "DPL-0033":
        upstream = "floorplan" if stage in ("cts", "route", "place") else None
        return FailureClassification(code, "placement_legality", stage, upstream, evidence)
    if code == "GRT-0118":
        return FailureClassification(code, "routing_congestion", stage, "floorplan", evidence)
    if code == "PDN-0006":
        return FailureClassification(code, "power_grid", stage, "floorplan", evidence)
    if code == "MPL-0020":
        return FailureClassification(code, "macro_placement", stage, "floorplan", evidence)
    if code == "STA-2141":
        return FailureClassification(code, "sta_env", stage, None, evidence)
    return FailureClassification(code, "unknown", stage, None, evidence)


class OscillationDetector:
    """Tracks attempted experiment fingerprints and prevents duplicate/A-B-A loops."""

    def __init__(self) -> None:
        self._seen: set[str] = set()
        self._history: list[str] = []

    @staticmethod
    def fingerprint(parent_checkpoint_id: str | None, stage: str, config_fingerprint: str) -> str:
        return f"{parent_checkpoint_id or 'ROOT'}::{stage}::{config_fingerprint}"

    def is_duplicate_or_oscillating(self, fp: str) -> bool:
        if fp in self._seen:
            return True
        if len(self._history) >= 2 and self._history[-2] == fp:
            return True
        return False

    def record(self, fp: str) -> None:
        self._seen.add(fp)
        self._history.append(fp)

    @classmethod
    def from_events(cls, events: list[dict[str, Any]]) -> "OscillationDetector":
        det = cls()
        for ev in events:
            if ev.get("event") in ("checkpoint_created", "stage_failed") and ev.get("config_fingerprint"):
                det.record(cls.fingerprint(ev.get("parent_checkpoint_id"), str(ev.get("stage", "")), str(ev["config_fingerprint"])))
        return det


class CorrectionEngine:
    """Deterministic policy deciding local retry vs. evidence-based global rollback."""

    def __init__(self, detector: OscillationDetector | None = None) -> None:
        self.detector = detector or OscillationDetector()

    def decide(
        self,
        *,
        session: FlowSession,
        stage: str,
        log_text: str,
        current_params: dict[str, Any] | None = None,
        candidate_fingerprint: str | None = None,
        log_dir: str | None = None,
    ) -> CorrectionDecision:
        budget = session.mental_model.state["execution_budget"]
        params = dict(current_params or {})
        fc = classify_failure(stage, log_text, log_dir=log_dir)

        if budget["total_attempts_used"] >= budget["max_total_attempts"]:
            return CorrectionDecision("stop", None, {}, True, "Total attempt budget exhausted.", fc.code)

        if candidate_fingerprint and self.detector.is_duplicate_or_oscillating(candidate_fingerprint):
            return CorrectionDecision("stop", None, {}, True, f"Oscillation/duplicate detected ({fc.code}).", fc.code)

        # Upstream root-cause rollback (only utilization-driven errors, and never when FLOORPLAN_DEF is fixed).
        if fc.code in ("PDN-0006", "MPL-0020") or params.get("FLOORPLAN_DEF"):
            return CorrectionDecision("escalate_hitl", fc.upstream_root_cause_stage, {}, True, f"{fc.code} ({fc.category}) is not a CORE_UTILIZATION fix; escalate for targeted {fc.category} review.", fc.code)
        if fc.upstream_root_cause_stage is not None and stage != fc.upstream_root_cause_stage:
            if budget["global_rollbacks_used"] < budget["max_global_rollbacks"]:
                prev_util = float(params.get("CORE_UTILIZATION", 60.0))
                new_util = max(25.0, round(prev_util - 10.0, 1))
                return CorrectionDecision(
                    action="global_rollback",
                    target_stage=fc.upstream_root_cause_stage,
                    suggested_params={"CORE_UTILIZATION": new_util},
                    requires_hitl=True,
                    reason=f"{fc.code} ({fc.category}) in {stage} indicates tight {fc.upstream_root_cause_stage}; propose rollback with CORE_UTILIZATION={new_util}.",
                    failure_code=fc.code,
                )
            return CorrectionDecision("escalate_hitl", None, {}, True, f"Global rollback budget exhausted for {fc.code}.", fc.code)

        # Bounded local retry within the same stage.
        local_used = int(budget["local_retries_used"].get(stage, 0))
        if local_used < int(budget["max_local_retries_per_stage"]):
            if stage == "floorplan":
                prev_util = float(params.get("CORE_UTILIZATION", 60.0))
                return CorrectionDecision(
                    action="local_retry",
                    target_stage="floorplan",
                    suggested_params={"CORE_UTILIZATION": max(25.0, round(prev_util - 5.0, 1))},
                    requires_hitl=False,
                    reason=f"Bounded local retry {local_used + 1} for {fc.code} in floorplan.",
                    failure_code=fc.code,
                )
            if stage == "place":
                prev_addon = float(params.get("PLACE_DENSITY_LB_ADDON", 0.20))
                return CorrectionDecision(
                    action="local_retry",
                    target_stage="place",
                    suggested_params={"PLACE_DENSITY_LB_ADDON": max(0.0, round(prev_addon - 0.05, 2))},
                    requires_hitl=False,
                    reason=f"Bounded local retry {local_used + 1} for {fc.code} in place.",
                    failure_code=fc.code,
                )

        return CorrectionDecision("escalate_hitl", None, {}, True, f"Escalating {fc.code} in {stage} to human review.", fc.code)
