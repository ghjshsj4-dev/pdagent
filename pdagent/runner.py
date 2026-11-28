"""Sequential ORFS runner for pdagent.

Key safety guarantees:
- Sources /OpenROAD-flow-scripts/env.sh from flow/ without using shell=True for make.
- Assigns unique FLOW_VARIANT IDs (run_01, run_02, ...).
- Uses start_new_session=True + os.killpg() on timeout so no orphan OpenROAD processes survive.
- Holds an exclusive file lock (runs/.openroad.lock) so ORFS runs and MCP never overlap.
"""

from __future__ import annotations

import fcntl
import os
import re
import signal
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from pdagent.metrics import DEFAULT_ORFS_FLOW, collect_run_metrics
from pdagent.state import (
    DEFAULT_STATE_DIR,
    append_event,
    ensure_state_dir,
    next_run_id,
    save_run_context,
)

_SAFE_VAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


@contextmanager
def openroad_lock(state_dir: Path = DEFAULT_STATE_DIR) -> Iterator[None]:
    """Exclusive non-blocking lock shared between runner.py and mcp_inspector.py."""
    base = ensure_state_dir(state_dir)
    lock_path = base / ".openroad.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f"Another OpenROAD or MCP process holds {lock_path}. "
                "Wait for it to finish before starting a new run."
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _load_orfs_env(orfs_flow: Path = DEFAULT_ORFS_FLOW) -> dict[str, str]:
    """Source ../env.sh from flow/ using clean system PATH (stripping active venv)."""
    clean_env = dict(os.environ)
    venv_dir = clean_env.pop("VIRTUAL_ENV", None)
    if venv_dir and "PATH" in clean_env:
        venv_bin = str(Path(venv_dir) / "bin")
        clean_env["PATH"] = os.pathsep.join(
            part for part in clean_env["PATH"].split(os.pathsep) if part != venv_bin
        )
    proc = subprocess.run(
        ["/bin/bash", "-c", "source ../env.sh >/dev/null 2>&1 && env -0"],
        cwd=str(orfs_flow),
        env=clean_env,
        capture_output=True,
        shell=False,
        check=True,
    )
    env: dict[str, str] = {}
    for entry in proc.stdout.decode("utf-8", errors="replace").split("\0"):
        if "=" in entry:
            key, val = entry.split("=", 1)
            env[key] = val
    return env


def run_process_with_killpg(
    cmd: list[str],
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Run a command with shell=False, start_new_session=True, and os.killpg cleanup on timeout."""
    t0 = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        shell=False,
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=timeout_s)
        status = "ok" if proc.returncode == 0 else "failed"
        return {
            "status": status,
            "returncode": proc.returncode,
            "duration_s": round(time.monotonic() - t0, 2),
            "output_tail": output[-2000:] if output else "",
        }
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
        return {
            "status": "timeout",
            "returncode": -1,
            "duration_s": round(time.monotonic() - t0, 2),
            "output_tail": f"Timed out after {timeout_s}s and killed process group.",
        }


def run_orfs(
    platform: str = "nangate45",
    design: str = "gcd",
    params: dict[str, Any] | None = None,
    variant: str | None = None,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    state_dir: Path = DEFAULT_STATE_DIR,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Run one sequential ORFS flow, collect canonical metrics, and persist state."""
    overrides = params or {}
    for key in overrides:
        if not _SAFE_VAR_NAME.match(key):
            raise ValueError(f"Unsafe make variable name: {key!r}")

    with openroad_lock(state_dir=state_dir):
        run_id = variant or next_run_id(prefix="run", state_dir=state_dir)
        design_config = f"./designs/{platform}/{design}/config.mk"

        cmd = [
            "make",
            f"DESIGN_CONFIG={design_config}",
            f"FLOW_VARIANT={run_id}",
        ]
        for key, val in sorted(overrides.items()):
            cmd.append(f"{key}={val}")

        append_event(
            "run_started",
            {"run_id": run_id, "platform": platform, "design": design, "params": overrides},
            state_dir=state_dir,
        )

        env = _load_orfs_env(orfs_flow)
        exec_res = run_process_with_killpg(cmd, cwd=orfs_flow, env=env, timeout_s=timeout_s)

        metrics = collect_run_metrics(
            platform=platform,
            design=design,
            variant=run_id,
            orfs_flow=orfs_flow,
            include_sta=(exec_res["status"] == "ok"),
        )

        record = {
            "run_id": run_id,
            "platform": platform,
            "design": design,
            "params": overrides,
            "status": exec_res["status"],
            "returncode": exec_res["returncode"],
            "duration_s": exec_res["duration_s"],
            "metrics": metrics,
        }
        save_run_context(run_id, record, state_dir=state_dir)
        append_event(
            "run_completed",
            {
                "run_id": run_id,
                "status": exec_res["status"],
                "duration_s": exec_res["duration_s"],
                "worst_slack_ns": metrics.get("worst_slack_ns"),
                "timing_passed": metrics.get("timing_passed"),
            },
            state_dir=state_dir,
        )
        return record
