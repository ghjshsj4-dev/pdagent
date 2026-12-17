"""Reference & Live mode AES (nangate45) timing-closure course lab."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile
from typing import Any

from pdagent.agents import MultiAgentOrchestrator
from pdagent.design import resolve_profile
from pdagent.gateway import PolicyGateway
from pdagent.skills import run_skill_script
from pdagent.verification import compute_pareto_frontier, create_manifest, get_lineage, save_manifest


def run_reference_lab(state_dir: Path | None = None) -> dict[str, Any]:
    prof = resolve_profile("aes", "nangate45")
    tmp_ctx = tempfile.TemporaryDirectory() if state_dir is None else None
    work_dir = Path(tmp_ctx.name) if tmp_ctx else Path(state_dir)
    try:
        runs = [
            {"run_id": "aes_base", "parent": None, "status": "ok", "fidelity": "detailed_route",
             "params": {"clock_period_ns": 0.82, "ABC_AREA": 0, "PLACE_DENSITY_LB_ADDON": 0.20},
             "metrics": {"worst_slack_ns": -0.07, "hold_slack_ns": 0.04, "tns_ns": -4.2, "drv_total": 0,
                         "drc_errors": 0, "flow_errors": 0, "utilization": 0.74, "fmax_mhz": 1123.6,
                         "power_total_w": 0.048, "core_area_um2": 41200.0}},
            {"run_id": "aes_relax", "parent": "aes_base", "status": "ok", "fidelity": "detailed_route",
             "params": {"clock_period_ns": 0.92, "ABC_AREA": 0, "PLACE_DENSITY_LB_ADDON": 0.20},
             "metrics": {"worst_slack_ns": 0.03, "hold_slack_ns": 0.04, "tns_ns": 0.0, "drv_total": 0,
                         "drc_errors": 0, "flow_errors": 0, "utilization": 0.74, "fmax_mhz": 1123.6,
                         "power_total_w": 0.044, "core_area_um2": 41200.0}},
            {"run_id": "aes_tuned", "parent": "aes_relax", "status": "ok", "fidelity": "detailed_route",
             "params": {"clock_period_ns": 0.86, "ABC_AREA": 0, "PLACE_DENSITY_LB_ADDON": 0.15},
             "metrics": {"worst_slack_ns": 0.02, "hold_slack_ns": 0.04, "tns_ns": 0.0, "drv_total": 0,
                         "drc_errors": 0, "flow_errors": 0, "utilization": 0.75, "fmax_mhz": 1190.5,
                         "power_total_w": 0.049, "core_area_um2": 41200.0}},
        ]
        for r in runs:
            save_manifest(
                create_manifest(r["run_id"], prof.platform, prof.design, r["params"], parent_run_id=r["parent"]),
                state_dir=work_dir,
            )

        orch = MultiAgentOrchestrator(state_dir=work_dir)
        cycle = orch.run_cycle(design="aes", metrics=runs[0]["metrics"], records=runs)
        diag = run_skill_script(
            "diagnose-timing",
            {"metrics": runs[0]["metrics"], "digest": {"diagnosis_tags": ["net_delay_dominated"]}},
            state_dir=work_dir,
        )
        pareto = compute_pareto_frontier(runs, fidelity="detailed_route")
        return {
            "mode": "reference",
            "profile_id": prof.id,
            "has_floorplan_def": prof.has_floorplan_def,
            "lineage": get_lineage("aes_tuned", state_dir=work_dir),
            "baseline_proposal": cycle.proposal.args if cycle.proposal else None,
            "timing_skill_recommendations": diag.get("recommendations", []),
            "pareto_frontier": list(pareto.frontier),
            "pareto_excluded": pareto.excluded,
        }
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


def run_live_lab(clock_period_ns: float, approve: bool) -> dict[str, Any]:
    gw = PolicyGateway()
    res = gw.execute(
        "run_flow",
        {"platform": "nangate45", "design": "aes", "clock_period_ns": clock_period_ns},
        caller="lab:aes_live",
        auto_approve=approve,
        hitl_fn=lambda *_: False,
    )
    return {"mode": "live", "allowed": res.allowed, "approved": res.approved, "output": res.output}


def main() -> None:
    parser = argparse.ArgumentParser(description="AES nangate45 timing-closure course lab.")
    parser.add_argument("--mode", choices=["reference", "live"], default="reference")
    parser.add_argument("--clock-period", type=float, default=0.90)
    parser.add_argument("--approve", action="store_true")
    args = parser.parse_args()
    out = run_reference_lab() if args.mode == "reference" else run_live_lab(args.clock_period, args.approve)
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
