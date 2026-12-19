"""Canonical metric extraction and strict validity checks for pdagent (v0.2).

- Discovers metadata.json under reports/ first, then logs/, then 6_report.json.
- Extracts per-clock Fmax (avoiding virtual-clock distortion) and all DRV counts.
- Cross-checks 6_report.json WNS against OpenSTA WNS (with read_spef).
- Missing or unparseable values ALWAYS stay None (JSON null), never 0.
"""

from __future__ import annotations

import glob
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from pdagent.design.registry import resolve_profile

DEFAULT_ORFS_FLOW = Path("/OpenROAD-flow-scripts/flow")
DEFAULT_OPENROAD_BIN = Path("/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad")


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _find_openroad_bin() -> str | None:
    found = shutil.which("openroad")
    if found:
        return found
    if DEFAULT_OPENROAD_BIN.exists():
        return str(DEFAULT_OPENROAD_BIN)
    return None


def load_json_metrics(json_path: Path, target_clock: str = "core_clock") -> dict[str, Any]:
    """Extract canonical metrics from ORFS metadata.json or 6_report.json."""
    raw = json.loads(Path(json_path).read_text(encoding="utf-8"))

    worst_slack_ns = _to_float(raw.get("finish__timing__setup__ws"))
    hold_slack_ns = _to_float(raw.get("finish__timing__hold__ws"))

    fmax_by_clock: dict[str, float] = {}
    for k, v in raw.items():
        if k.startswith("finish__timing__fmax__clock:"):
            clk_name = k.split("finish__timing__fmax__clock:", 1)[1]
            hz = _to_float(v)
            if hz is not None:
                fmax_by_clock[clk_name] = round(hz / 1e6, 3)

    if target_clock in fmax_by_clock:
        fmax_mhz: float | None = fmax_by_clock[target_clock]
    else:
        fmax_hz = _to_float(raw.get("finish__timing__fmax"))
        fmax_mhz = round(fmax_hz / 1e6, 3) if fmax_hz is not None else None

    max_slew = _to_int(raw.get("finish__timing__drv__max_slew"))
    max_cap = _to_int(raw.get("finish__timing__drv__max_cap"))
    max_fanout = _to_int(raw.get("finish__timing__drv__max_fanout"))
    drv_parts = [v for v in (max_slew, max_cap, max_fanout) if v is not None]
    drv_total = sum(drv_parts) if len(drv_parts) == 3 else None

    timing_passed: bool | None = None
    if worst_slack_ns is not None:
        timing_passed = worst_slack_ns >= 0.0

    return {
        "worst_slack_ns": worst_slack_ns,
        "tns_ns": _to_float(raw.get("finish__timing__setup__tns")),
        "hold_slack_ns": hold_slack_ns,
        "hold_tns_ns": _to_float(raw.get("finish__timing__hold__tns")),
        "fmax_mhz": fmax_mhz,
        "fmax_by_clock_mhz": fmax_by_clock,
        "core_area_um2": _to_float(raw.get("finish__design__core__area")),
        "die_area_um2": _to_float(raw.get("finish__design__die__area")),
        "instance_area_um2": _to_float(raw.get("finish__design__instance__area")),
        "utilization": _to_float(raw.get("finish__design__instance__utilization")),
        "power_total_w": _to_float(raw.get("finish__power__total")),
        "setup_violation_count": _to_int(raw.get("finish__timing__drv__setup_violation_count")),
        "drv_max_slew": max_slew,
        "drv_max_cap": max_cap,
        "drv_max_fanout": max_fanout,
        "drv_total": drv_total,
        "drc_errors": _to_int(raw.get("detailedroute__route__drc_errors")),
        "flow_errors": _to_int(raw.get("finish__flow__errors__count")),
        "timing_passed": timing_passed,
    }


