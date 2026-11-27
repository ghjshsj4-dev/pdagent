"""State management for pdagent.

Tracks two files inside a state directory (default: runs/):
1. design_context.json — dictionary keyed by run_id (latest state of each run).
2. runs.jsonl          — append-only event log (one JSON object per line).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_STATE_DIR = Path("runs")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def ensure_state_dir(state_dir: Path = DEFAULT_STATE_DIR) -> Path:
    path = Path(state_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def load_design_context(state_dir: Path = DEFAULT_STATE_DIR) -> dict[str, Any]:
    ctx_path = Path(state_dir) / "design_context.json"
    if not ctx_path.exists():
        return {}
    return json.loads(ctx_path.read_text(encoding="utf-8"))


def save_run_context(
    run_id: str,
    record: dict[str, Any],
    state_dir: Path = DEFAULT_STATE_DIR,
) -> Path:
    """Save or update a single run_id entry in design_context.json atomically."""
    base = ensure_state_dir(state_dir)
    ctx_path = base / "design_context.json"
    context = load_design_context(base)

    entry = dict(record)
    entry["run_id"] = run_id
    entry.setdefault("timestamp_utc", _utc_now())
    context[run_id] = entry

    tmp_path = base / "design_context.json.tmp"
    tmp_path.write_text(json.dumps(context, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, ctx_path)
    return ctx_path


def append_event(
    event_type: str,
    payload: dict[str, Any],
    state_dir: Path = DEFAULT_STATE_DIR,
) -> Path:
    """Append one immutable event line to runs.jsonl."""
    base = ensure_state_dir(state_dir)
    log_path = base / "runs.jsonl"
    event = {
        "timestamp_utc": _utc_now(),
        "event_type": event_type,
        **payload,
    }
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, sort_keys=True) + "\n")
    return log_path


def read_events(state_dir: Path = DEFAULT_STATE_DIR) -> list[dict[str, Any]]:
    log_path = Path(state_dir) / "runs.jsonl"
    if not log_path.exists():
        return []
    events: list[dict[str, Any]] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            events.append(json.loads(line))
    return events


def next_run_id(prefix: str = "run", state_dir: Path = DEFAULT_STATE_DIR) -> str:
    """Return the next sequential run ID (e.g., run_01, run_02, ...)."""
    context = load_design_context(state_dir)
    pattern = re.compile(rf"^{re.escape(prefix)}_(\d+)$")
    max_num = 0
    for key in context:
        match = pattern.match(key)
        if match:
            max_num = max(max_num, int(match.group(1)))
    return f"{prefix}_{max_num + 1:02d}"
