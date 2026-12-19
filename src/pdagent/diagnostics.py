"""Deterministic Physical Design diagnostics (Run Digest) for pdagent v0.2.

Transforms ORFS per-stage JSONs + OpenSTA top-5 path JSON into a compact (~1.5 KB)
structured engineering digest so the LLM reasons from real silicon evidence.
"""

from __future__ import annotations

import glob
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from pdagent.metrics import (
    DEFAULT_OPENROAD_BIN,
    DEFAULT_ORFS_FLOW,
    _find_openroad_bin,
    _to_float,
    _to_int,
    collect_run_metrics,
)
from pdagent.runner import openroad_lock

STAGE_FILES: list[tuple[str, str, str]] = [
    ("floorplan", "2_1_floorplan.json", "floorplan"),
    ("place", "3_5_place_dp.json", "detailedplace"),
    ("cts", "4_1_cts.json", "cts"),
    ("grt", "5_1_grt.json", "globalroute"),
    ("route", "5_2_route.json", "detailedroute"),
    ("finish", "6_report.json", "finish"),
]


def _extract_stage_progression(log_dir: Path) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    for label, filename, prefix in STAGE_FILES:
        p = log_dir / filename
        if not p.exists():
            continue
        raw = json.loads(p.read_text(encoding="utf-8"))
        ws = _to_float(raw.get(f"{prefix}__timing__setup__ws"))
        tns = _to_float(raw.get(f"{prefix}__timing__setup__tns"))
        util = _to_float(raw.get(f"{prefix}__design__instance__utilization"))
        if ws is None and tns is None and util is None:
            continue
        stages.append({"stage": label, "setup_ws_ns": ws, "setup_tns_ns": tns, "utilization": util})
    return stages