def evaluate_validity(status: str, metrics: dict[str, Any]) -> dict[str, Any]:
    """Hard QoR validity predicate: status==ok, setup>=0, hold>=0, drv==0, errors==0."""
    reasons: list[str] = []
    if status != "ok":
        reasons.append(f"status={status}")
    ws = metrics.get("worst_slack_ns")
    if ws is None:
        reasons.append("missing_setup_slack")
    elif ws < 0.0:
        reasons.append(f"setup_violation({ws})")
    hs = metrics.get("hold_slack_ns")
    if hs is None:
        reasons.append("missing_hold_slack")
    elif hs < 0.0:
        reasons.append(f"hold_violation({hs})")
    drv = metrics.get("drv_total")
    if drv is None:
        reasons.append("missing_drv_counts")
    elif drv > 0:
        reasons.append(f"drv_violations({drv})")
    drc = metrics.get("drc_errors")
    if drc is not None and drc > 0:
        reasons.append(f"drc_violations({drc})")
    errs = metrics.get("flow_errors")
    if errs is not None and errs > 0:
        reasons.append(f"flow_errors({errs})")
    if metrics.get("sta_consistent") is False:
        reasons.append(f"sta_report_mismatch({metrics.get('sta_delta_ns')})")
    return {"valid": len(reasons) == 0, "reasons": reasons}


def ordered_liberty_files(lib_dir: Path) -> list[Path]:
    """Return Liberty files with primary stdcell libraries first (avoiding dummy_io unit poisoning)."""
    lib_dir = Path(lib_dir)
    if not lib_dir.is_dir():
        return []
    files = list(lib_dir.glob("*.lib"))
    files.sort(key=lambda p: ("dummy" in p.name.lower(), -p.stat().st_size, p.name))
    return files


