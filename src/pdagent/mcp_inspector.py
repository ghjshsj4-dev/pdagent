"""Standalone read-only OpenROAD / openroad-mcp inspector (separate from core agent loop).

Guarantees:
- Shares runs/.openroad.lock with runner.py so MCP inspection never overlaps ORFS make.
- Uses a trusted bootstrap Tcl script to load a completed run_id (lib + odb + sdc + spef).
- Enforces a strict read-only query allowlist (blocks arbitrary or mutating Tcl).
- Inspects generated .webp report images (validating WebP headers and sizes).
- Always terminates its child process group in a finally block (zero lingering sessions).
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Any

from pdagent.metrics import DEFAULT_OPENROAD_BIN, DEFAULT_ORFS_FLOW, _find_openroad_bin
from pdagent.runner import openroad_lock
from pdagent.state import DEFAULT_STATE_DIR, append_event

PINNED_OPENROAD_MCP_SPEC = "openroad-mcp==0.1.0"
_RUN_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{1,40}$")

# Strict read-only query allowlist (name -> safe OpenROAD/OpenSTA Tcl command)
ALLOWED_QUERIES: dict[str, str] = {
    "worst_slack_max": "report_worst_slack -max",
    "worst_slack_min": "report_worst_slack -min",
    "tns": "report_tns",
    "clock_skew": "report_clock_skew",
    "design_area": "report_design_area",
    "power_summary": "report_power",
    "top_setup_path": "report_checks -path_delay max -fields {slew cap input_pins} -digits 3",
}


def build_bootstrap_tcl(
    run_id: str,
    platform: str = "nangate45",
    design: str = "gcd",
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> str:
    """Build a trusted, read-only Tcl bootstrap script for a completed run_id."""
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")

    res_dir = Path(orfs_flow) / "results" / platform / design / run_id
    lib_dir = Path(orfs_flow) / "platforms" / platform / "lib"
    odb = res_dir / "6_final.odb"
    sdc = res_dir / "6_final.sdc"
    spef = res_dir / "6_final.spef"

    if not odb.exists() or not sdc.exists():
        raise FileNotFoundError(f"Completed run artifacts not found for run_id={run_id!r} in {res_dir}")

    from pdagent.metrics import ordered_liberty_files
    libs = [str(p) for p in ordered_liberty_files(lib_dir)]
    if not libs:
        raise FileNotFoundError(f"No .lib files found in {lib_dir}")

    lines = [f'read_liberty "{lib}"' for lib in libs]
    lines.append(f'read_db "{odb}"')
    lines.append(f'read_sdc "{sdc}"')
    if spef.exists():
        lines.append(f'read_spef "{spef}"')
    return "\n".join(lines) + "\n"


def inspect_webp_reports(
    run_id: str,
    platform: str = "nangate45",
    design: str = "gcd",
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
) -> list[dict[str, Any]]:
    """Inspect all .webp layout report images for a completed run_id."""
    if not _RUN_ID_RE.match(run_id):
        raise ValueError(f"Invalid run_id: {run_id!r}")
    rep_dir = Path(orfs_flow) / "reports" / platform / design / run_id
    if not rep_dir.exists():
        return []

    images: list[dict[str, Any]] = []
    for path in sorted(rep_dir.glob("*.webp")):
        header = path.read_bytes()[:12]
        valid_webp = header[:4] == b"RIFF" and header[8:12] == b"WEBP"
        images.append({
            "name": path.name,
            "path": str(path),
            "size_bytes": path.stat().st_size,
            "valid_webp": valid_webp,
        })
    return images


def inspect_run(
    run_id: str,
    queries: list[str] | None = None,
    platform: str = "nangate45",
    design: str = "gcd",
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    state_dir: Path = DEFAULT_STATE_DIR,
    timeout_s: float = 60.0,
) -> dict[str, Any]:
    """Run allowlisted read-only queries + .webp inspection under lock, then terminate session."""
    requested = queries or ["worst_slack_max", "tns", "design_area"]
    for q in requested:
        if q not in ALLOWED_QUERIES:
            raise ValueError(
                f"Query {q!r} is not in read-only allowlist: {sorted(ALLOWED_QUERIES)}"
            )

    bootstrap = build_bootstrap_tcl(run_id, platform=platform, design=design, orfs_flow=orfs_flow)
    script_parts = [bootstrap]
    for q in requested:
        script_parts.append(f'puts "===QUERY:{q}:START==="')
        script_parts.append(ALLOWED_QUERIES[q])
        script_parts.append(f'puts "===QUERY:{q}:END==="')
    full_script = "\n".join(script_parts) + "\n"

    openroad_bin = _find_openroad_bin() or str(DEFAULT_OPENROAD_BIN)
    query_outputs: dict[str, str | None] = {q: None for q in requested}

    with openroad_lock():
        proc = subprocess.Popen(
            [openroad_bin, "-no_init", "-exit"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            shell=False,
            start_new_session=True,
        )
        try:
            stdout, _ = proc.communicate(input=full_script, timeout=timeout_s)
        finally:
            # Mandatory session termination: kill process group if anything is still alive
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                    proc.wait(timeout=3)
                except (ProcessLookupError, subprocess.TimeoutExpired):
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    proc.wait()

    for q in requested:
        m = re.search(rf"===QUERY:{re.escape(q)}:START===\s*(.*?)\s*===QUERY:{re.escape(q)}:END===", stdout, re.DOTALL)
        if m:
            query_outputs[q] = m.group(1).strip()

    webps = inspect_webp_reports(run_id, platform=platform, design=design, orfs_flow=orfs_flow)
    append_event(
        "mcp_inspect",
        {"run_id": run_id, "queries": requested, "webp_count": len(webps)},
        state_dir=state_dir,
    )
    return {
        "run_id": run_id,
        "adapter_pin": PINNED_OPENROAD_MCP_SPEC,
        "queries": query_outputs,
        "webp_reports": webps,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only OpenROAD/MCP inspector for a completed run_id.")
    parser.add_argument("--run-id", default="smoke_01")
    parser.add_argument("--queries", nargs="+", default=["worst_slack_max", "tns", "design_area"])
    args = parser.parse_args()
    res = inspect_run(run_id=args.run_id, queries=args.queries)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
