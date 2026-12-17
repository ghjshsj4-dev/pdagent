"""Minimal normalized physical-design abstractions for future macro/PDN workflows (v1.0+)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class MacroRecord:
    instance_name: str
    master_name: str
    width_um: float
    height_um: float
    position_x_um: float | None = None
    position_y_um: float | None = None
    orientation: str | None = None
    placement_status: str = "unplaced"
    halo_um: dict[str, float] = field(default_factory=lambda: {"left": 0.0, "right": 0.0, "top": 0.0, "bottom": 0.0})
    power_domain_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PowerDomainRecord:
    domain_id: str
    power_net: str
    ground_net: str
    layers: tuple[str, ...] = ()
    status: str = "applicable"  # "applicable" | "not_applicable" | "not_reported"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_macro_check_applicability(macros: list[MacroRecord]) -> dict[str, Any]:
    """Return explicit not_applicable (never fake PASS with 0 violations) for macro-less designs like GCD."""
    if not macros:
        return {"check": "macro_placement", "status": "not_applicable", "macro_count": 0}
    return {"check": "macro_placement", "status": "applicable", "macro_count": len(macros)}
