"""Real OpenROAD layout geometry exporter & sandboxed setup-ECO engine.

Provides exact physical data for the interactive canvas in pdagent/ui.py:
- Export die area + all standard cell bounding boxes (in microns) from 6_final.odb.
- Export top critical path pin coordinates (in microns) from OpenSTA JSON.
- Run a sandboxed setup-timing ECO (`repair_timing -setup` + `detailed_placement`)
  on a copy of 6_final.odb under the global lock, returning before/after slack
  and the exact list of newly inserted buffers and resized cells.
"""

from __future__ import annotations

import glob
import json
import re
import subprocess
from pathlib import Path
from typing import Any

from pdagent.metrics import DEFAULT_OPENROAD_BIN, DEFAULT_ORFS_FLOW, _find_openroad_bin, _to_float
from pdagent.runner import openroad_lock
from pdagent.state import DEFAULT_STATE_DIR, append_event, ensure_state_dir

_SAFE_ID = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

_DUMP_CELLS_TCL = """
set _db [ord::get_db]
set _blk [[$_db getChip] getBlock]
set _dbu [$_blk getDbUnitsPerMicron]
set _die [$_blk getDieArea]
puts "DIE [$_die xMin] [$_die yMin] [$_die xMax] [$_die yMax] $_dbu"
foreach _inst [$_blk getInsts] {
  set _box [$_inst getBBox]
  set _m [[$_inst getMaster] getName]
  set _n [$_inst getName]
  puts "CELL $_n $_m [$_box xMin] [$_box yMin] [$_box xMax] [$_box yMax]"
}
"""


def _parse_layout_dump(block_text: str) -> tuple[dict[str, float], dict[str, dict[str, Any]]]:
    die = {"x1": 0.0, "y1": 0.0, "x2": 100.0, "y2": 100.0}
    dbu = 2000.0
    cells: dict[str, dict[str, Any]] = {}
    for line in block_text.splitlines():
        parts = line.strip().split()
        if not parts:
            continue
        if parts[0] == "DIE" and len(parts) >= 6:
            dbu = float(parts[5]) or 2000.0
            die = {
                "x1": round(float(parts[1]) / dbu, 3),
                "y1": round(float(parts[2]) / dbu, 3),
                "x2": round(float(parts[3]) / dbu, 3),
                "y2": round(float(parts[4]) / dbu, 3),
            }
        elif parts[0] == "CELL" and len(parts) >= 7:
            name, master = parts[1], parts[2]
            if master.startswith(("FILLCELL", "TAPCELL")):
                continue
            cells[name] = {
                "name": name,
                "master": master,
                "x1": round(float(parts[3]) / dbu, 3),
                "y1": round(float(parts[4]) / dbu, 3),
                "x2": round(float(parts[5]) / dbu, 3),
                "y2": round(float(parts[6]) / dbu, 3),
            }
    return die, cells


def _parse_slack_and_path(stdout: str, slack_tag: str, json_tag: str) -> tuple[float | None, list[dict[str, Any]]]:
    slack_val: float | None = None
    sm = re.search(
        rf"---{slack_tag}_START---.*?worst slack max\s+([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)",
        stdout,
        re.DOTALL | re.IGNORECASE,
    )
    if sm:
        slack_val = _to_float(sm.group(1))

    points_um: list[dict[str, Any]] = []
    jm = re.search(rf"---{json_tag}_START---\s*(\{{.*?\}})\s*---{json_tag}_END---", stdout, re.DOTALL)
    if jm:
        try:
            payload = json.loads(jm.group(1))
            checks = payload.get("checks") or []
            if checks:
                pts = checks[0].get("source_path") or checks[0].get("points") or checks[0].get("path") or []
                for pt in pts:
                    x, y = _to_float(pt.get("x")), _to_float(pt.get("y"))
                    if x is not None and y is not None:
                        points_um.append({
                            "instance": pt.get("instance") or "",
                            "cell": pt.get("cell") or "",
                            "pin": pt.get("pin") or "",
                            "x": round(x * 1e6, 3),
                            "y": round(y * 1e6, 3),
                        })
        except json.JSONDecodeError:
            pass
    return slack_val, points_um


