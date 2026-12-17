"""Design profile schema, TOML loader, and parameter applicability validator."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import tomllib
from typing import Any


@dataclass(frozen=True)
class ClockSpec:
    primary_name: str
    port_name: str
    virtual_io_name: str
    default_period_ns: float
    io_delay_pct: float
    latency_ns: float


@dataclass(frozen=True)
class ParameterSpec:
    applicable: tuple[str, ...]
    inapplicable: tuple[str, ...]
    inapplicable_reasons: dict[str, str]
    defaults: dict[str, Any]
    bounds: dict[str, tuple[float, float]]


@dataclass(frozen=True)
class DesignProfile:
    schema_version: int
    id: str
    platform: str
    design: str
    top_module: str
    config_mk: str
    sdc_file: str
    has_floorplan_def: bool
    floorplan_def: str
    clock: ClockSpec
    parameters: ParameterSpec
    default_timeout_s: int = 300

    def config_mk_path(self, orfs_flow: Path) -> Path:
        return orfs_flow / self.config_mk

    def sdc_path(self, orfs_flow: Path) -> Path:
        return orfs_flow / self.sdc_file

    def is_param_applicable(self, name: str) -> bool:
        return name in self.parameters.applicable and name not in self.parameters.inapplicable

    def validate_params(self, params: dict[str, Any]) -> dict[str, Any]:
        validated: dict[str, Any] = {}
        for key, value in params.items():
            if key in self.parameters.inapplicable:
                reason = self.parameters.inapplicable_reasons.get(
                    key, "marked inapplicable in design profile"
                )
                raise ValueError(f"Parameter '{key}' is not applicable to {self.id}: {reason}")
            if key not in self.parameters.applicable:
                raise ValueError(
                    f"Unsupported parameter '{key}' for {self.id}. "
                    f"Applicable: {list(self.parameters.applicable)}"
                )
            if key in self.parameters.bounds:
                if isinstance(value, bool):
                    raise ValueError(f"Parameter '{key}' must be numeric, not bool")
                try:
                    num = float(value)
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"Parameter '{key}' must be numeric: {value!r}") from exc
                lo, hi = self.parameters.bounds[key]
                if not (lo <= num <= hi):
                    raise ValueError(
                        f"Parameter '{key}'={value} out of bounds [{lo}, {hi}] for {self.id}"
                    )
            validated[key] = value
        return validated


def load_profile(path: Path) -> DesignProfile:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    version = data.get("schema_version")
    if version != 1:
        raise ValueError(f"Unsupported profile schema_version={version!r} in {path}")

    clk = data["clock"]
    prm = data["parameters"]
    bounds = {k: (float(v[0]), float(v[1])) for k, v in prm.get("bounds", {}).items()}
    applicable = tuple(prm.get("applicable", ()))
    inapplicable = tuple(prm.get("inapplicable", ()))
    has_fp = bool(data.get("has_floorplan_def", False))

    if has_fp and "CORE_UTILIZATION" in applicable:
        raise ValueError(
            f"Profile {path.name} sets has_floorplan_def=true so CORE_UTILIZATION cannot be applicable"
        )

    return DesignProfile(
        schema_version=version,
        id=str(data["id"]),
        platform=str(data["platform"]),
        design=str(data["design"]),
        top_module=str(data["top_module"]),
        config_mk=str(data["config_mk"]),
        sdc_file=str(data["sdc_file"]),
        has_floorplan_def=has_fp,
        floorplan_def=str(data.get("floorplan_def", "")),
        clock=ClockSpec(
            primary_name=str(clk["primary_name"]),
            port_name=str(clk["port_name"]),
            virtual_io_name=str(clk.get("virtual_io_name", "")),
            default_period_ns=float(clk["default_period_ns"]),
            io_delay_pct=float(clk.get("io_delay_pct", 0.2)),
            latency_ns=float(clk.get("latency_ns", 0.0)),
        ),
        parameters=ParameterSpec(
            applicable=applicable,
            inapplicable=inapplicable,
            inapplicable_reasons=dict(prm.get("inapplicable_reasons", {})),
            defaults=dict(prm.get("defaults", {})),
            bounds=bounds,
        ),
        default_timeout_s=int(data.get("runtime", {}).get("default_timeout_s", 300)),
    )