def analyze_sta_checks_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Parse OpenSTA report_checks -format json into path classes and cell/net delay splits."""
    checks = payload.get("checks") or []
    paths: list[dict[str, Any]] = []
    class_counts: dict[str, int] = {"reg2reg": 0, "in2reg": 0, "reg2out": 0, "in2out": 0}

    for chk in checks[:5]:
        pts = chk.get("source_path") or chk.get("points") or chk.get("path") or []
        if not pts:
            continue

        start_pt, end_pt = pts[0], pts[-1]
        src_clk = str(chk.get("source_clock") or "").lower()
        tgt_clk = str(chk.get("target_clock") or "").lower()
        start_is_port = (start_pt.get("instance") or "") == "" or src_clk.startswith("vclk")
        end_is_port = (end_pt.get("instance") or "") == "" or tgt_clk.startswith("vclk")
        if start_is_port and end_is_port:
            pclass = "in2out"
        elif start_is_port:
            pclass = "in2reg"
        elif end_is_port:
            pclass = "reg2out"
        else:
            pclass = "reg2reg"
        class_counts[pclass] += 1

        cell_delay_s = 0.0
        net_delay_s = 0.0
        max_slew_s = 0.0
        manhattan_m = 0.0
        prev = None
        for pt in pts:
            slew = _to_float(pt.get("slew"))
            if slew is not None and slew > max_slew_s:
                max_slew_s = slew
            if prev is not None:
                a0 = _to_float(prev.get("arrival"))
                a1 = _to_float(pt.get("arrival"))
                if a0 is not None and a1 is not None and a1 >= a0:
                    dt = a1 - a0
                    same_inst = (prev.get("instance") or "") != "" and prev.get("instance") == pt.get("instance")
                    if same_inst:
                        cell_delay_s += dt
                    else:
                        net_delay_s += dt
                x0, y0 = _to_float(prev.get("x")), _to_float(prev.get("y"))
                x1, y1 = _to_float(pt.get("x")), _to_float(pt.get("y"))
                if None not in (x0, y0, x1, y1):
                    manhattan_m += abs(x1 - x0) + abs(y1 - y0)
            prev = pt

        slack_s = _to_float(chk.get("slack"))
        arr_s = _to_float(chk.get("data_arrival_time"))
        req_s = _to_float(chk.get("required_time"))
        total_delay = cell_delay_s + net_delay_s
        cell_pct = round(100.0 * cell_delay_s / total_delay, 1) if total_delay > 0 else None

        paths.append({
            "path_class": pclass,
            "startpoint": start_pt.get("pin"),
            "endpoint": end_pt.get("pin"),
            "target_clock": chk.get("target_clock"),
            "slack_ns": round(slack_s * 1e9, 4) if slack_s is not None else None,
            "arrival_ns": round(arr_s * 1e9, 4) if arr_s is not None else None,
            "required_ns": round(req_s * 1e9, 4) if req_s is not None else None,
            "logic_depth": len({pt.get("instance") for pt in pts if pt.get("instance")}) or len(pts),
            "cell_delay_ns": round(cell_delay_s * 1e9, 4),
            "net_delay_ns": round(net_delay_s * 1e9, 4),
            "cell_delay_pct": cell_pct,
            "max_slew_ns": round(max_slew_s * 1e9, 4),
            "manhattan_um": round(manhattan_m * 1e6, 2),
        })

    return {"path_group_mix": class_counts, "top_paths": paths}


def query_top_paths(
    platform: str,
    design: str,
    variant: str,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    group_path_count: int = 5,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Query OpenSTA under global lock for top-N worst setup paths in JSON format."""
    res_dir = Path(orfs_flow) / "results" / platform / design / variant
    lib_dir = Path(orfs_flow) / "platforms" / platform / "lib"
    odb = res_dir / "6_final.odb"
    sdc = res_dir / "6_final.sdc"
    spef = res_dir / "6_final.spef"
    openroad_bin = _find_openroad_bin() or str(DEFAULT_OPENROAD_BIN)

    if not Path(openroad_bin).exists() or not odb.exists() or not sdc.exists():
        return {"path_group_mix": {}, "top_paths": []}

    from pdagent.metrics import ordered_liberty_files
    libs = [str(p) for p in ordered_liberty_files(lib_dir)]
    if not libs:
        return {"path_group_mix": {}, "top_paths": []}

    tcl_lines = [f'read_liberty "{lib}"' for lib in libs]
    tcl_lines.append(f'read_db "{odb}"')
    tcl_lines.append(f'read_sdc "{sdc}"')
    if spef.exists():
        tcl_lines.append(f'read_spef "{spef}"')
    tcl_lines.extend([
        'puts "---PATHS_START---"',
        f"report_checks -path_delay max -group_path_count {int(group_path_count)} -endpoint_path_count 1 -sort_by_slack -format json",
        'puts "---PATHS_END---"',
    ])

    with openroad_lock():
        proc = subprocess.run(
            [openroad_bin, "-no_init", "-exit"],
            input="\n".join(tcl_lines) + "\n",
            text=True,
            capture_output=True,
            shell=False,
            timeout=timeout_s,
            check=False,
        )

    m = re.search(r"---PATHS_START---\s*(\{.*?\})\s*---PATHS_END---", proc.stdout, re.DOTALL)
    if not m:
        return {"path_group_mix": {}, "top_paths": []}
    try:
        return analyze_sta_checks_payload(json.loads(m.group(1)))
    except json.JSONDecodeError:
        return {"path_group_mix": {}, "top_paths": []}


def estimate_target_period(
    clock_period_ns: float | None,
    worst_slack_ns: float | None,
    dominant_path_class: str | None,
    io_delay_pct: float = 0.20,
) -> float | None:
    """First-order T* estimate accounting for IO-bound path scaling."""
    if clock_period_ns is None or worst_slack_ns is None:
        return None
    if dominant_path_class in ("reg2out", "in2reg"):
        denom = max(0.2, 1.0 - io_delay_pct)
        return round(clock_period_ns - (worst_slack_ns / denom), 4)
    if dominant_path_class == "in2out":
        denom = max(0.2, 1.0 - 2.0 * io_delay_pct)
        return round(clock_period_ns - (worst_slack_ns / denom), 4)
    return round(clock_period_ns - worst_slack_ns, 4)


