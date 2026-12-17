"""Hard signoff gates, multi-fidelity filtering, and Pareto PPA frontier engine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from pdagent.metrics import evaluate_validity
from pdagent.verification.manifest import VALID_FIDELITIES

# Objective metric -> direction ("max" or "min")
DEFAULT_OBJECTIVES: dict[str, str] = {
    "fmax_mhz": "max",
    "power_total_w": "min",
    "core_area_um2": "min",
}


@dataclass(frozen=True)
class GateResult:
    passed: bool
    reasons: tuple[str, ...]
    fidelity: str


@dataclass(frozen=True)
class ParetoReport:
    fidelity: str
    objectives: dict[str, str]
    frontier: tuple[str, ...]
    dominated: dict[str, tuple[str, ...]]
    excluded: dict[str, str]


def evaluate_hard_gates(
    status: str,
    metrics: dict[str, Any],
    *,
    fidelity: str = "detailed_route",
) -> GateResult:
    if fidelity not in VALID_FIDELITIES:
        raise ValueError(f"Invalid fidelity {fidelity!r}. Expected one of {VALID_FIDELITIES}")
    verdict = evaluate_validity(status, metrics)
    return GateResult(
        passed=bool(verdict["valid"]),
        reasons=tuple(verdict["reasons"]),
        fidelity=fidelity,
    )


def _dominates(
    a_metrics: dict[str, Any],
    b_metrics: dict[str, Any],
    objectives: dict[str, str],
) -> bool:
    strictly_better = False
    for key, direction in objectives.items():
        av = float(a_metrics[key])
        bv = float(b_metrics[key])
        if direction == "max":
            if av < bv:
                return False
            if av > bv:
                strictly_better = True
        elif direction == "min":
            if av > bv:
                return False
            if av < bv:
                strictly_better = True
        else:
            raise ValueError(f"Invalid objective direction {direction!r} for {key!r}")
    return strictly_better


def compute_pareto_frontier(
    records: list[dict[str, Any]],
    *,
    fidelity: str = "detailed_route",
    objectives: dict[str, str] | None = None,
    require_valid: bool = True,
) -> ParetoReport:
    if fidelity not in VALID_FIDELITIES:
        raise ValueError(f"Invalid fidelity {fidelity!r}. Expected one of {VALID_FIDELITIES}")
    objs = dict(objectives or DEFAULT_OBJECTIVES)

    eligible: list[tuple[str, dict[str, Any]]] = []
    excluded: dict[str, str] = {}

    for rec in records:
        rid = str(rec["run_id"])
        rec_fid = str(rec.get("fidelity", "detailed_route"))
        if rec_fid != fidelity:
            excluded[rid] = f"fidelity_mismatch({rec_fid}!={fidelity})"
            continue
        metrics = rec.get("metrics") or {}
        if require_valid:
            gate = evaluate_hard_gates(str(rec.get("status", "unknown")), metrics, fidelity=rec_fid)
            if not gate.passed:
                excluded[rid] = f"failed_hard_gates({','.join(gate.reasons)})"
                continue
        missing = [k for k in objs if metrics.get(k) is None]
        if missing:
            excluded[rid] = f"missing_objectives({','.join(missing)})"
            continue
        eligible.append((rid, metrics))

    frontier: list[str] = []
    dominated: dict[str, tuple[str, ...]] = {}
    for rid, m in eligible:
        dom_by = [other_id for other_id, om in eligible if other_id != rid and _dominates(om, m, objs)]
        if dom_by:
            dominated[rid] = tuple(sorted(dom_by))
        else:
            frontier.append(rid)

    eligible_map = dict(eligible)
    if "fmax_mhz" in objs:
        frontier.sort(key=lambda r: float(eligible_map[r]["fmax_mhz"]), reverse=True)
    else:
        frontier.sort()

    return ParetoReport(
        fidelity=fidelity,
        objectives=objs,
        frontier=tuple(frontier),
        dominated=dominated,
        excluded=excluded,
    )
