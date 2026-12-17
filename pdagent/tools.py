"""Typed Python tools with strict type + range validation for pdagent (v0.2).

Note: generate_sdc is now an internal helper called only by run_flow (never exposed
as an unguarded write tool). get_run_metrics is read-only and never launches OpenROAD
outside the global lock.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from pdagent.design import DesignProfile, resolve_profile, write_modified_sdc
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
    platform: str = "nangate45",
    design: str = "gcd",
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    """Read-only metric lookup (never launches OpenROAD outside the global lock)."""
    rid = _check_run_id(run_id)
    ctx = load_design_context(state_dir)
    if rid in ctx:
        return ctx[rid]
    metrics = collect_run_metrics(platform, design, rid, orfs_flow=orfs_flow, include_sta=False)
    return {"run_id": rid, "platform": platform, "design": design, "metrics": metrics}


def _write_sdc_internal(
    run_id: str,
    clock_period_ns: float,
    profile: DesignProfile,
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> tuple[Path, str]:
    rid = _check_run_id(run_id)
    sdc_dir = ensure_state_dir(Path(state_dir) / "sdc")
    sdc_path = (sdc_dir / f"{rid}.sdc").resolve()
    res = write_modified_sdc(profile.sdc_path(orfs_flow), sdc_path, new_period_ns=clock_period_ns)
    return res.output_path, res.diff


def run_flow(
    clock_period_ns: float,
    core_utilization: int | None = None,
    place_density_lb_addon: float = 0.20,
    abc_area: int | None = None,
    tns_end_percent: int = 100,
    platform: str = "nangate45",
    design: str = "gcd",
    state_dir: Path = DEFAULT_STATE_DIR,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> dict[str, Any]:
    profile = resolve_profile(design=design, platform=platform)
    clk = round(_check_float("clock_period_ns", clock_period_ns, 0.10, 10.0), 4)
    addon = round(_check_float("place_density_lb_addon", place_density_lb_addon, 0.05, 0.40), 2)
    tns_pct = _check_int("tns_end_percent", tns_end_percent, 0, 100)
    abc_val = profile.parameters.defaults.get("ABC_AREA", 1) if abc_area is None else abc_area
    abc = _check_int("abc_area", abc_val, 0, 1)

    candidate: dict[str, Any] = {
        "clock_period_ns": clk,
        "PLACE_DENSITY_LB_ADDON": addon,
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    if core_utilization is not None:
        candidate["CORE_UTILIZATION"] = _check_int("core_utilization", core_utilization, 20, 85)
    elif profile.is_param_applicable("CORE_UTILIZATION"):
        candidate["CORE_UTILIZATION"] = int(profile.parameters.defaults.get("CORE_UTILIZATION", 55))

    profile.validate_params(candidate)

    logical_params = {
        "platform": profile.platform,
        "design": profile.design,
        "clock_period_ns": clk,
        "PLACE_DENSITY_LB_ADDON": f"{addon:.2f}",
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    make_params: dict[str, Any] = {
        "PLACE_DENSITY_LB_ADDON": f"{addon:.2f}",
        "ABC_AREA": abc,
        "TNS_END_PERCENT": tns_pct,
    }
    if "CORE_UTILIZATION" in candidate:
        logical_params["CORE_UTILIZATION"] = candidate["CORE_UTILIZATION"]
        make_params["CORE_UTILIZATION"] = candidate["CORE_UTILIZATION"]

    run_id = make_unique_run_id(logical_params)
    sdc_path, sdc_diff = _write_sdc_internal(
        run_id=run_id, clock_period_ns=clk, profile=profile, state_dir=state_dir, orfs_flow=orfs_flow
    )
    make_params["SDC_FILE"] = str(sdc_path)
    rec = run_orfs(
        platform=profile.platform,
        design=profile.design,
        params=make_params,
        variant=run_id,
        orfs_flow=orfs_flow,
        state_dir=state_dir,
        timeout_s=float(profile.default_timeout_s),
    )
    rec["clock_period_ns"] = clk
    rec["sdc_diff"] = sdc_diff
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
        return get_run_metrics(
            run_id=args["run_id"],
            platform=args.get("platform", "nangate45"),
            design=args.get("design", "gcd"),
            state_dir=state_dir,
            orfs_flow=orfs_flow,
        )
    if name == "run_flow":
        return run_flow(
            clock_period_ns=args["clock_period_ns"],
            core_utilization=args.get("core_utilization"),
            place_density_lb_addon=args.get("place_density_lb_addon", 0.20),
            abc_area=args.get("abc_area"),
            tns_end_percent=args.get("tns_end_percent", 100),
            platform=args.get("platform", "nangate45"),
            design=args.get("design", "gcd"),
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
        return build_run_digest(args.get("platform", "nangate45"), args.get("design", "gcd"), rid, orfs_flow=orfs_flow, include_sta_paths=True)
    if name == "run_setup_eco":
        rid = _check_run_id(args["run_id"])
        return _run_setup_eco(run_id=rid, orfs_flow=orfs_flow, state_dir=state_dir)
    raise ValueError(f"Unknown or disallowed tool: {name!r}")
