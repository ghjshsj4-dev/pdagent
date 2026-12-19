"""Sequential ORFS runner for pdagent (v0.2).

Guarantees:
- One global exclusive lock (/tmp/pdagent-orfs.lock) across all runs, tests, and MCP.
- Collision-proof run IDs (run_<utc>_<paramhash8>) and refuses to overwrite existing ORFS variants.
- Passes NUM_CORES=2 for 2-core Codespaces and strips active .venv from PATH.
- Uses shell=False, start_new_session=True, and os.killpg() on timeout.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from pdagent.benchmarks.profiler import ProcessGroupRSSMonitor, read_children_peak_rss_mb
from pdagent.metrics import DEFAULT_ORFS_FLOW, collect_run_metrics, evaluate_validity
from pdagent.state import DEFAULT_STATE_DIR, append_event, ensure_state_dir, save_run_context
from pdagent.verification.manifest import create_manifest, save_manifest

GLOBAL_LOCK_PATH = Path("/tmp/pdagent-orfs.lock")
_SAFE_VAR_NAME = re.compile(r"^[A-Z][A-Z0-9_]*$")


@contextmanager
def openroad_lock(lock_path: Path = GLOBAL_LOCK_PATH) -> Iterator[None]:
    """Single global exclusive non-blocking lock shared by runner, metrics STA, and MCP."""
    resolved = Path(lock_path)
    if resolved.exists() and resolved.is_dir():
        resolved = resolved / ".openroad.lock"
    resolved.parent.mkdir(parents=True, exist_ok=True)
    with resolved.open("a+", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f"Another OpenROAD or MCP process holds {resolved}. "
                "Wait for it to finish before starting a new run."
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def param_fingerprint(params: dict[str, Any]) -> str:
    """Deterministic 8-char SHA-256 fingerprint of quantized run parameters."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:8]


def make_unique_run_id(params: dict[str, Any], prefix: str = "run") -> str:
    """Create a collision-proof run ID: run_<YYYYMMDDTHHMMSSZ>_<hash8>."""
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{prefix}_{ts}_{param_fingerprint(params)}"


def _load_orfs_env(orfs_flow: Path = DEFAULT_ORFS_FLOW) -> dict[str, str]:
    """Source ../env.sh from flow/ using clean ORFS PATH (preserving /opt/orfs-python, stripping pdagent .venv)."""
    clean_env = dict(os.environ)
    orfs_root = str(Path(orfs_flow).resolve().parent)
    strip_dirs: set[str] = set()

    # Only strip VIRTUAL_ENV if it is a local .venv (never strip ORFS's /opt/orfs-python)
    venv_dir = clean_env.get("VIRTUAL_ENV")
    if venv_dir and (Path(venv_dir).name == ".venv" or ".venv" in Path(venv_dir).parts) and not venv_dir.startswith(orfs_root):
        clean_env.pop("VIRTUAL_ENV", None)
        strip_dirs.add(str(Path(venv_dir) / "bin"))

    exe_path = Path(sys.executable)
    if ".venv" in exe_path.parts or ".venv" in exe_path.resolve().parts:
        strip_dirs.add(str(exe_path.parent))
        strip_dirs.add(str(exe_path.resolve().parent))

    # Strip outer Make variables and pdagent-only PYTHONPATH entries without wiping ORFS paths
    for var in ("PYTHONHOME", "MAKEFLAGS", "MFLAGS", "MAKELEVEL", "MAKEOVERRIDES"):
        clean_env.pop(var, None)
    if "PYTHONPATH" in clean_env:
        kept_pp = [
            part for part in clean_env["PYTHONPATH"].split(os.pathsep)
            if part and part not in (".", "src") and not part.endswith("/pdagent/src")
        ]
        if kept_pp:
            clean_env["PYTHONPATH"] = os.pathsep.join(kept_pp)
        else:
            clean_env.pop("PYTHONPATH", None)

    path_parts = [
        part
        for part in clean_env.get("PATH", "").split(os.pathsep)
        if part
        and part not in strip_dirs
        and not (part.endswith("/.venv/bin") and not part.startswith(orfs_root))
    ]
    orfs_py_bin = Path("/opt/orfs-python/bin")
    if orfs_py_bin.is_dir() and str(orfs_py_bin) not in path_parts:
        path_parts.insert(0, str(orfs_py_bin))
    clean_env["PATH"] = os.pathsep.join(path_parts)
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
    rss_monitor = ProcessGroupRSSMonitor(proc.pid)
    rss_monitor.start()
    try:
        output, _ = proc.communicate(timeout=timeout_s)
        peak_rss_mb = rss_monitor.stop()
        if peak_rss_mb <= 0.0:
            peak_rss_mb = read_children_peak_rss_mb()
        status = "ok" if proc.returncode == 0 else "failed"
        return {
            "status": status,
            "returncode": proc.returncode,
            "duration_s": round(time.monotonic() - t0, 2),
            "peak_rss_mb": peak_rss_mb,
            "output_tail": output[-2000:] if output else "",
        }
    except KeyboardInterrupt:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            proc.wait(timeout=3)
        except Exception:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        raise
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
        peak_rss_mb = rss_monitor.stop()
        if peak_rss_mb <= 0.0:
            peak_rss_mb = read_children_peak_rss_mb()
        return {
            "status": "timeout",
            "returncode": -1,
            "duration_s": round(time.monotonic() - t0, 2),
            "peak_rss_mb": peak_rss_mb,
            "output_tail": f"Timed out after {timeout_s}s and killed process group.",
        }
    finally:
        rss_monitor.stop()
        if proc.stdout:
            proc.stdout.close()