def query_opensta_timing(
    odb_path: Path,
    sdc_path: Path,
    lib_dir: Path,
    spef_path: Path | None = None,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Run OpenSTA via OpenROAD to get signed worst_slack (ns) and top path JSON."""
    result: dict[str, Any] = {
        "sta_worst_slack_ns": None,
        "worst_path_slack_ns": None,
        "worst_path_arrival_ns": None,
        "worst_path_required_ns": None,
        "worst_path_endpoint": None,
        "worst_path_depth": None,
    }

    openroad_bin = _find_openroad_bin()
    if not openroad_bin or not Path(odb_path).exists() or not Path(sdc_path).exists():
        return result

    lib_files = [str(p) for p in ordered_liberty_files(Path(lib_dir))]
    if not lib_files:
        return result

    tcl_lines = [f'read_liberty "{lib}"' for lib in lib_files]
    tcl_lines.append(f'read_db "{odb_path}"')
    tcl_lines.append(f'read_sdc "{sdc_path}"')
    if spef_path and Path(spef_path).exists():
        tcl_lines.append(f'read_spef "{spef_path}"')
    tcl_lines.extend([
        'puts "---SLACK_START---"',
        "report_worst_slack -max",
        'puts "---SLACK_END---"',
        'puts "---JSON_START---"',
        "report_checks -path_delay max -format json",
        'puts "---JSON_END---"',
    ])

    proc = subprocess.run(
        [openroad_bin, "-no_init", "-exit"],
        input="\n".join(tcl_lines) + "\n",
        text=True,
        capture_output=True,
        shell=False,
        timeout=timeout_s,
        check=False,
    )
    stdout = proc.stdout

    slack_match = re.search(
        r"---SLACK_START---.*?worst slack max\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        stdout,
        re.DOTALL | re.IGNORECASE,
    )
    if slack_match:
        result["sta_worst_slack_ns"] = _to_float(slack_match.group(1))

    json_match = re.search(r"---JSON_START---\s*(\{.*?\})\s*---JSON_END---", stdout, re.DOTALL)
    if json_match:
        try:
            payload = json.loads(json_match.group(1))
            checks = payload.get("checks") or []
            if checks:
                top = checks[0]
                slack_s = _to_float(top.get("slack"))
                arr_s = _to_float(top.get("data_arrival_time"))
                req_s = _to_float(top.get("required_time"))
                pts = top.get("source_path") or top.get("points") or top.get("path") or []
                unique_insts = {pt.get("instance") for pt in pts if pt.get("instance")}
                result["worst_path_slack_ns"] = round(slack_s * 1e9, 6) if slack_s is not None else None
                result["worst_path_arrival_ns"] = round(arr_s * 1e9, 6) if arr_s is not None else None
                result["worst_path_required_ns"] = round(req_s * 1e9, 6) if req_s is not None else None
                result["worst_path_endpoint"] = top.get("endpoint") or (pts[-1].get("pin") if pts else None)
                result["worst_path_depth"] = len(unique_insts) if unique_insts else (len(pts) if pts else None)
        except json.JSONDecodeError:
            pass

    return result


def _resolve_target_clock(platform: str, design: str, target_clock: str | None) -> str:
    if target_clock:
        return target_clock
    try:
        return resolve_profile(design=design, platform=platform).clock.primary_name
    except KeyError:
        return "core_clock"


def collect_run_metrics(
    platform: str,
    design: str,
    variant: str,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    include_sta: bool = True,
    target_clock: str | None = None,
) -> dict[str, Any]:
    """Collect canonical metrics for a completed ORFS flow variant."""
    resolved_clock = _resolve_target_clock(platform, design, target_clock)
    log_dir = Path(orfs_flow) / "logs" / platform / design / variant
    res_dir = Path(orfs_flow) / "results" / platform / design / variant
    rep_dir = Path(orfs_flow) / "reports" / platform / design / variant
    lib_dir = Path(orfs_flow) / "platforms" / platform / "lib"

    candidates = [
        rep_dir / "metadata.json",
        log_dir / "metadata.json",
        log_dir / "6_report.json",
    ]
    json_path = next((p for p in candidates if p.exists()), None)

    if json_path is not None:
        metrics = load_json_metrics(json_path, target_clock=resolved_clock)
        metrics["source_json"] = str(json_path)
        metrics["target_clock"] = resolved_clock
    else:
        metrics = {
            "worst_slack_ns": None,
            "tns_ns": None,
            "hold_slack_ns": None,
            "hold_tns_ns": None,
            "fmax_mhz": None,
            "fmax_by_clock_mhz": {},
            "core_area_um2": None,
            "die_area_um2": None,
            "instance_area_um2": None,
            "utilization": None,
            "power_total_w": None,
            "setup_violation_count": None,
            "drv_max_slew": None,
            "drv_max_cap": None,
            "drv_max_fanout": None,
            "drv_total": None,
            "flow_errors": None,
            "timing_passed": None,
            "source_json": None,
        }

    metrics["sta_delta_ns"] = None
    metrics["sta_consistent"] = None

    if include_sta:
        sta = query_opensta_timing(
            odb_path=res_dir / "6_final.odb",
            sdc_path=res_dir / "6_final.sdc",
            lib_dir=lib_dir,
            spef_path=res_dir / "6_final.spef",
        )
        metrics.update(sta)
        if metrics["worst_slack_ns"] is None and sta["sta_worst_slack_ns"] is not None:
            metrics["worst_slack_ns"] = sta["sta_worst_slack_ns"]
            metrics["timing_passed"] = sta["sta_worst_slack_ns"] >= 0.0
        elif metrics["worst_slack_ns"] is not None and sta["sta_worst_slack_ns"] is not None:
            delta = round(abs(metrics["worst_slack_ns"] - sta["sta_worst_slack_ns"]), 6)
            metrics["sta_delta_ns"] = delta
            metrics["sta_consistent"] = delta <= 0.006

    if metrics.get("drc_errors") is None:
        route_json = log_dir / "5_2_route.json"
        if route_json.exists():
            try:
                r_raw = json.loads(route_json.read_text(encoding="utf-8"))
                metrics["drc_errors"] = _to_int(r_raw.get("detailedroute__route__drc_errors"))
            except json.JSONDecodeError:
                pass
    webp_files = sorted(str(p) for p in rep_dir.glob("*.webp")) if rep_dir.exists() else []
    metrics["webp_count"] = len(webp_files)
    return metrics
