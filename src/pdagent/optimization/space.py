"""Profile-derived normalized search space for sequential optimization engines."""

from __future__ import annotations

from dataclasses import dataclass
import random
from typing import Any

from pdagent.design.profile import DesignProfile

_INTEGER_PARAMS: frozenset[str] = frozenset({
    "CORE_UTILIZATION",
    "ABC_AREA",
    "TNS_END_PERCENT",
    "CTS_CLUSTER_SIZE",
    "CTS_CLUSTER_DIAMETER",
})


@dataclass(frozen=True)
class ParameterDim:
    name: str
    low: float
    high: float
    kind: str  # "float" | "int" | "binary"
    default: float

    def encode(self, value: float) -> float:
        if self.high <= self.low:
            return 0.5
        clamped = min(max(float(value), self.low), self.high)
        return (clamped - self.low) / (self.high - self.low)

    def decode(self, unit: float) -> Any:
        u = min(max(float(unit), 0.0), 1.0)
        raw = self.low + u * (self.high - self.low)
        if self.kind == "binary":
            return 1 if raw >= 0.5 else 0
        if self.kind == "int":
            return int(round(raw))
        return round(raw, 4)


class SearchSpace:
    """Normalized [0, 1]^d search space strictly bounded by a DesignProfile."""

    def __init__(self, profile: DesignProfile, dims: tuple[ParameterDim, ...]) -> None:
        self.profile = profile
        self.dims = dims
        self._by_name = {d.name: d for d in dims}

    @classmethod
    def from_profile(
        cls,
        profile: DesignProfile,
        *,
        clock_window: tuple[float, float] | None = None,
    ) -> "SearchSpace":
        dims: list[ParameterDim] = []
        for key in profile.parameters.applicable:
            if key in profile.parameters.inapplicable:
                continue
            if key == "clock_period_ns":
                lo_b, hi_b = profile.parameters.bounds.get("clock_period_ns", (0.10, 10.0))
                if clock_window is not None:
                    lo = max(lo_b, float(clock_window[0]))
                    hi = min(hi_b, float(clock_window[1]))
                else:
                    default_p = profile.clock.default_period_ns
                    lo = max(lo_b, round(default_p * 0.85, 4))
                    hi = min(hi_b, round(max(default_p * 2.8, default_p + 0.45), 4))
                if hi <= lo:
                    hi = min(hi_b, round(lo + 0.5, 4))
                dims.append(
                    ParameterDim(
                        name="clock_period_ns",
                        low=lo,
                        high=hi,
                        kind="float",
                        default=min(max(profile.clock.default_period_ns, lo), hi),
                    )
                )
            else:
                lo, hi = profile.parameters.bounds.get(key, (0.0, 1.0))
                kind = "binary" if (key == "ABC_AREA" or (lo == 0.0 and hi == 1.0)) else (
                    "int" if key in _INTEGER_PARAMS else "float"
                )
                default_val = float(profile.parameters.defaults.get(key, (lo + hi) / 2.0))
                dims.append(
                    ParameterDim(
                        name=key,
                        low=float(lo),
                        high=float(hi),
                        kind=kind,
                        default=min(max(default_val, lo), hi),
                    )
                )
        return cls(profile=profile, dims=tuple(dims))

    @property
    def ndim(self) -> int:
        return len(self.dims)

    def names(self) -> tuple[str, ...]:
        return tuple(d.name for d in self.dims)

    def encode(self, params: dict[str, Any]) -> list[float]:
        vec: list[float] = []
        for dim in self.dims:
            val = params.get(dim.name, dim.default)
            vec.append(dim.encode(float(val)))
        return vec

    def decode(self, vec: list[float]) -> dict[str, Any]:
        if len(vec) != len(self.dims):
            raise ValueError(f"Expected vector of length {len(self.dims)}, got {len(vec)}")
        params = {dim.name: dim.decode(u) for dim, u in zip(self.dims, vec)}
        # Double-check against DesignProfile guards before returning.
        return self.profile.validate_params(params)

    def sample_uniform(self, rng: random.Random) -> list[float]:
        return [rng.random() for _ in self.dims]
