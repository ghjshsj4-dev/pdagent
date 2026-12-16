"""Deterministic PolicyEngine and SearchState for pdagent v0.2.

Enforces in code (never delegated to the LLM):
- Permission tiers: R0_READ, R1_ANALYSIS, W1_SANDBOX_WRITE, W2_SHARED_WRITE.
- Hard run budget, duplicate parameter dedupe, and active bracket bounds.
- Best-known-good tracking, automatic regression revert, and no-progress detection.
- Logs every policy decision to runs.jsonl.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pdagent.runner import param_fingerprint
from pdagent.state import DEFAULT_STATE_DIR, append_event

TOOL_TIERS: dict[str, str] = {
    # R0 Read: no lock, no HITL, zero compute cost
    "list_runs": "R0_READ",
    "get_run_metrics": "R0_READ",
    "get_run_digest": "R0_READ",
    "compare_runs": "R0_READ",
    "search_knowledge": "R0_READ",
    # R1 Analysis: global lock, allowlisted read-only OpenROAD queries
    "inspect_run": "R1_ANALYSIS",
    "query_top_paths": "R1_ANALYSIS",
    # W1 Sandboxed Write: fresh isolated ORFS run, counts against budget
    "run_flow": "W1_SANDBOX_WRITE",
    "run_setup_eco": "W1_SANDBOX_WRITE",
    # W2 Shared Write: always denied during automated benchmarks
    "generate_sdc": "W2_SHARED_WRITE",
    "edit_config": "W2_SHARED_WRITE",
}


@dataclass
class PolicyDecision:
    decision: str  # "ALLOW" | "DENY" | "NEEDS_APPROVAL"
    tier: str
    reason: str
    cached_run_id: str | None = None


@dataclass
class SearchState:
    fail_period_ns: float
    pass_period_ns: float
    max_runs: int = 5
    runs_used: int = 0
    best_run_id: str | None = None
    best_period_ns: float | None = None
    best_knobs: dict[str, Any] = field(
        default_factory=lambda: {"core_utilization": 55, "place_density_lb_addon": 0.20, "abc_area": 1}
    )
    best_t_star_ns: float | None = None
    consecutive_no_progress: int = 0
    seen_fingerprints: dict[str, str] = field(default_factory=dict)
    brackets_by_knobs: dict[str, list[float]] = field(default_factory=dict)
    bad_knobs: list[dict[str, Any]] = field(default_factory=list)
    history: list[dict[str, Any]] = field(default_factory=list)

    def knobs_key(self, knobs: dict[str, Any]) -> str:
        norm = {
            "core_utilization": int(knobs.get("core_utilization", 55)),
            "place_density_lb_addon": round(float(knobs.get("place_density_lb_addon", 0.20)), 2),
            "abc_area": int(knobs.get("abc_area", 1)),
        }
        return param_fingerprint(norm)

    def get_bracket(self, knobs: dict[str, Any]) -> list[float]:
        key = self.knobs_key(knobs)
        return self.brackets_by_knobs.get(key, [self.fail_period_ns, self.pass_period_ns])

    @property
    def force_exploit(self) -> bool:
        return self.consecutive_no_progress >= 2

    def record_run(
        self,
        run_id: str,
        clock_period_ns: float,
        knobs: dict[str, Any],
        valid: bool,
        worst_slack_ns: float | None,
        t_star_ns: float | None,
        noise_margin_ns: float = 0.015,
    ) -> dict[str, Any]:
        """Update brackets, best-known-good, revert bad knobs, and no-progress counter."""
        self.runs_used += 1
        norm_knobs = {
            "core_utilization": int(knobs.get("core_utilization", 55)),
            "place_density_lb_addon": round(float(knobs.get("place_density_lb_addon", 0.20)), 2),
            "abc_area": int(knobs.get("abc_area", 1)),
        }
        full_fp = param_fingerprint({"clock_period_ns": round(clock_period_ns, 4), **norm_knobs})
        self.seen_fingerprints[full_fp] = run_id

        default_knobs = {"core_utilization": 55, "place_density_lb_addon": 0.20, "abc_area": 1}
        kkey = self.knobs_key(norm_knobs)
        lo, hi = self.brackets_by_knobs.get(kkey, [self.fail_period_ns, self.pass_period_ns])
        if valid:
            hi = min(hi, clock_period_ns)
            if lo >= hi:
                lo = round(max(0.05, hi - 0.005), 4)
        elif worst_slack_ns is not None and worst_slack_ns < 0.0:
            # Only setup-timing failures tighten lo; never invert lo >= hi on noise
            if clock_period_ns < hi:
                lo = max(lo, clock_period_ns)
        self.brackets_by_knobs[kkey] = [round(lo, 4), round(hi, 4)]

        improved = False
        if valid and (self.best_period_ns is None or clock_period_ns < self.best_period_ns):
            self.best_period_ns = clock_period_ns
            self.best_run_id = run_id
            self.best_knobs = dict(norm_knobs)
            improved = True

        t_star_improved = False
        reverted = False
        if t_star_ns is not None:
            if self.best_t_star_ns is None or t_star_ns < self.best_t_star_ns:
                if valid and (self.best_t_star_ns is None or (self.best_t_star_ns - t_star_ns) > 0.002):
                    t_star_improved = True
                self.best_t_star_ns = t_star_ns
            elif (
                norm_knobs != self.best_knobs
                and norm_knobs != default_knobs
                and (t_star_ns - self.best_t_star_ns) > noise_margin_ns
            ):
                reverted = True
                if norm_knobs not in self.bad_knobs:
                    self.bad_knobs.append(norm_knobs)

        if improved or t_star_improved:
            self.consecutive_no_progress = 0
        else:
            self.consecutive_no_progress += 1

        entry = {
            "run_id": run_id,
            "clock_period_ns": round(clock_period_ns, 4),
            "knobs": norm_knobs,
            "valid": valid,
            "worst_slack_ns": worst_slack_ns,
            "t_star_ns": t_star_ns,
            "improved": improved,
            "reverted": reverted,
        }
        self.history.append(entry)
        return entry


class PolicyEngine:
    def __init__(self, auto_approve_w1: bool = False, state_dir: Path = DEFAULT_STATE_DIR) -> None:
        self.auto_approve_w1 = auto_approve_w1
        self.state_dir = state_dir

    def check(self, tool_name: str, args: dict[str, Any], search_state: SearchState | None = None) -> PolicyDecision:
        tier = TOOL_TIERS.get(tool_name, "UNKNOWN")

        if tier == "UNKNOWN" or tier == "W2_SHARED_WRITE":
            res = PolicyDecision("DENY", tier, f"Tool {tool_name!r} is not permitted (tier={tier}).")
        elif tier in ("R0_READ", "R1_ANALYSIS"):
            res = PolicyDecision("ALLOW", tier, "Read/analysis tool permitted.")
        elif tier == "W1_SANDBOX_WRITE":
            res = self._check_write(tool_name, args, search_state)
        else:
            res = PolicyDecision("DENY", tier, f"Unhandled tier: {tier}")

        append_event(
            "policy_decision",
            {"tool": tool_name, "tier": res.tier, "decision": res.decision, "reason": res.reason},
            state_dir=self.state_dir,
        )
        return res

    def _check_write(self, tool_name: str, args: dict[str, Any], st: SearchState | None) -> PolicyDecision:
        if st is not None and st.runs_used >= st.max_runs:
            return PolicyDecision("DENY", "W1_SANDBOX_WRITE", f"Run budget exhausted ({st.runs_used}/{st.max_runs}).")
        if tool_name == "run_setup_eco":
            return PolicyDecision("ALLOW" if self.auto_approve_w1 else "NEEDS_APPROVAL", "W1_SANDBOX_WRITE", "Sandboxed setup ECO requires HITL approval.")
        if st is not None:

            clk = round(float(args["clock_period_ns"]), 4)
            knobs = {
                "core_utilization": int(args.get("core_utilization", 55)),
                "place_density_lb_addon": round(float(args.get("place_density_lb_addon", 0.20)), 2),
                "abc_area": int(args.get("abc_area", 1)),
            }
            fp = param_fingerprint({"clock_period_ns": clk, **knobs})
            if fp in st.seen_fingerprints:
                return PolicyDecision(
                    "DENY",
                    "W1_SANDBOX_WRITE",
                    f"Duplicate config already evaluated as {st.seen_fingerprints[fp]}.",
                    cached_run_id=st.seen_fingerprints[fp],
                )

            if knobs in st.bad_knobs:
                return PolicyDecision("DENY", "W1_SANDBOX_WRITE", f"Knob config previously caused a regression: {knobs}")

            lo, hi = st.get_bracket(knobs)
            if not (lo < clk < hi) and len(st.history) > 0:
                return PolicyDecision(
                    "DENY",
                    "W1_SANDBOX_WRITE",
                    f"Proposed clock_period_ns={clk} is outside active bracket ({lo}, {hi}).",
                )

        if self.auto_approve_w1:
            return PolicyDecision("ALLOW", "W1_SANDBOX_WRITE", "Auto-approved inside policy limits.")
        return PolicyDecision("NEEDS_APPROVAL", "W1_SANDBOX_WRITE", "Requires human HITL approval before ORFS execution.")
