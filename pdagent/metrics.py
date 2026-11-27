"""Canonical metric extraction for pdagent.

Reads ORFS JSON reports (6_report.json / metadata.json) and optionally queries
OpenSTA directly for signed worst_slack and report_checks JSON.
Rule: missing or unparseable values ALWAYS stay None (JSON null), never 0.
"""

from __future__ import annotations

import glob
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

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


def load_json_metrics(json_path: Path) -> dict[str, Any]:
    """Extract canonical metrics from an ORFS 6_report.json or metadata.json file."""
    raw = json.loads(Path(json_path).read_text(encoding="utf-8"))

    worst_slack_ns = _to_float(raw.get("finish__timing__setup__ws"))
    fmax_hz = _to_float(raw.get("finish__timing__fmax"))
    fmax_mhz = round(fmax_hz / 1e6, 3) if fmax_hz is not None else None

    timing_passed: bool | None = None
    if worst_slack_ns is not None:
        timing_passed = worst_slack_ns >= 0.0

    return {
        "worst_slack_ns": worst_slack_ns,
        "tns_ns": _to_float(raw.get("finish__timing__setup__tns")),
        "hold_slack_ns": _to_float(raw.get("finish__timing__hold__ws")),
        "hold_tns_ns": _to_float(raw.get("finish__timing__hold__tns")),
        "fmax_mhz": fmax_mhz,
        "core_area_um2": _to_float(raw.get("finish__design__core__area")),
        "die_area_um2": _to_float(raw.get("finish__design__die__area")),
        "instance_area_um2": _to_float(raw.get("finish__design__instance__area")),
        "utilization": _to_float(raw.get("finish__design__instance__utilization")),
        "power_total_w": _to_float(raw.get("finish__power__total")),
        "setup_violation_count": _to_int(raw.get("finish__timing__drv__setup_violation_count")),
        "flow_errors": _to_int(raw.get("finish__flow__errors__count")),
        "timing_passed": timing_passed,
    }


def query_opensta_timing(
    odb_path: Path,
    sdc_path: Path,
    lib_dir: Path,
    spef_path: Path | None = None,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Run OpenSTA via OpenROAD to get signed worst_slack (ns) and worst path JSON."""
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

    lib_files = sorted(glob.glob(str(Path(lib_dir) / "*.lib")))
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
                points = top.get("points") or []
                result["worst_path_slack_ns"] = round(slack_s * 1e9, 6) if slack_s is not None else None
                result["worst_path_arrival_ns"] = round(arr_s * 1e9, 6) if arr_s is not None else None
                result["worst_path_required_ns"] = round(req_s * 1e9, 6) if req_s is not None else None
                result["worst_path_endpoint"] = points[-1].get("pin") if points else None
                result["worst_path_depth"] = len(points) if points else None
        except json.JSONDecodeError:
            pass

    return result


def collect_run_metrics(
    platform: str,
    design: str,
    variant: str,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    include_sta: bool = True,
) -> dict[str, Any]:
    """Collect canonical metrics for a completed ORFS flow variant."""
    log_dir = Path(orfs_flow) / "logs" / platform / design / variant
    res_dir = Path(orfs_flow) / "results" / platform / design / variant
    rep_dir = Path(orfs_flow) / "reports" / platform / design / variant
    lib_dir = Path(orfs_flow) / "platforms" / platform / "lib"

    json_path = log_dir / "metadata.json"
    if not json_path.exists():
        json_path = log_dir / "6_report.json"

    if json_path.exists():
        metrics = load_json_metrics(json_path)
    else:
        metrics = {
            "worst_slack_ns": None,
            "tns_ns": None,
            "hold_slack_ns": None,
            "hold_tns_ns": None,
            "fmax_mhz": None,
            "core_area_um2": None,
            "die_area_um2": None,
            "instance_area_um2": None,
            "utilization": None,
            "power_total_w": None,
            "setup_violation_count": None,
            "flow_errors": None,
            "timing_passed": None,
        }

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

    webp_files = sorted(str(p) for p in rep_dir.glob("*.webp")) if rep_dir.exists() else []
    metrics["webp_count"] = len(webp_files)
    return metrics
