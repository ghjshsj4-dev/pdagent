"""Typed Tool Registry & parameter validator for pdagent v0.9 (zero-hallucination boundary)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pdagent.execution.stage_catalog import STAGE_ORDER


@dataclass(frozen=True)
class ParamSpec:
    name: str
    py_type: str  # "float" | "int" | "str" | "bool" | "dict"
    required: bool = False
    minimum: float | None = None
    maximum: float | None = None
    choices: tuple[str, ...] | None = None
    clarification_hint: str | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    stage: str  # stage name or "any"
    permission: str  # "R0_READ" | "R1_ANALYSIS" | "W1_SANDBOX_WRITE" | "W2_SHARED_WRITE"
    description: str
    requires_hitl: bool = False
    params: dict[str, ParamSpec] = field(default_factory=dict)


@dataclass(frozen=True)
class ValidationOutcome:
    ok: bool
    tool_name: str
    validated_args: dict[str, Any]
    errors: list[str]
    clarifications: list[str]


class TypedToolRegistry:
    """Authoritative registry of allowed v0.9 stage operations and parameter bounds."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._register_defaults()

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec:
        if name not in self._tools:
            raise KeyError(f"Unregistered tool {name!r}. Allowed: {sorted(self._tools)}")
        return self._tools[name]

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "stage": t.stage,
                "permission": t.permission,
                "requires_hitl": t.requires_hitl,
                "description": t.description,
                "parameters": list(t.params.keys()),
            }
            for t in self._tools.values()
        ]

    def validate_call(self, tool_name: str, args: dict[str, Any] | None) -> ValidationOutcome:
        if tool_name not in self._tools:
            return ValidationOutcome(False, tool_name, {}, [f"Unregistered tool: {tool_name!r}"], [])
        spec = self._tools[tool_name]
        raw = dict(args or {})
        errors: list[str] = []
        clarifications: list[str] = []
        validated: dict[str, Any] = {}

        for key in raw:
            if key not in spec.params:
                errors.append(f"Unknown parameter {key!r} for tool {tool_name!r}")

        for pname, pspec in spec.params.items():
            if pname not in raw or raw[pname] is None:
                if pspec.required:
                    errors.append(f"Missing required parameter {pname!r} for {tool_name!r}")
                continue
            val = raw[pname]
            if pspec.py_type == "float":
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    errors.append(f"Parameter {pname!r} must be a number, got {type(val).__name__}")
                    continue
                fval = float(val)
                if pspec.minimum is not None and fval < pspec.minimum:
                    msg = f"Parameter {pname!r}={fval} is below minimum {pspec.minimum}"
                    (clarifications if pspec.clarification_hint else errors).append(
                        f"{msg}. {pspec.clarification_hint}" if pspec.clarification_hint else msg
                    )
                    continue
                if pspec.maximum is not None and fval > pspec.maximum:
                    msg = f"Parameter {pname!r}={fval} exceeds maximum {pspec.maximum}"
                    (clarifications if pspec.clarification_hint else errors).append(
                        f"{msg}. {pspec.clarification_hint}" if pspec.clarification_hint else msg
                    )
                    continue
                validated[pname] = fval
            elif pspec.py_type == "int":
                if isinstance(val, bool) or not isinstance(val, int):
                    errors.append(f"Parameter {pname!r} must be an integer, got {type(val).__name__}")
                    continue
                if pspec.minimum is not None and val < pspec.minimum:
                    errors.append(f"Parameter {pname!r}={val} is below minimum {pspec.minimum}")
                    continue
                if pspec.maximum is not None and val > pspec.maximum:
                    errors.append(f"Parameter {pname!r}={val} exceeds maximum {pspec.maximum}")
                    continue
                validated[pname] = val
            elif pspec.py_type == "str":
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"Parameter {pname!r} must be a non-empty string")
                    continue
                sval = val.strip()
                if pspec.choices and sval not in pspec.choices:
                    errors.append(f"Parameter {pname!r}={sval!r} not in allowed choices {list(pspec.choices)}")
                    continue
                validated[pname] = sval
            elif pspec.py_type == "dict":
                if not isinstance(val, dict):
                    errors.append(f"Parameter {pname!r} must be an object/dict")
                    continue
                validated[pname] = dict(val)

        return ValidationOutcome(
            ok=(not errors and not clarifications),
            tool_name=tool_name,
            validated_args=validated,
            errors=errors,
            clarifications=clarifications,
        )

    def _register_defaults(self) -> None:
        self.register(ToolSpec("design.get_summary", "any", "R0_READ", "Get active session design summary."))
        self.register(ToolSpec(
            "design.get_checkpoint", "any", "R0_READ", "Fetch immutable checkpoint metadata.",
            params={"checkpoint_id": ParamSpec("checkpoint_id", "str", required=False)},
        ))
        self.register(ToolSpec(
            "floorplan.configure", "floorplan", "W1_SANDBOX_WRITE",
            "Configure and run ORFS floorplan stage with validated bounds.",
            requires_hitl=True,
            params={
                "CORE_UTILIZATION": ParamSpec("CORE_UTILIZATION", "float", minimum=5.0, maximum=90.0),
                "CORE_ASPECT_RATIO": ParamSpec(
                    "CORE_ASPECT_RATIO", "float", minimum=0.1, maximum=1.0,
                    clarification_hint="OpenROAD initialize_floorplan expects height/width in (0.1, 1.0]. Did you mean width/height (e.g., 1/1.2 = 0.83)?",
                ),
                "CORE_MARGIN": ParamSpec("CORE_MARGIN", "float", minimum=0.0, maximum=100.0),
            },
        ))
        self.register(ToolSpec("floorplan.inspect", "floorplan", "R0_READ", "Inspect floorplan area and utilization."))
        self.register(ToolSpec("placement.inspect", "place", "R0_READ", "Inspect placement density and legality."))
        self.register(ToolSpec("timing.analyze", "any", "R1_ANALYSIS", "Inspect live WNS/TNS/critical paths on active checkpoint."))
        self.register(ToolSpec("congestion.analyze", "any", "R1_ANALYSIS", "Inspect routing congestion / overflow diagnostics."))
        self.register(ToolSpec("cts.inspect", "cts", "R0_READ", "Inspect clock tree skew and latency."))
        self.register(ToolSpec("routing.inspect", "route", "R0_READ", "Inspect global/detailed route status and DRC."))
        self.register(ToolSpec(
            "experiment.run_stage", "any", "W1_SANDBOX_WRITE",
            "Execute one authoritative ORFS stage into an isolated variant.",
            requires_hitl=True,
            params={
                "stage": ParamSpec("stage", "str", required=True, choices=STAGE_ORDER),
                "params": ParamSpec("params", "dict", required=False),
            },
        ))
        self.register(ToolSpec(
            "experiment.compare", "any", "R1_ANALYSIS", "Compare two checkpoints using fidelity-aware metrics.",
            params={
                "checkpoint_a": ParamSpec("checkpoint_a", "str", required=True),
                "checkpoint_b": ParamSpec("checkpoint_b", "str", required=True),
            },
        ))
        self.register(ToolSpec(
            "checkpoint.rollback", "any", "W2_SHARED_WRITE",
            "Create a non-destructive rollback branch from an earlier checkpoint (HITL required).",
            requires_hitl=True,
            params={
                "checkpoint_id": ParamSpec("checkpoint_id", "str", required=True),
                "reason": ParamSpec("reason", "str", required=True),
            },
        ))
