"""Read-only Timing & Power Analyst + Checkpoint Comparator for pdagent v1.0 (P5)."""
from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from pdagent.checkpoints.ledger import CheckpointRecord

_POWER_ROW_RE = re.compile(
    r"^(Sequential|Combinational|Clock|Macro|Pad|Total)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\s+([0-9.]+)%"
)
_SLACK_RE = re.compile(r"([+-]?\d+\.\d+)\s+slack\s+\((VIOLATED|MET)\)")
_ENDPT_RE = re.compile(r"Endpoint:\s+(\S+)")


def parse_power_table(text: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line in (text or "").splitlines():
        m = _POWER_ROW_RE.match(line.strip())
        if m:
            rows.append({
                "group": m.group(1),
                "internal_w": float(m.group(2)),
                "switching_w": float(m.group(3)),
                "leakage_w": float(m.group(4)),
                "total_w": float(m.group(5)),
                "pct": float(m.group(6)),
            })
    return rows


def parse_slack_paths(text: str) -> list[dict[str, Any]]:
    paths: list[dict[str, Any]] = []
    cur_endpt: str | None = None
    for line in (text or "").splitlines():
        em = _ENDPT_RE.search(line)
        if em:
            cur_endpt = em.group(1)
        sm = _SLACK_RE.search(line)
        if sm:
            paths.append({"endpoint": cur_endpt or f"path_{len(paths) + 1}", "slack_ns": float(sm.group(1)), "status": sm.group(2)})
            cur_endpt = None
    return paths


class Analyst:
    """Queries live OpenROADShell (read-only) + reports to build structured tables & recommendations."""

    def analyze(
        self,
        *,
        checkpoint: CheckpointRecord,
        query_fn,
        orfs_flow: Path,
        question: str = "Analyze timing and power",
    ) -> dict[str, Any]:
        pwr_raw = query_fn("report_power")
        chk_raw = query_fn("report_checks -path_delay max -group_count 6")
        area_raw = query_fn("report_design_area")

        power_rows = parse_power_table(pwr_raw)
        paths = parse_slack_paths(chk_raw)

        # Fallback/augment with 6_report.json when available
        rjson: dict[str, Any] = {}
        rj = orfs_flow / "logs" / checkpoint.platform / checkpoint.design / checkpoint.variant / "6_report.json"
        if rj.is_file():
            try:
                rjson = json.loads(rj.read_text(encoding="utf-8"))
            except Exception:
                rjson = {}

        recs: list[str] = []
        wns = rjson.get("finish__timing__setup__ws")
        if wns is None and paths:
            wns = min(p["slack_ns"] for p in paths)
        util = rjson.get("finish__design__instance__utilization")
        if wns is not None and float(wns) < 0.0:
            recs.append(f"Setup timing is violated (WNS {float(wns):.4f} ns). Try Sandbox ECO `repair_timing -setup` or fork Floorplan with lower utilization.")
        if util is not None and float(util) > 0.80:
            recs.append(f"Final utilization is high ({float(util) * 100:.1f}%). Fork Floorplan with lower CORE_UTILIZATION (e.g. 45-50%) to reduce routing/cell crowding.")
        if checkpoint.platform == "nangate45":
            recs.append("Platform note: Nangate45 has a single VT flavor, so VT-swap is N/A; focus on gate sizing, buffering, or clock-tree skew. Use ASAP7 for multi-VT swap studies.")
        else:
            recs.append(f"On {checkpoint.platform}, consider swapping non-critical positive-slack cells to higher-VT to cut leakage power.")

        return {
            "checkpoint_id": checkpoint.checkpoint_id,
            "platform": checkpoint.platform,
            "design": checkpoint.design,
            "question": question,
            "power_table": power_rows,
            "critical_paths": paths,
            "area_summary": (area_raw or "").strip(),
            "recommendations": recs,
            "report_json": rjson,
        }


def compare_checkpoints(cp_a: CheckpointRecord, cp_b: CheckpointRecord, orfs_flow: Path) -> dict[str, Any]:
    def _load(cp: CheckpointRecord) -> dict[str, Any]:
        p = orfs_flow / "logs" / cp.platform / cp.design / cp.variant / "6_report.json"
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}

    ra, rb = _load(cp_a), _load(cp_b)
    keys = [
        ("Setup WNS (ns)", "finish__timing__setup__ws"),
        ("Setup TNS (ns)", "finish__timing__setup__tns"),
        ("Hold WNS (ns)", "finish__timing__hold__ws"),
        ("Total Power (W)", "finish__power__total"),
        ("Utilization", "finish__design__instance__utilization"),
    ]
    rows = []
    for label, k in keys:
        va, vb = ra.get(k), rb.get(k)
        delta = round(float(vb) - float(va), 6) if va is not None and vb is not None else None
        rows.append({"metric": label, "before": va, "after": vb, "delta": delta})
    return {"cp_a": cp_a.checkpoint_id, "cp_b": cp_b.checkpoint_id, "rows": rows}
