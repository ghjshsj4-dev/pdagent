"""Deterministic Multi-Agent Orchestrator with bounded Hypothesis Agent."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pdagent.agents.specialists import (
    AgentFinding,
    CongestionAgent,
    DesignAuditorAgent,
    PowerAreaAgent,
    TimingAgent,
    VerificationAgent,
)
from pdagent.design import DesignProfile, resolve_profile
from pdagent.gateway import GatewayResult, PolicyGateway
from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.state import DEFAULT_STATE_DIR


@dataclass(frozen=True)
class Proposal:
    tool_name: str
    args: dict[str, Any]
    rationale: str
    source: str = "deterministic_fallback"


@dataclass(frozen=True)
class OrchestratorReport:
    profile_id: str
    mode: str
    findings: dict[str, AgentFinding]
    proposal: Proposal | None = None
    execution: GatewayResult | None = None
    blocked_reason: str | None = None


HypothesisFn = Callable[[DesignProfile, dict[str, AgentFinding]], Proposal | None]


def default_hypothesis(profile: DesignProfile, findings: dict[str, AgentFinding]) -> Proposal | None:
    timing = findings["timing"]
    ws = timing.signals.get("worst_slack_ns")
    if ws is None:
        return None
    if ws < 0.0:
        next_period = round(profile.clock.default_period_ns + abs(float(ws)) + 0.02, 4)
        lo, hi = profile.parameters.bounds.get("clock_period_ns", (0.10, 10.0))
        next_period = max(lo, min(hi, next_period))
        return Proposal(
            tool_name="run_flow",
            args={"platform": profile.platform, "design": profile.design, "clock_period_ns": next_period},
            rationale=f"Setup violation (WNS={ws:.4f} ns); relax clock_period_ns to {next_period}.",
        )
    return None


class MultiAgentOrchestrator:
    """Runs deterministic specialists, bounds hypothesis proposals, and enforces PolicyGateway."""

    def __init__(
        self,
        gateway: PolicyGateway | None = None,
        state_dir: Path = DEFAULT_STATE_DIR,
        orfs_flow: Path = DEFAULT_ORFS_FLOW,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.orfs_flow = Path(orfs_flow)
        self.gateway = gateway or PolicyGateway(state_dir=self.state_dir)

    def run_cycle(
        self,
        *,
        design: str,
        platform: str = "nangate45",
        status: str = "ok",
        metrics: dict[str, Any],
        digest: dict[str, Any] | None = None,
        records: list[dict[str, Any]] | None = None,
        fidelity: str = "detailed_route",
        sdc_path: Path | None = None,
        hypothesis_fn: HypothesisFn | None = None,
        execute: bool = False,
        auto_approve: bool = False,
        hitl_fn: Callable[[str, dict[str, Any]], bool] | None = None,
    ) -> OrchestratorReport:
        profile = resolve_profile(design=design, platform=platform)
        effective_sdc = sdc_path if sdc_path is not None else profile.sdc_path(self.orfs_flow)

        findings: dict[str, AgentFinding] = {
            "design_auditor": DesignAuditorAgent().run(profile, sdc_path=effective_sdc),
            "timing": TimingAgent().run(metrics, digest=digest),
            "congestion": CongestionAgent().run(metrics, profile=profile),
            "power_area": PowerAreaAgent().run(metrics),
            "verification": VerificationAgent().run(status, metrics, fidelity=fidelity, records=records),
        }

        mode = str(findings["design_auditor"].signals.get("sdc_mode", "modifiable"))
        if mode == "diagnosis_only":
            return OrchestratorReport(
                profile_id=profile.id,
                mode=mode,
                findings=findings,
                blocked_reason="SDC is in diagnosis_only mode; automated write proposals are disabled.",
            )

        propose = hypothesis_fn or default_hypothesis
        proposal = propose(profile, findings)
        if proposal is None:
            return OrchestratorReport(profile_id=profile.id, mode=mode, findings=findings)

        if proposal.tool_name == "run_flow":
            check_params: dict[str, Any] = {}
            if "clock_period_ns" in proposal.args:
                check_params["clock_period_ns"] = proposal.args["clock_period_ns"]
            if proposal.args.get("core_utilization") is not None:
                check_params["CORE_UTILIZATION"] = proposal.args["core_utilization"]
            if proposal.args.get("place_density_lb_addon") is not None:
                check_params["PLACE_DENSITY_LB_ADDON"] = proposal.args["place_density_lb_addon"]
            try:
                profile.validate_params(check_params)
            except ValueError as exc:
                return OrchestratorReport(
                    profile_id=profile.id,
                    mode=mode,
                    findings=findings,
                    proposal=proposal,
                    blocked_reason=f"Hypothesis rejected by design profile: {exc}",
                )

        execution: GatewayResult | None = None
        if execute:
            execution = self.gateway.execute(
                proposal.tool_name,
                proposal.args,
                caller="orchestrator",
                auto_approve=auto_approve,
                hitl_fn=hitl_fn,
                orfs_flow=self.orfs_flow,
            )

        return OrchestratorReport(
            profile_id=profile.id,
            mode=mode,
            findings=findings,
            proposal=proposal,
            execution=execution,
        )