def _resolve_run_files(run_id: str, platform: str, design: str, orfs_flow: Path) -> tuple[list[str], Path, Path, Path]:
    if not _SAFE_ID.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    res_dir = Path(orfs_flow) / "results" / platform / design / run_id
    lib_dir = Path(orfs_flow) / "platforms" / platform / "lib"
    odb = res_dir / "6_final.odb"
    sdc = res_dir / "6_final.sdc"
    spef = res_dir / "6_final.spef"
    if not odb.exists() or not sdc.exists():
        raise FileNotFoundError(f"Missing 6_final.odb or 6_final.sdc for run_id={run_id!r}")
    from pdagent.metrics import ordered_liberty_files
    libs = [str(p) for p in ordered_liberty_files(lib_dir)]
    if not libs:
        raise FileNotFoundError(f"No .lib files found in {lib_dir}")
    return libs, odb, sdc, spef


def export_layout_snapshot(
    run_id: str = "smoke_01",
    platform: str = "nangate45",
    design: str = "gcd",
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    timeout_s: int = 60,
) -> dict[str, Any]:
    """Export real cell boxes + worst setup critical path coordinates for a completed run."""
    libs, odb, sdc, spef = _resolve_run_files(run_id, platform, design, orfs_flow)
    openroad_bin = _find_openroad_bin() or str(DEFAULT_OPENROAD_BIN)

    tcl = [f'read_liberty "{lib}"' for lib in libs]
    tcl.append(f'read_db "{odb}"')
    tcl.append(f'read_sdc "{sdc}"')
    if spef.exists():
        tcl.append(f'read_spef "{spef}"')
    tcl.extend([
        'puts "---CELLS_START---"',
        _DUMP_CELLS_TCL,
        'puts "---CELLS_END---"',
        'puts "---SLACK_START---"',
        "report_worst_slack -max",
        'puts "---SLACK_END---"',
        'puts "---JSON_START---"',
        "report_checks -path_delay max -format json",
        'puts "---JSON_END---"',
    ])

    with openroad_lock():
        proc = subprocess.run(
            [openroad_bin, "-no_init", "-exit"],
            input="\n".join(tcl) + "\n",
            text=True,
            capture_output=True,
            shell=False,
            timeout=timeout_s,
            check=False,
        )

    cm = re.search(r"---CELLS_START---(.*?)---CELLS_END---", proc.stdout, re.DOTALL)
    die, cells = _parse_layout_dump(cm.group(1) if cm else "")
    slack_ns, path_pts = _parse_slack_and_path(proc.stdout, "SLACK", "JSON")

    return {
        "run_id": run_id,
        "die_um": die,
        "cell_count": len(cells),
        "cells": list(cells.values()),
        "worst_slack_ns": slack_ns,
        "critical_path": path_pts,
    }


