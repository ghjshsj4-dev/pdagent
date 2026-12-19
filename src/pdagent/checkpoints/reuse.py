"""Upstream checkpoint fingerprinting and safe stage-reuse planner.

Computes cumulative stage fingerprints based on which ORFS stage owns each knob.
When a new trial only modifies downstream knobs (e.g. PLACE_DENSITY_LB_ADDON),
upstream checkpoints (e.g. floorplan) with matching fingerprints and verified
ODB SHA-256 digests can be reused directly via FLOW_INPUT_VARIANT.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import Path
from typing import Any

from pdagent.checkpoints.ledger import CheckpointLedger, CheckpointRecord
from pdagent.design.profile import DesignProfile
from pdagent.execution.orfs_backend import sha256_file
from pdagent.execution.stage_catalog import STAGE_ORDER

# Maps each ORFS stage to the parameter keys that affect its output.
# Any parameter not listed here conservatively invalidates from "synth" onward.
STAGE_KNOB_OWNERSHIP: dict[str, frozenset[str]] = {
    "synth": frozenset({"clock_period_ns", "ABC_AREA", "REMOVE_ABC_BUFFERS", "SDC_FILE"}),
    "floorplan": frozenset({"CORE_UTILIZATION", "CORE_ASPECT_RATIO", "CORE_MARGIN"}),
    "place": frozenset({"PLACE_DENSITY", "PLACE_DENSITY_LB_ADDON", "TNS_END_PERCENT"}),
    "cts": frozenset({"CTS_CLUSTER_SIZE", "CTS_CLUSTER_DIAMETER"}),
    "route": frozenset({"ROUTING_LAYER_ADJUSTMENT", "MIN_ROUTING_LAYER", "MAX_ROUTING_LAYER"}),
    "finish": frozenset({"SKIP_REPORT_METRICS"}),
}

_ALL_KNOWN_KNOBS: frozenset[str] = frozenset().union(*STAGE_KNOB_OWNERSHIP.values())


def _canonical_params(profile: DesignProfile, params: dict[str, Any]) -> dict[str, Any]:
    """Fill in applicable profile defaults so equivalent configs produce identical hashes."""
    merged: dict[str, Any] = {
        "clock_period_ns": round(float(profile.clock.default_period_ns), 6),
    }
    for key in profile.parameters.applicable:
        if key == "clock_period_ns":
            continue
        if key in profile.parameters.defaults:
            merged[key] = profile.parameters.defaults[key]
    for key, val in params.items():
        if key == "clock_period_ns":
            merged[key] = round(float(val), 6)
        elif isinstance(val, float):
            merged[key] = round(val, 6)
        else:
            merged[key] = val
    return merged


def cumulative_stage_fingerprint(
    profile: DesignProfile,
    stage: str,
    params: dict[str, Any],
) -> str:
    """Compute SHA-256 fingerprint for `stage` over all knobs owned by synth..stage."""
    if stage not in STAGE_ORDER:
        raise ValueError(f"Unknown stage {stage!r}. Expected one of {STAGE_ORDER}")
    canonical = _canonical_params(profile, params)
    stage_idx = STAGE_ORDER.index(stage)

    included_knobs: set[str] = set()
    for s in STAGE_ORDER[: stage_idx + 1]:
        included_knobs.update(STAGE_KNOB_OWNERSHIP[s])
    # Any unrecognized custom knob conservatively taints synth (and therefore all stages).
    unknown_knobs = set(canonical.keys()) - _ALL_KNOWN_KNOBS
    included_knobs.update(unknown_knobs)

    subset = {k: canonical[k] for k in sorted(included_knobs) if k in canonical}
    payload = {
        "schema": "pdagent-reuse-v1",
        "platform": profile.platform,
        "design": profile.design,
        "stage": stage,
        "floorplan_def": profile.floorplan_def,
        "params": subset,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def compute_all_stage_fingerprints(
    profile: DesignProfile,
    params: dict[str, Any],
) -> dict[str, str]:
    """Return cumulative fingerprints for all 6 ORFS stages."""
    return {stage: cumulative_stage_fingerprint(profile, stage, params) for stage in STAGE_ORDER}


@dataclass(frozen=True)
class ReusePlan:
    design_id: str
    target_stage: str
    reusable_stage: str | None
    reusable_checkpoint_id: str | None
    input_variant: str | None
    stages_skipped: tuple[str, ...]
    stages_to_run: tuple[str, ...]
    stage_fingerprints: dict[str, str]

    @property
    def reused_upstream(self) -> bool:
        return self.reusable_stage is not None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CheckpointReusePlanner:
    """Finds the deepest verified upstream checkpoint reusable for a proposed config."""

    def __init__(self, ledger: CheckpointLedger | None = None) -> None:
        self.ledger = ledger
        # Optional in-memory index: (platform, design, stage, reuse_fp) -> CheckpointRecord
        self._index: dict[tuple[str, str, str, str], CheckpointRecord] = {}

    def register_checkpoint(
        self,
        record: CheckpointRecord,
        profile: DesignProfile,
        params: dict[str, Any],
    ) -> str:
        """Index a verified checkpoint by its cumulative stage reuse fingerprint."""
        fp = cumulative_stage_fingerprint(profile, record.stage, params)
        key = (record.platform, record.design, record.stage, fp)
        self._index[key] = record
        return fp

    def _is_checkpoint_intact(self, rec: CheckpointRecord, *, verify_disk: bool) -> bool:
        if rec.archived or rec.verification_status == "failed":
            return False
        if not verify_disk:
            return True
        if not rec.odb_path or not rec.odb_sha256:
            return False
        actual = sha256_file(Path(rec.odb_path))
        return actual is not None and actual == rec.odb_sha256

    def _find_matching_checkpoint(
        self,
        profile: DesignProfile,
        stage: str,
        fp: str,
        *,
        verify_disk: bool,
    ) -> CheckpointRecord | None:
        # 1. Check explicit reuse index first.
        key = (profile.platform, profile.design, stage, fp)
        rec = self._index.get(key)
        if rec is not None and self._is_checkpoint_intact(rec, verify_disk=verify_disk):
            return rec

        # 2. Fall back to scanning CheckpointLedger for matching config_fingerprint or metric tag.
        if self.ledger is not None:
            for cand in reversed(self.ledger.list_checkpoints()):
                if cand.platform != profile.platform or cand.design != profile.design:
                    continue
                if cand.stage != stage:
                    continue
                reuse_tag = (cand.metrics or {}).get("reuse_fingerprint")
                if cand.config_fingerprint == fp or reuse_tag == fp:
                    if self._is_checkpoint_intact(cand, verify_disk=verify_disk):
                        return cand
        return None

    def plan_reuse(
        self,
        profile: DesignProfile,
        params: dict[str, Any],
        *,
        target_stage: str = "finish",
        verify_disk: bool = True,
    ) -> ReusePlan:
        """Plan which stages can be skipped by reusing the deepest verified upstream checkpoint."""
        if target_stage not in STAGE_ORDER:
            raise ValueError(f"Unknown target_stage {target_stage!r}")
        fps = compute_all_stage_fingerprints(profile, params)
        target_idx = STAGE_ORDER.index(target_stage)
        candidate_stages = STAGE_ORDER[: target_idx + 1]

        # Search from deepest upstream stage backwards to synth.
        for idx in range(target_idx, -1, -1):
            stage = candidate_stages[idx]
            match = self._find_matching_checkpoint(
                profile,
                stage,
                fps[stage],
                verify_disk=verify_disk,
            )
            if match is not None:
                skipped = candidate_stages[: idx + 1]
                to_run = candidate_stages[idx + 1 :]
                return ReusePlan(
                    design_id=profile.id,
                    target_stage=target_stage,
                    reusable_stage=stage,
                    reusable_checkpoint_id=match.checkpoint_id,
                    input_variant=match.variant,
                    stages_skipped=skipped,
                    stages_to_run=to_run,
                    stage_fingerprints=fps,
                )

        return ReusePlan(
            design_id=profile.id,
            target_stage=target_stage,
            reusable_stage=None,
            reusable_checkpoint_id=None,
            input_variant=None,
            stages_skipped=(),
            stages_to_run=candidate_stages,
            stage_fingerprints=fps,
        )
