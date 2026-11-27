"""Six typed Python tools with strict range checks for pdagent."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pdagent.metrics import DEFAULT_ORFS_FLOW, collect_run_metrics
from pdagent.rag import DEFAULT_KNOWLEDGE_DIR, KnowledgeIndex
from pdagent.runner import run_orfs
from pdagent.state import DEFAULT_STATE_DIR, ensure_state_dir, load_design_context, next_run_id

_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")

HITL_REQUIRED_TOOLS = {"run_flow"}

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
            "description": "List all recorded runs and their key timing/Fmax metrics.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_run_metrics",
            "description": "Return full canonical metrics for a specific run_id (e.g. smoke_01, run_01).",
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
            "name": "generate_sdc",
            "description": "Write a gcd/nangate45 SDC file with a validated clock_period_ns.",
            "parameters": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "clock_period_ns": {"type": "number", "minimum": 0.10, "maximum": 10.0},
                    "io_delay_pct": {"type": "number", "minimum": 0.05, "maximum": 0.45, "default": 0.20},
                },
                "required": ["run_id", "clock_period_ns"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_flow",
            "description": "Run one sequential ORFS gcd/nangate45 flow with validated parameters.",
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
]


def _check_run_id(run_id: str) -> str:
    if not isinstance(run_id, str) or not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    return run_id


def _check_range(name: str, val: float | int, lo: float | int, hi: float | int) -> float | int:
    if isinstance(val, bool) or not (lo <= val <= hi):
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
    k = int(_check_range("top_k", int(top_k), 1, 10))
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
            "params": rec.get("params"),
            "worst_slack_ns": m.get("worst_slack_ns"),
            "fmax_mhz": m.get("fmax_mhz"),
            "timing_passed": m.get("timing_passed"),
        })
    return {"runs": rows}


def get_run_metrics(
    run_id: str,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    rid = _check_run_id(run_id)
    ctx = load_design_context(state_dir)
    if rid in ctx:
        return ctx[rid]
    metrics = collect_run_metrics("nangate45", "gcd", rid, orfs_flow=orfs_flow, include_sta=True)
    return {"run_id": rid, "platform": "nangate45", "design": "gcd", "metrics": metrics}


def generate_sdc(
    run_id: str,
    clock_period_ns: float,
    io_delay_pct: float = 0.20,
    state_dir: Path = DEFAULT_STATE_DIR,
) -> dict[str, Any]:
    rid = _check_run_id(run_id)
    clk = float(_check_range("clock_period_ns", float(clock_period_ns), 0.10, 10.0))
    io_pct = float(_check_range("io_delay_pct", float(io_delay_pct), 0.05, 0.45))

    sdc_dir = ensure_state_dir(Path(state_dir) / "sdc")
    sdc_path = (sdc_dir / f"{rid}.sdc").resolve()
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
    return {"run_id": rid, "clock_period_ns": clk, "sdc_file": str(sdc_path)}


def run_flow(
    clock_period_ns: float,
    core_utilization: int = 55,
    place_density_lb_addon: float = 0.20,
    abc_area: int = 1,
    tns_end_percent: int = 100,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    clk = float(_check_range("clock_period_ns", float(clock_period_ns), 0.10, 10.0))
    util = int(_check_range("core_utilization", int(core_utilization), 20, 85))
    addon = float(_check_range("place_density_lb_addon", float(place_density_lb_addon), 0.05, 0.40))
    abc = int(abc_area)
    if abc not in (0, 1):
        raise ValueError(f"abc_area={abc_area!r} must be 0 or 1")
    tns_pct = int(_check_range("tns_end_percent", int(tns_end_percent), 0, 100))

    run_id = next_run_id(prefix="run", state_dir=state_dir)
    sdc_info = generate_sdc(run_id=run_id, clock_period_ns=clk, state_dir=state_dir)
    params = {
        "SDC_FILE": sdc_info["sdc_file"],
        "CORE_UTILIZATION": util,
        "PLACE_DENSITY_LB_ADDON": f"{addon:.2f}",
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    rec = run_orfs(
        platform="nangate45",
        design="gcd",
        params=params,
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
    """Execute one of the 6 registered tools by name with strict validation."""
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
    if name == "generate_sdc":
        return generate_sdc(
            run_id=args["run_id"],
            clock_period_ns=args["clock_period_ns"],
            io_delay_pct=args.get("io_delay_pct", 0.20),
            state_dir=state_dir,
        )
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
    raise ValueError(f"Unknown tool: {name!r}")
