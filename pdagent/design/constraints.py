"""Generic SDC constraint inspection, validation, and controlled modification."""

from __future__ import annotations

from dataclasses import dataclass
import difflib
from pathlib import Path
import re

UNSUPPORTED_CONSTRUCTS: tuple[tuple[str, str], ...] = (
    ("create_generated_clock", r"\bcreate_generated_clock\b"),
    ("set_clock_groups", r"\bset_clock_groups\b"),
    ("set_multicycle_path", r"\bset_multicycle_path\b"),
    ("set_false_path", r"\bset_false_path\b"),
    ("set_max_delay", r"\bset_max_delay\b"),
    ("set_min_delay", r"\bset_min_delay\b"),
    ("source", r"^\s*source\s+"),
)

_RE_CURRENT_DESIGN = re.compile(r"^\s*current_design\s+(\S+)")
_RE_CLK_NAME = re.compile(r"^\s*set\s+clk_name\s+(\S+)")
_RE_CLK_IO_NAME = re.compile(r"^\s*set\s+clk_io_name\s+(\S+)")
_RE_CLK_PERIOD = re.compile(r"^(\s*set\s+clk_period\s+)([0-9]+(?:\.[0-9]+)?)(\s*(?:#.*)?)$")
_RE_CREATE_CLOCK = re.compile(r"^\s*create_clock\b(.*)$")


class ConstraintModificationError(ValueError):
    """Raised when automated SDC modification is refused for safety."""


@dataclass(frozen=True)
class ConstraintAudit:
    source_path: Path
    current_design: str | None
    clock_name: str | None
    virtual_clock_name: str | None
    clock_period_ns: float | None
    real_clock_count: int
    virtual_clock_count: int
    modifiable: bool
    mode: str
    unsupported_constructs: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class SDCChangeResult:
    source_path: Path
    output_path: Path
    old_period_ns: float
    new_period_ns: float
    diff: str


def _is_virtual_create_clock(args: str) -> bool:
    stripped = re.sub(r"-name\s+\S+", "", args)
    stripped = re.sub(r"-period\s+\S+", "", stripped)
    stripped = re.sub(r"-waveform\s+\{[^}]*\}", "", stripped)
    return not stripped.strip()


def inspect_sdc(sdc_path: Path) -> ConstraintAudit:
    path = Path(sdc_path)
    text = path.read_text(encoding="utf-8")
    current_design: str | None = None
    clk_name: str | None = None
    clk_io_name: str | None = None
    clk_period: float | None = None
    period_lines = 0
    real_clocks = 0
    virtual_clocks = 0
    unsupported: list[str] = []
    reasons: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        for name, pattern in UNSUPPORTED_CONSTRUCTS:
            if re.search(pattern, raw_line) and name not in unsupported:
                unsupported.append(name)
                reasons.append(f"Unsupported SDC construct '{name}' requires diagnosis-only mode.")
        if m := _RE_CURRENT_DESIGN.match(raw_line):
            current_design = m.group(1)
        elif m := _RE_CLK_NAME.match(raw_line):
            clk_name = m.group(1)
        elif m := _RE_CLK_IO_NAME.match(raw_line):
            clk_io_name = m.group(1)
        elif m := _RE_CLK_PERIOD.match(raw_line):
            clk_period = float(m.group(2))
            period_lines += 1
        elif m := _RE_CREATE_CLOCK.match(raw_line):
            if _is_virtual_create_clock(m.group(1)):
                virtual_clocks += 1
            else:
                real_clocks += 1

    if clk_io_name and clk_name:
        clk_io_name = clk_io_name.replace("$clk_name", clk_name)
    if real_clocks != 1:
        reasons.append(f"Expected exactly 1 real create_clock, found {real_clocks}.")
    if period_lines != 1 or clk_period is None:
        reasons.append(f"Expected exactly 1 'set clk_period <num>' line, found {period_lines}.")

    modifiable = not unsupported and not reasons
    return ConstraintAudit(
        source_path=path,
        current_design=current_design,
        clock_name=clk_name,
        virtual_clock_name=clk_io_name,
        clock_period_ns=clk_period,
        real_clock_count=real_clocks,
        virtual_clock_count=virtual_clocks,
        modifiable=modifiable,
        mode="modifiable" if modifiable else "diagnosis_only",
        unsupported_constructs=tuple(unsupported),
        reasons=tuple(reasons),
    )


def write_modified_sdc(
    source_sdc: Path, output_sdc: Path, new_period_ns: float
) -> SDCChangeResult:
    audit = inspect_sdc(source_sdc)
    if not audit.modifiable or audit.clock_period_ns is None:
        detail = "; ".join(audit.reasons) or "SDC is not safely modifiable"
        raise ConstraintModificationError(
            f"Refusing to modify {source_sdc} (diagnosis_only): {detail}"
        )
    out = Path(output_sdc)
    if out.exists():
        raise FileExistsError(f"Refusing to overwrite existing SDC: {out}")

    original = Path(source_sdc).read_text(encoding="utf-8")
    new_lines: list[str] = []
    replaced = 0
    for line in original.splitlines(keepends=True):
        m = _RE_CLK_PERIOD.match(line.rstrip("\r\n"))
        if m:
            ending = "\n" if line.endswith("\n") else ""
            new_lines.append(f"{m.group(1)}{new_period_ns:.4f}{m.group(3)}{ending}")
            replaced += 1
        else:
            new_lines.append(line)
    if replaced != 1:
        raise ConstraintModificationError(f"Expected 1 clk_period replacement, got {replaced}")

    modified = "".join(new_lines)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(modified, encoding="utf-8")
    diff = "".join(
        difflib.unified_diff(
            original.splitlines(keepends=True),
            modified.splitlines(keepends=True),
            fromfile=str(source_sdc),
            tofile=str(out),
        )
    )
    return SDCChangeResult(
        source_path=Path(source_sdc),
        output_path=out,
        old_period_ns=audit.clock_period_ns,
        new_period_ns=float(new_period_ns),
        diff=diff,
    )