def build_run_digest(
    platform: str,
    design: str,
    variant: str,
    clock_period_ns: float | None = None,
    io_delay_pct: float = 0.20,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    include_sta_paths: bool = True,
    cache_dir: Path | None = Path("runs/meta"),
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Build (or load cached) compact (~1.5 KB) deterministic engineering Run Digest."""
    cache_path = (Path(cache_dir) / variant / "digest.json") if cache_dir is not None else None
    if cache_path is not None and include_sta_paths and not force_refresh and cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("platform") == platform and cached.get("design") == design:
                return cached
        except (OSError, json.JSONDecodeError):
            pass
    log_dir = Path(orfs_flow) / "logs" / platform / design / variant
    metrics = collect_run_metrics(platform, design, variant, orfs_flow=orfs_flow, include_sta=False)
    stages = _extract_stage_progression(log_dir)

    report_path = log_dir / "6_report.json"
    raw_finish = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}

    path_info = (
        query_top_paths(platform, design, variant, orfs_flow=orfs_flow)
        if include_sta_paths
        else {"path_group_mix": {}, "top_paths": []}
    )
    top_paths = path_info["top_paths"]
    dominant_class = top_paths[0]["path_class"] if top_paths else None

    # Deterministic bottleneck tags
    tags: list[str] = []
    if dominant_class in ("reg2out", "in2reg", "in2out"):
        tags.append(f"io_bound_{dominant_class}")
    if top_paths and top_paths[0].get("cell_delay_pct") is not None:
        if top_paths[0]["cell_delay_pct"] >= 65.0:
            tags.append("cell_delay_dominated")
        elif top_paths[0]["cell_delay_pct"] <= 45.0:
            tags.append("net_delay_dominated")
    if metrics.get("utilization") is not None and metrics["utilization"] >= 0.80:
        tags.append("high_utilization")
    if len(stages) >= 2:
        worst_drop, drop_stage = 0.0, None
        for prev_s, cur_s in zip(stages, stages[1:]):
            w0, w1 = prev_s.get("setup_ws_ns"), cur_s.get("setup_ws_ns")
            if w0 is not None and w1 is not None and (w1 - w0) < worst_drop:
                worst_drop = w1 - w0
                drop_stage = cur_s["stage"]
        if drop_stage and worst_drop < -0.02:
            tags.append(f"timing_drop_at_{drop_stage}")

    t_star = estimate_target_period(clock_period_ns, metrics.get("worst_slack_ns"), dominant_class, io_delay_pct)

    digest = {
        "run_id": variant,
        "platform": platform,
        "design": design,
        "constraint": {"clock_period_ns": clock_period_ns, "io_delay_pct": io_delay_pct},
        "summary": {
            "worst_slack_ns": metrics.get("worst_slack_ns"),
            "tns_ns": metrics.get("tns_ns"),
            "hold_slack_ns": metrics.get("hold_slack_ns"),
            "fmax_mhz": metrics.get("fmax_mhz"),
            "estimated_t_star_ns": t_star,
            "drv_total": metrics.get("drv_total"),
            "flow_errors": metrics.get("flow_errors"),
        },
        "physical": {
            "utilization": metrics.get("utilization"),
            "core_area_um2": metrics.get("core_area_um2"),
            "power_total_w": metrics.get("power_total_w"),
            "timing_repair_buffers": _to_int(raw_finish.get("finish__design__instance__count__class:timing_repair_buffer")),
            "clock_skew_setup_ns": _to_float(raw_finish.get("finish__clock__skew__setup")),
            "worst_vdd_drop_v": _to_float(raw_finish.get("finish__design_powergrid__drop__worst__net:VDD__corner:default")),
        },
        "stage_progression": stages,
        "path_group_mix": path_info["path_group_mix"],
        "top_paths": top_paths,
        "diagnosis_tags": tags,
    }
    if cache_path is not None and include_sta_paths:
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = cache_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(digest, indent=2) + "\n", encoding="utf-8")
            tmp.replace(cache_path)
        except OSError:
            pass
    return digest
