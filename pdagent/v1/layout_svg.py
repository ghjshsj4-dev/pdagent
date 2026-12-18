"""Fast live SVG chip layout renderer from any OpenROAD .odb checkpoint."""
from __future__ import annotations

from pathlib import Path
import re
import subprocess

from pdagent.checkpoints.ledger import CheckpointRecord
from pdagent.execution.stage_catalog import OPENROAD_BIN
from pdagent.runner import _load_orfs_env, openroad_lock

_DUMP_TCL = r'''
set db [ord::get_db]
set block [[$db getChip] getBlock]
set dbu [$block getDbUnitsPerMicron]
set die [$block getDieArea]
puts "DIE [expr {[$die xMin]/double($dbu)}] [expr {[$die yMin]/double($dbu)}] [expr {[$die xMax]/double($dbu)}] [expr {[$die yMax]/double($dbu)}]"
set core [$block getCoreArea]
puts "CORE [expr {[$core xMin]/double($dbu)}] [expr {[$core yMin]/double($dbu)}] [expr {[$core xMax]/double($dbu)}] [expr {[$core yMax]/double($dbu)}]"
foreach inst [$block getInsts] {
  if {[$inst isPlaced]} {
    set b [$inst getBBox]
    set m [[$inst getMaster] getName]
    puts "CELL $m [expr {[$b xMin]/double($dbu)}] [expr {[$b yMin]/double($dbu)}] [expr {[$b xMax]/double($dbu)}] [expr {[$b yMax]/double($dbu)}]"
  }
}
foreach term [$block getBTerms] {
  foreach pin [$term getBPins] {
    foreach box [$pin getBoxes] {
      puts "PIN [expr {[$box xMin]/double($dbu)}] [expr {[$box yMin]/double($dbu)}] [expr {[$box xMax]/double($dbu)}] [expr {[$box yMax]/double($dbu)}]"
    }
  }
}
'''


def _cell_color(master: str) -> str:
    m = master.upper()
    if "DFF" in m or "SDFF" in m or "LATCH" in m:
        return "#39c5cf"  # registers: cyan
    if "CLK" in m or "BUF" in m or "INV" in m:
        return "#3fb950"  # clock/buffers: green
    if "TAP" in m or "FILL" in m or "WELL" in m:
        return "#30363d"  # tap/fill: subtle gray
    return "#d9534f"      # combinational: crimson


def render_checkpoint_svg(cp: CheckpointRecord, lock_path: Path | None = None) -> str:
    odb = Path(cp.odb_path)
    cache = odb.with_suffix(".live.svg")
    if cache.is_file() and cache.stat().st_mtime >= odb.stat().st_mtime:
        return cache.read_text(encoding="utf-8")

    tcl = f'read_db "{odb}"\n{_DUMP_TCL}\nexit\n'
    env = _load_orfs_env()
    with openroad_lock(lock_path) if lock_path else openroad_lock():
        proc = subprocess.run(
            [OPENROAD_BIN, "-no_init", "-exit"],
            input=tcl, text=True, capture_output=True, env=env, timeout=30, check=False,
        )

    die = (0.0, 0.0, 100.0, 100.0)
    core = None
    cells: list[tuple[str, float, float, float, float]] = []
    pins: list[tuple[float, float, float, float]] = []
    for line in (proc.stdout or "").splitlines():
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "DIE" and len(parts) == 5:
            die = tuple(float(x) for x in parts[1:])  # type: ignore[assignment]
        elif parts[0] == "CORE" and len(parts) == 5:
            core = tuple(float(x) for x in parts[1:])
        elif parts[0] == "CELL" and len(parts) == 6:
            cells.append((parts[1], float(parts[2]), float(parts[3]), float(parts[4]), float(parts[5])))
        elif parts[0] == "PIN" and len(parts) == 5:
            pins.append(tuple(float(x) for x in parts[1:]))  # type: ignore[assignment]

    x0, y0, x1, y1 = die
    w, h = max(1.0, x1 - x0), max(1.0, y1 - y0)
    pad = max(w, h) * 0.05
    vx, vy, vw, vh = x0 - pad, y0 - pad, w + 2 * pad, h + 2 * pad

    def fy(y: float) -> float:
        return y1 - (y - y0)

    elems = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vx:.2f} {vy:.2f} {vw:.2f} {vh:.2f}" style="background:#06080c">',
        f'<rect x="{x0:.2f}" y="{y0:.2f}" width="{w:.2f}" height="{h:.2f}" fill="#0c1118" stroke="#58a6ff" stroke-width="{max(w,h)*0.005:.3f}"/>',
    ]
    if core:
        cx0, cy0, cx1, cy1 = core
        elems.append(
            f'<rect x="{cx0:.2f}" y="{fy(cy1):.2f}" width="{cx1-cx0:.2f}" height="{cy1-cy0:.2f}" fill="none" stroke="#d29922" stroke-dasharray="{max(w,h)*0.012:.2f}" stroke-width="{max(w,h)*0.004:.3f}"/>'
        )
    for m, bx0, by0, bx1, by1 in cells:
        elems.append(
            f'<rect x="{bx0:.2f}" y="{fy(by1):.2f}" width="{max(0.15, bx1-bx0):.2f}" height="{max(0.15, by1-by0):.2f}" fill="{_cell_color(m)}" fill-opacity="0.82" stroke="#06080c" stroke-width="{max(w,h)*0.0012:.3f}"/>'
        )
    for px0, py0, px1, py1 in pins:
        elems.append(
            f'<rect x="{px0:.2f}" y="{fy(py1):.2f}" width="{max(0.4, px1-px0):.2f}" height="{max(0.4, py1-py0):.2f}" fill="#f0c419"/>'
        )
    lbl_sz = max(w, h) * 0.026
    elems.append(
        f'<text x="{x0:.2f}" y="{y0 - pad*0.25:.2f}" fill="#8b949e" font-family="monospace" font-size="{lbl_sz:.2f}">{cp.checkpoint_id} · {cp.stage.upper()} · {len(cells)} placed cells · {len(pins)} IO pins · Die {w:.1f}x{h:.1f} um</text>'
    )
    elems.append("</svg>")
    svg = "\n".join(elems)
    try:
        cache.write_text(svg, encoding="utf-8")
    except OSError:
        pass
    return svg
