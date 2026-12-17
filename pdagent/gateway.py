"""Central Policy Gateway: single enforcement point for all pdagent tool calls."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from pdagent.metrics import DEFAULT_ORFS_FLOW
from pdagent.policy import TOOL_TIERS, PolicyDecision, PolicyEngine, SearchState
from pdagent.rag import DEFAULT_KNOWLEDGE_DIR
from pdagent.state import DEFAULT_STATE_DIR, append_event
from pdagent.tools import dispatch_tool


@dataclass(frozen=True)
class GatewayResult:
    allowed: bool
    approved: bool
    decision: PolicyDecision
    output: dict[str, Any]


class PolicyGateway:
    """Routes all tool calls (agent, UI, optimizer, skills) through one policy check."""

    def __init__(
        self,
        state_dir: Path = DEFAULT_STATE_DIR,
        policy_engine: PolicyEngine | None = None,
    ) -> None:
        self.state_dir = Path(state_dir)
        self.policy_engine = policy_engine

    def evaluate(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        search_state: SearchState | None = None,
        auto_approve: bool = False,
    ) -> PolicyDecision:
        tier = TOOL_TIERS.get(tool_name)
        if tier is None:
            return PolicyDecision("DENY", "UNKNOWN", f"Unregistered tool: {tool_name!r}")
        if tier == "W2_SHARED_WRITE":
            return PolicyDecision("DENY", tier, f"Shared write tool {tool_name!r} is blocked by policy.")
        if tier in ("R0_READ", "R1_ANALYSIS"):
            return PolicyDecision("ALLOW", tier, f"Read/analysis tool ({tier}) permitted.")

        # W1_SANDBOX_WRITE
        if self.policy_engine is not None and search_state is not None:
            dec = self.policy_engine.evaluate(tool_name, args, search_state)
            if dec.decision == "DENY":
                return dec
        if auto_approve:
            return PolicyDecision("ALLOW", tier, "Sandboxed write auto-approved by caller.")
        return PolicyDecision("NEEDS_APPROVAL", tier, f"HITL approval required for {tool_name!r}.")

    def execute(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        caller: str = "unknown",
        auto_approve: bool = False,
        hitl_fn: Callable[[str, dict[str, Any]], bool] | None = None,
        search_state: SearchState | None = None,
        orfs_flow: Path = DEFAULT_ORFS_FLOW,
        knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR,
    ) -> GatewayResult:
        decision = self.evaluate(
            tool_name, args, search_state=search_state, auto_approve=auto_approve
        )
        append_event(
            "gateway_decision",
            {
                "caller": caller,
                "tool": tool_name,
                "tier": decision.tier,
                "decision": decision.decision,
                "reason": decision.reason,
            },
            state_dir=self.state_dir,
        )

        if decision.decision == "DENY":
            return GatewayResult(
                allowed=False,
                approved=False,
                decision=decision,
                output={
                    "status": "denied_by_policy",
                    "tool": tool_name,
                    "tier": decision.tier,
                    "reason": decision.reason,
                },
            )

        approved = True
        if decision.decision == "NEEDS_APPROVAL":
            approved = bool(hitl_fn(tool_name, args)) if hitl_fn is not None else False
            if not approved:
                return GatewayResult(
                    allowed=True,
                    approved=False,
                    decision=decision,
                    output={"status": "rejected_by_user", "tool": tool_name, "args": args},
                )

        try:
            output = dispatch_tool(
                tool_name,
                args,
                state_dir=self.state_dir,
                orfs_flow=orfs_flow,
                knowledge_dir=knowledge_dir,
            )
        except Exception as exc:
            output = {"status": "error", "error": str(exc)}
        return GatewayResult(allowed=True, approved=True, decision=decision, output=output)