def run_setup_eco(
    run_id: str = "smoke_01",
    platform: str = "nangate45",
    design: str = "gcd",
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    state_dir: Path = DEFAULT_STATE_DIR,
    timeout_s: int = 90,
) -> dict[str, Any]:
    """Run a real sandboxed OpenROAD setup ECO on a copy of 6_final.odb and return cell diffs."""
    libs, odb, sdc, spef = _resolve_run_files(run_id, platform, design, orfs_flow)
    openroad_bin = _find_openroad_bin() or str(DEFAULT_OPENROAD_BIN)
    eco_dir = ensure_state_dir(Path(state_dir) / "eco")
    eco_odb = (eco_dir / f"{run_id}_eco.odb").resolve()

    tcl = [f'read_liberty "{lib}"' for lib in libs]
    tcl.append(f'read_db "{odb}"')
    tcl.append(f'read_sdc "{sdc}"')
    if spef.exists():
        tcl.append(f'read_spef "{spef}"')
    tcl.extend([
        'puts "---BEFORE_CELLS_START---"',
        _DUMP_CELLS_TCL,
        'puts "---BEFORE_CELLS_END---"',
        'puts "---BEFORE_SLACK_START---"',
        "report_worst_slack -max",
        'puts "---BEFORE_SLACK_END---"',
        'puts "---BEFORE_JSON_START---"',
        "report_checks -path_delay max -format json",
        'puts "---BEFORE_JSON_END---"',
        # Sandboxed what-if global-route setup ECO (apples-to-apples GRT parasitics)
        "catch { remove_fillers }",
        f'source "{Path(orfs_flow) / "platforms" / platform / "setRC.tcl"}"'
        if (Path(orfs_flow) / "platforms" / platform / "setRC.tcl").exists()
        else "catch { set_wire_rc -signal -layer metal3 }; catch { set_wire_rc -clock -layer metal5 }",
        "global_route -allow_congestion",
        "estimate_parasitics -global_routing",
        'puts "---BEFORE_PL_SLACK_START---"',
        "report_worst_slack -max",
        'puts "---BEFORE_PL_SLACK_END---"',
        'if {[catch {repair_timing -setup -setup_margin 0.01} eco_err]} { puts "---ECO_ERROR_START---$eco_err---ECO_ERROR_END---" }',
        "catch { detailed_placement }",
        "global_route -allow_congestion",
        "estimate_parasitics -global_routing",
        f'write_db "{eco_odb}"',
        'puts "---AFTER_CELLS_START---"',
        _DUMP_CELLS_TCL,
        'puts "---AFTER_CELLS_END---"',
        'puts "---AFTER_SLACK_START---"',
        "report_worst_slack -max",
        'puts "---AFTER_SLACK_END---"',
        'puts "---AFTER_JSON_START---"',
        "report_checks -path_delay max -format json",
        'puts "---AFTER_JSON_END---"',
    ])

    with openroad_lock():
        proc = subprocess.run(
            [openroad_bin, "-no_init", "-exit"],
            input="\n".join(tcl) + "\n",
            text=True,
            capture_output=True,
            shell=False,
            timeout=timeout_s,
            check=False,
        )

    bm = re.search(r"---BEFORE_CELLS_START---(.*?)---BEFORE_CELLS_END---", proc.stdout, re.DOTALL)
    am = re.search(r"---AFTER_CELLS_START---(.*?)---AFTER_CELLS_END---", proc.stdout, re.DOTALL)
    die, before_cells = _parse_layout_dump(bm.group(1) if bm else "")
    _, after_cells = _parse_layout_dump(am.group(1) if am else "")

    before_spef_slack, before_path = _parse_slack_and_path(proc.stdout, "BEFORE_SLACK", "BEFORE_JSON")
    before_pl_slack, _ = _parse_slack_and_path(proc.stdout, "BEFORE_PL_SLACK", "BEFORE_PL_NONE")
    after_slack, after_path = _parse_slack_and_path(proc.stdout, "AFTER_SLACK", "AFTER_JSON")
    before_slack = before_pl_slack if before_pl_slack is not None else before_spef_slack
    err_m = re.search(r"---ECO_ERROR_START---(.*?)---ECO_ERROR_END---", proc.stdout, re.DOTALL)
    eco_error = err_m.group(1).strip() if err_m else None

    added = [c for name, c in after_cells.items() if name not in before_cells]
    resized = [
        {**c, "prev_master": before_cells[name]["master"]}
        for name, c in after_cells.items()
        if name in before_cells and before_cells[name]["master"] != c["master"]
    ]

    if eco_error is None and after_slack is None and proc.stderr.strip():
        eco_error = proc.stderr.strip().splitlines()[-1]

    append_event(
        "live_eco",
        {
            "run_id": run_id,
            "mode": "what_if_global_route_estimate",
            "before_spef_slack_ns": before_spef_slack,
            "before_slack_ns": before_slack,
            "after_slack_ns": after_slack,
            "eco_error": eco_error,
            "added_count": len(added),
            "resized_count": len(resized),
            "eco_odb": str(eco_odb),
        },
        state_dir=state_dir,
    )
    return {
        "run_id": run_id,
        "mode": "what_if_global_route_estimate",
        "die_um": die,
        "before_spef_slack_ns": before_spef_slack,
        "before_slack_ns": before_slack,
        "after_slack_ns": after_slack,
        "eco_error": eco_error,
        "before_path": before_path,
        "after_path": after_path,
        "cells": list(after_cells.values()),
        "added_cells": added,
        "resized_cells": resized,
        "eco_odb": str(eco_odb),
    }