def run_orfs(
    platform: str = "nangate45",
    design: str = "gcd",
    params: dict[str, Any] | None = None,
    variant: str | None = None,
    orfs_flow: Path = DEFAULT_ORFS_FLOW,
    state_dir: Path = DEFAULT_STATE_DIR,
    timeout_s: float = 600.0,
    num_cores: int = 2,
    parent_run_id: str | None = None,
    fidelity: str = "detailed_route",
) -> dict[str, Any]:
    """Run one isolated, sequential ORFS flow, verify metrics, and persist state."""
    overrides = dict(params or {})
    for key in overrides:
        if not _SAFE_VAR_NAME.match(key):
            raise ValueError(f"Unsafe make variable name: {key!r}")

    fp = param_fingerprint(overrides)
    run_id = variant or make_unique_run_id(overrides)

    with openroad_lock():
        existing_res = Path(orfs_flow) / "results" / platform / design / run_id
        if existing_res.exists():
            raise FileExistsError(
                f"Refusing to reuse existing ORFS variant directory: {existing_res}. "
                "Every run must use a fresh, collision-proof run_id."
            )

        run_meta_dir = ensure_state_dir(Path(state_dir) / "meta" / run_id)
        (run_meta_dir / "params.json").write_text(
            json.dumps({"run_id": run_id, "fingerprint": fp, "params": overrides}, indent=2) + "\n",
            encoding="utf-8",
        )
        sdc_input = (
            Path(overrides["SDC_FILE"])
            if "SDC_FILE" in overrides
            else Path(orfs_flow) / "designs" / platform / design / "constraint.sdc"
        )
        manifest = create_manifest(
            run_id=run_id,
            platform=platform,
            design=design,
            params=overrides,
            parent_run_id=parent_run_id,
            fidelity=fidelity,
            input_file_paths={
                "config_mk": Path(orfs_flow) / "designs" / platform / design / "config.mk",
                "sdc_file": sdc_input,
            },
        )
        save_manifest(manifest, state_dir=state_dir)

        design_config = f"./designs/{platform}/{design}/config.mk"
        cmd = [
            "make",
            f"DESIGN_CONFIG={design_config}",
            f"FLOW_VARIANT={run_id}",
            f"NUM_CORES={int(num_cores)}",
        ]
        for key, val in sorted(overrides.items()):
            cmd.append(f"{key}={val}")

        append_event(
            "run_started",
            {"run_id": run_id, "fingerprint": fp, "platform": platform, "design": design, "params": overrides},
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
        validity = evaluate_validity(exec_res["status"], metrics)

        record = {
            "run_id": run_id,
            "experiment_id": manifest.experiment_id,
            "parent_run_id": parent_run_id,
            "fidelity": fidelity,
            "manifest_sha256": manifest.manifest_sha256,
            "fingerprint": fp,
            "platform": platform,
            "design": design,
            "params": overrides,
            "status": exec_res["status"],
            "returncode": exec_res["returncode"],
            "duration_s": exec_res["duration_s"],
            "peak_rss_mb": exec_res.get("peak_rss_mb", 0.0),
            "valid": validity["valid"],
            "validity_reasons": validity["reasons"],
            "metrics": metrics,
        }
        save_run_context(run_id, record, state_dir=state_dir)
        append_event(
            "run_completed",
            {
                "run_id": run_id,
                "fingerprint": fp,
                "status": exec_res["status"],
                "duration_s": exec_res["duration_s"],
                "worst_slack_ns": metrics.get("worst_slack_ns"),
                "valid": validity["valid"],
                "validity_reasons": validity["reasons"],
            },
            state_dir=state_dir,
        )
        return record
