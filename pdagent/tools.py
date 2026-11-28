"""Typed Python tools with strict type + range validation for pdagent (v0.2).

Note: generate_sdc is now an internal helper called only by run_flow (never exposed
as an unguarded write tool). get_run_metrics is read-only and never launches OpenROAD
outside the global lock.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pdagent.diagnostics import build_run_digest
from pdagent.layout_eco import run_setup_eco as _run_setup_eco
from pdagent.metrics import DEFAULT_ORFS_FLOW, collect_run_metrics
from pdagent.rag import DEFAULT_KNOWLEDGE_DIR, KnowledgeIndex
from pdagent.runner import make_unique_run_id, run_orfs
from pdagent.state import DEFAULT_STATE_DIR, ensure_state_dir, load_design_context

_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

HITL_REQUIRED_TOOLS = {"run_flow", "run_setup_eco"}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_knowledge",
            "description": "Search Physical Design and OpenROAD markdown docs in knowledge/.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query keywords."},
                    "top_k": {"type": "integer", "minimum": 1, "maximum": 10, "default": 3},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_runs",
            "description": "List all recorded runs and their key timing/validity metrics.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_run_metrics",
            "description": "Read cached canonical metrics for a completed run_id (read-only).",
            "parameters": {
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_flow",
            "description": "Run one isolated sequential ORFS gcd/nangate45 flow with validated parameters.",
            "parameters": {
                "type": "object",
                "properties": {
                    "clock_period_ns": {"type": "number", "minimum": 0.10, "maximum": 10.0},
                    "core_utilization": {"type": "integer", "minimum": 20, "maximum": 85, "default": 55},
                    "place_density_lb_addon": {"type": "number", "minimum": 0.05, "maximum": 0.40, "default": 0.20},
                    "abc_area": {"type": "integer", "enum": [0, 1], "default": 1},
                    "tns_end_percent": {"type": "integer", "minimum": 0, "maximum": 100, "default": 100},
                },
                "required": ["clock_period_ns"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "compare_runs",
            "description": "Compare canonical metrics between two completed runs (run_id_a vs run_id_b).",
            "parameters": {
                "type": "object",
                "properties": {
                    "run_id_a": {"type": "string"},
                    "run_id_b": {"type": "string"},
                },
                "required": ["run_id_a", "run_id_b"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_run_digest",
            "description": "Return full Physical Design Run Digest (stage WNS, top-5 paths, cell vs net delay split, diagnosis tags).",
            "parameters": {
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_setup_eco",
            "description": "Run a fast sandboxed OpenROAD setup-timing ECO (remove_fillers + repair_timing -setup) on a copy of a completed run_id.",
            "parameters": {
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
        },
    },
]


def _check_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return run_id


def _check_float(name: str, val: Any, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{name}={val!r} must be a number (not bool)")
    f = float(val)
    if not (lo <= f <= hi):
        raise ValueError(f"{name}={f!r} out of allowed range [{lo}, {hi}]")
    return f


def _check_int(name: str, val: Any, lo: int, hi: int) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{name}={val!r} must be an exact integer (not bool or float)")
    if not (lo <= val <= hi):
        raise ValueError(f"{name}={val!r} out of allowed range [{lo}, {hi}]")
    return val


def search_knowledge(
    query: str,
    top_k: int = 3,
    state_dir: Path = DEFAULT_STATE_DIR,
    knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR,
    run_id: str | None = None,
) -> dict[str, Any]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    k = _check_int("top_k", top_k, 1, 10)
    index = KnowledgeIndex(knowledge_dir=knowledge_dir)
    hits = index.retrieve(query=query, top_k=k, run_id=run_id, state_dir=state_dir)
    return {
        "query": query,
        "hits": [{"doc_id": h["doc_id"], "title": h["title"], "text": h["text"]} for h in hits],
    }


def list_runs(state_dir: Path = DEFAULT_STATE_DIR) -> dict[str, Any]:
    ctx = load_design_context(state_dir)
    rows = []
    for run_id, rec in sorted(ctx.items()):
        m = rec.get("metrics") or {}
        rows.append({
            "run_id": run_id,
            "status": rec.get("status"),
            "valid": rec.get("valid"),
            "params": rec.get("params"),
            "worst_slack_ns": m.get("worst_slack_ns"),
            "fmax_mhz": m.get("fmax_mhz"),
        })
    return {"runs": rows}


def get_run_metrics(
    run_id: str,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    """Read-only metric lookup (never launches OpenROAD outside the global lock)."""
    rid = _check_run_id(run_id)
    ctx = load_design_context(state_dir)
    if rid in ctx:
        return ctx[rid]
    metrics = collect_run_metrics("nangate45", "gcd", rid, orfs_flow=orfs_flow, include_sta=False)
    return {"run_id": rid, "platform": "nangate45", "design": "gcd", "metrics": metrics}


def _write_sdc_internal(
    run_id: str,
    clock_period_ns: float,
    io_delay_pct: float = 0.20,
    state_dir: Path = DEFAULT_STATE_DIR,
) -> Path:
    rid = _check_run_id(run_id)
    clk = _check_float("clock_period_ns", clock_period_ns, 0.10, 10.0)
    io_pct = _check_float("io_delay_pct", io_delay_pct, 0.05, 0.45)

    sdc_dir = ensure_state_dir(Path(state_dir) / "sdc")
    sdc_path = (sdc_dir / f"{rid}.sdc").resolve()
    if sdc_path.exists():
        raise FileExistsError(f"Refusing to overwrite existing SDC: {sdc_path}")

    sdc_text = (
        "current_design gcd\n\n"
        "set clk_name core_clock\n"
        "set clk_port_name clk\n"
        f"set clk_period {clk:.4f}\n"
        f"set clk_io_pct {io_pct:.4f}\n\n"
        "set clk_port [get_ports $clk_port_name]\n\n"
        "create_clock -name $clk_name -period $clk_period $clk_port\n"
        "set clk_io_name vclk_$clk_name\n"
        "create_clock -name $clk_io_name -period $clk_period\n"
        "set_clock_latency 0.070 [get_clocks $clk_name]\n"
        "set_clock_latency 0.070 [get_clocks $clk_io_name]\n\n"
        "set non_clock_inputs [all_inputs -no_clocks]\n\n"
        "set_input_delay [expr $clk_period * $clk_io_pct] -clock $clk_io_name $non_clock_inputs\n"
        "set_output_delay [expr $clk_period * $clk_io_pct] -clock $clk_io_name [all_outputs]\n"
    )
    sdc_path.write_text(sdc_text, encoding="utf-8")
    return sdc_path


def run_flow(
    clock_period_ns: float,
    core_utilization: int = 55,
    place_density_lb_addon: float = 0.20,
    abc_area: int = 1,
    tns_end_percent: int = 100,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    clk = round(_check_float("clock_period_ns", clock_period_ns, 0.10, 10.0), 4)
    util = _check_int("core_utilization", core_utilization, 20, 85)
    addon = round(_check_float("place_density_lb_addon", place_density_lb_addon, 0.05, 0.40), 2)
    abc = _check_int("abc_area", abc_area, 0, 1)
    tns_pct = _check_int("tns_end_percent", tns_end_percent, 0, 100)

    logical_params = {
        "clock_period_ns": clk,
        "CORE_UTILIZATION": util,
        "PLACE_DENSITY_LB_ADDON": f"{addon:.2f}",
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    run_id = make_unique_run_id(logical_params)
    sdc_path = _write_sdc_internal(run_id=run_id, clock_period_ns=clk, state_dir=state_dir)
    make_params = {
        "SDC_FILE": str(sdc_path),
        "CORE_UTILIZATION": util,
        "PLACE_DENSITY_LB_ADDON": f"{addon:.2f}",
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    rec = run_orfs(
        platform="nangate45",
        design="gcd",
        params=make_params,
        variant=run_id,
        orfs_flow=orfs_flow,
        state_dir=state_dir,
    )
    rec["clock_period_ns"] = clk
    return rec


def compare_runs(
    run_id_a: str,
    run_id_b: str,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    a = get_run_metrics(run_id_a, state_dir=state_dir, orfs_flow=orfs_flow).get("metrics") or {}
    b = get_run_metrics(run_id_b, state_dir=state_dir, orfs_flow=orfs_flow).get("metrics") or {}

    keys = ["worst_slack_ns", "tns_ns", "fmax_mhz", "core_area_um2", "utilization", "power_total_w"]
    deltas: dict[str, float | None] = {}
    for k in keys:
        va, vb = a.get(k), b.get(k)
        deltas[k] = round(vb - va, 6) if (va is not None and vb is not None) else None

    return {"run_id_a": run_id_a, "run_id_b": run_id_b, "a": a, "b": b, "delta_b_minus_a": deltas}


def dispatch_tool(
    name: str,
    args: dict[str, Any],
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR,
) -> dict[str, Any]:
    """Execute a registered tool with strict type and range validation."""
    if not isinstance(args, dict):
        raise ValueError("Tool arguments must be a JSON object")
    if name == "search_knowledge":
        return search_knowledge(
            query=args["query"],
            top_k=args.get("top_k", 3),
            state_dir=state_dir,
            knowledge_dir=knowledge_dir,
            run_id=args.get("run_id"),
        )
    if name == "list_runs":
        return list_runs(state_dir=state_dir)
    if name == "get_run_metrics":
        return get_run_metrics(run_id=args["run_id"], state_dir=state_dir, orfs_flow=orfs_flow)
    if name == "run_flow":
        return run_flow(
            clock_period_ns=args["clock_period_ns"],
            core_utilization=args.get("core_utilization", 55),
            place_density_lb_addon=args.get("place_density_lb_addon", 0.20),
            abc_area=args.get("abc_area", 1),
            tns_end_percent=args.get("tns_end_percent", 100),
            state_dir=state_dir,
            orfs_flow=orfs_flow,
        )
    if name == "compare_runs":
        return compare_runs(
            run_id_a=args["run_id_a"],
            run_id_b=args["run_id_b"],
            state_dir=state_dir,
            orfs_flow=orfs_flow,
        )
    if name == "get_run_digest":
        rid = _check_run_id(args["run_id"])
        return build_run_digest("nangate45", "gcd", rid, orfs_flow=orfs_flow, include_sta_paths=True)
    if name == "run_setup_eco":
        rid = _check_run_id(args["run_id"])
        return _run_setup_eco(run_id=rid, orfs_flow=orfs_flow, state_dir=state_dir)
    raise ValueError(f"Unknown or disallowed tool: {name!r}")
