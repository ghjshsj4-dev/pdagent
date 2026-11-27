"""5-run sequential Fmax optimization harness: strategy=bisection vs strategy=agent.

Both strategies start from the exact same [fail_period_ns, pass_period_ns] bracket
and are scored on the smallest clock_period_ns that achieves worst_slack_ns >= 0.0.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable

from pdagent.agent import call_llm, prompt_hitl
from pdagent.rag import KnowledgeIndex
from pdagent.state import DEFAULT_STATE_DIR, append_event, ensure_state_dir
from pdagent.tools import TOOL_SCHEMAS, run_flow

RunFlowFn = Callable[..., dict[str, Any]]


def score_runs(history: list[dict[str, Any]]) -> dict[str, Any]:
    """Score a sequence of runs by the smallest clock_period_ns with worst_slack_ns >= 0."""
    passing = [
        r for r in history
        if r.get("worst_slack_ns") is not None and r["worst_slack_ns"] >= 0.0
    ]
    if not passing:
        return {
            "passing_runs": 0,
            "total_runs": len(history),
            "best_passing_period_ns": None,
            "best_fmax_mhz": None,
            "best_run_id": None,
        }
    best = min(passing, key=lambda r: r["clock_period_ns"])
    period = best["clock_period_ns"]
    return {
        "passing_runs": len(passing),
        "total_runs": len(history),
        "best_passing_period_ns": period,
        "best_fmax_mhz": round(1000.0 / period, 2),
        "best_run_id": best["run_id"],
    }


def run_bisection(
    fail_period_ns: float = 0.25,
    pass_period_ns: float = 0.70,
    budget: int = 5,
    state_dir: Path = DEFAULT_STATE_DIR,
    flow_fn: RunFlowFn = run_flow,
) -> dict[str, Any]:
    """Deterministic binary search over clock_period_ns from [fail_period_ns, pass_period_ns]."""
    lo, hi = float(fail_period_ns), float(pass_period_ns)
    history: list[dict[str, Any]] = []

    for step in range(1, budget + 1):
        mid = round((lo + hi) / 2.0, 4)
        rec = flow_fn(clock_period_ns=mid, state_dir=state_dir)
        ws = (rec.get("metrics") or {}).get("worst_slack_ns")
        passed = ws is not None and ws >= 0.0
        history.append({
            "step": step,
            "run_id": rec.get("run_id"),
            "clock_period_ns": mid,
            "worst_slack_ns": ws,
            "timing_passed": passed,
            "params": rec.get("params") or {},
        })
        if passed:
            hi = mid
        else:
            lo = mid

    summary = {
        "strategy": "bisection",
        "bracket": [fail_period_ns, pass_period_ns],
        "budget": budget,
        "score": score_runs(history),
        "history": history,
    }
    _save_summary(summary, state_dir)
    return summary


def run_agent_optimization(
    fail_period_ns: float = 0.25,
    pass_period_ns: float = 0.70,
    budget: int = 5,
    state_dir: Path = DEFAULT_STATE_DIR,
    auto_approve: bool = False,
    flow_fn: RunFlowFn = run_flow,
    llm_fn: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]] = call_llm,
    hitl_fn: Callable[[str, dict[str, Any]], bool] = prompt_hitl,
) -> dict[str, Any]:
    """LLM-guided 5-run Fmax search from the same [fail_period_ns, pass_period_ns] bracket."""
    rag = KnowledgeIndex()
    docs = rag.retrieve("Fmax clock period setup slack ABC_AREA utilization", top_k=3, state_dir=state_dir)
    rag_context = "\n\n".join(f"[{d['doc_id']}]\n{d['text']}" for d in docs)

    run_flow_schema = [t for t in TOOL_SCHEMAS if t["function"]["name"] == "run_flow"]
    history: list[dict[str, Any]] = []

    for step in range(1, budget + 1):
        prompt = (
            f"Optimize gcd on nangate45 for smallest passing clock_period_ns (worst_slack_ns >= 0.0).\n"
            f"Starting bracket: fail={fail_period_ns} ns, pass={pass_period_ns} ns.\n"
            f"Step {step} of {budget}. Prior runs: {json.dumps(history)}\n"
            f"Reference knowledge:\n{rag_context}\n"
            "Call run_flow exactly once with your next parameter proposal."
        )
        messages = [
            {"role": "system", "content": "You are an expert Physical Design Fmax optimization agent."},
            {"role": "user", "content": prompt},
        ]
        msg = llm_fn(messages, run_flow_schema)
        tcs = msg.get("tool_calls") or []
        if not tcs:
            break

        raw_args = tcs[0]["function"].get("arguments", "{}")
        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args

        if not auto_approve and not hitl_fn("run_flow", args):
            break

        rec = flow_fn(
            clock_period_ns=float(args["clock_period_ns"]),
            core_utilization=int(args.get("core_utilization", 55)),
            place_density_lb_addon=float(args.get("place_density_lb_addon", 0.20)),
            abc_area=int(args.get("abc_area", 1)),
            tns_end_percent=int(args.get("tns_end_percent", 100)),
            state_dir=state_dir,
        )
        ws = (rec.get("metrics") or {}).get("worst_slack_ns")
        passed = ws is not None and ws >= 0.0
        history.append({
            "step": step,
            "run_id": rec.get("run_id"),
            "clock_period_ns": float(args["clock_period_ns"]),
            "worst_slack_ns": ws,
            "timing_passed": passed,
            "params": args,
        })

    summary = {
        "strategy": "agent",
        "bracket": [fail_period_ns, pass_period_ns],
        "budget": budget,
        "score": score_runs(history),
        "history": history,
    }
    _save_summary(summary, state_dir)
    return summary


def _save_summary(summary: dict[str, Any], state_dir: Path) -> None:
    base = ensure_state_dir(state_dir)
    out = base / f"optimize_{summary['strategy']}.json"
    out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    append_event(
        "optimization_summary",
        {"strategy": summary["strategy"], **summary["score"]},
        state_dir=state_dir,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="5-run sequential Fmax harness (bisection vs agent).")
    parser.add_argument("--strategy", choices=["bisection", "agent", "both"], default="bisection")
    parser.add_argument("--budget", type=int, default=5)
    parser.add_argument("--fail-period", type=float, default=0.25)
    parser.add_argument("--pass-period", type=float, default=0.70)
    parser.add_argument("--auto-approve", action="store_true")
    args = parser.parse_args()

    results: dict[str, Any] = {}
    if args.strategy in ("bisection", "both"):
        results["bisection"] = run_bisection(args.fail_period, args.pass_period, args.budget)
    if args.strategy in ("agent", "both"):
        results["agent"] = run_agent_optimization(
            args.fail_period, args.pass_period, args.budget, auto_approve=args.auto_approve
        )
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
