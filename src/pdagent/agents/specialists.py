"""Deterministic Physical Design specialist agents (pure Python stdlib)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pdagent.design import DesignProfile, inspect_sdc
from pdagent.verification import compute_pareto_frontier, evaluate_hard_gates


@dataclass(frozen=True)
class AgentFinding:
    agent: str
    status: str  # "ok" | "warning" | "critical" | "diagnosis_only"
    summary: str
    signals: dict[str, Any]
    recommendations: tuple[str, ...] = ()


class DesignAuditorAgent:
    name = "design_auditor"

    def run(self, profile: DesignProfile, sdc_path: Path | None = None) -> AgentFinding:
        audit = inspect_sdc(sdc_path) if (sdc_path and Path(sdc_path).is_file()) else None
        mode = audit.mode if audit else "modifiable"
        recs: list[str] = []
        if profile.has_floorplan_def:
            recs.append("Respect FLOORPLAN_DEF: do not tune CORE_UTILIZATION.")
        if audit and not audit.modifiable:
            recs.append("SDC has unsupported constructs: stay in diagnosis-only mode.")
        return AgentFinding(
            agent=self.name,
            status="diagnosis_only" if mode == "diagnosis_only" else "ok",
            summary=f"{profile.id} (clock={profile.clock.primary_name}, mode={mode})",
            signals={
                "profile_id": profile.id,
                "primary_clock": profile.clock.primary_name,
                "has_floorplan_def": profile.has_floorplan_def,
                "applicable_params": list(profile.parameters.applicable),
                "inapplicable_params": list(profile.parameters.inapplicable),
                "sdc_mode": mode,
                "sdc_reasons": list(audit.reasons) if audit else [],
            },
            recommendations=tuple(recs),
        )


class TimingAgent:
    name = "timing"

    def run(self, metrics: dict[str, Any], digest: dict[str, Any] | None = None) -> AgentFinding:
        ws = metrics.get("worst_slack_ns")
        hs = metrics.get("hold_slack_ns")
        tns = metrics.get("tns_ns")
        drv = metrics.get("drv_total")
        tags = list((digest or {}).get("diagnosis_tags", []))
        recs: list[str] = []

        if ws is None:
            status = "critical"
            summary = "Setup slack missing (cannot assume passing)."
        elif ws < 0.0:
            status = "critical"
            summary = f"Setup violation: WNS={ws:.4f} ns, TNS={tns} ns."
            if "cell_delay_dominated" in tags:
                recs.append("Try ABC_AREA=0 for delay-oriented synthesis.")
            if "net_delay_dominated" in tags:
                recs.append("Adjust PLACE_DENSITY_LB_ADDON to reduce wirelength/detours.")
            if not recs:
                recs.append("Relax clock_period_ns or run global-route setup ECO.")
        elif hs is not None and hs < 0.0:
            status = "critical"
            summary = f"Hold violation: HNS={hs:.4f} ns."
            recs.append("Investigate hold fixing before tightening clock period.")
        elif (drv is not None and drv > 0) or ws < 0.05:
            status = "warning"
            summary = f"Tight timing margin (WNS={ws:.4f} ns, DRV={drv})."
        else:
            status = "ok"
            summary = f"Timing clean (WNS={ws:.4f} ns, HNS={hs})."

        return AgentFinding(
            agent=self.name,
            status=status,
            summary=summary,
            signals={"worst_slack_ns": ws, "hold_slack_ns": hs, "tns_ns": tns, "drv_total": drv, "tags": tags},
            recommendations=tuple(recs),
        )


class CongestionAgent:
    name = "congestion"

    def run(self, metrics: dict[str, Any], profile: DesignProfile) -> AgentFinding:
        util = metrics.get("utilization")
        drc = metrics.get("drc_errors")
        recs: list[str] = []
        if drc is not None and drc > 0:
            status = "critical"
            summary = f"Detailed-route DRC errors detected ({drc})."
            knob = "PLACE_DENSITY_LB_ADDON" if profile.has_floorplan_def else "CORE_UTILIZATION"
            recs.append(f"Relieve routing congestion via {knob}.")
        elif util is not None and util > 0.80:
            status = "warning"
            summary = f"High instance utilization ({util:.2%}) may increase routing congestion."
            knob = "PLACE_DENSITY_LB_ADDON" if profile.has_floorplan_def else "CORE_UTILIZATION"
            recs.append(f"Consider lowering {knob} if net delay dominates.")
        else:
            status = "ok"
            summary = f"Congestion nominal (utilization={util}, drc={drc})."
        return AgentFinding(
            agent=self.name,
            status=status,
            summary=summary,
            signals={"utilization": util, "drc_errors": drc},
            recommendations=tuple(recs),
        )


class PowerAreaAgent:
    name = "power_area"

    def run(self, metrics: dict[str, Any]) -> AgentFinding:
        pwr = metrics.get("power_total_w")
        area = metrics.get("core_area_um2")
        fmax = metrics.get("fmax_mhz")
        return AgentFinding(
            agent=self.name,
            status="ok",
            summary=f"PPA snapshot: Fmax={fmax} MHz, Power={pwr} W, CoreArea={area} um^2.",
            signals={"fmax_mhz": fmax, "power_total_w": pwr, "core_area_um2": area},
        )


class VerificationAgent:
    name = "verification"

    def run(
        self,
        status: str,
        metrics: dict[str, Any],
        *,
        fidelity: str = "detailed_route",
        records: list[dict[str, Any]] | None = None,
    ) -> AgentFinding:
        gate = evaluate_hard_gates(status, metrics, fidelity=fidelity)
        pareto = compute_pareto_frontier(records, fidelity=fidelity) if records else None
        return AgentFinding(
            agent=self.name,
            status="ok" if gate.passed else "critical",
            summary="All hard signoff gates passed." if gate.passed else f"Failed gates: {', '.join(gate.reasons)}",
            signals={
                "valid": gate.passed,
                "reasons": list(gate.reasons),
                "fidelity": fidelity,
                "pareto_frontier": list(pareto.frontier) if pareto else [],
            },
        )
