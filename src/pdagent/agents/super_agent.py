"""Super-Agent stage planner & typed tool dispatcher for pdagent v0.9."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.session.flow_session import FlowSession
from pdagent.skills.loader import list_skills, load_skill_instructions
from pdagent.tool_registry import TypedToolRegistry, ValidationOutcome


@dataclass(frozen=True)
class PlannedAction:
    prompt: str
    tool_name: str
    raw_args: dict[str, Any]
    validation: ValidationOutcome
    skill_name: str | None
    requires_hitl: bool
    permission: str
    status: str  # "ready" | "awaiting_approval" | "needs_clarification" | "rejected"
    notes: list[str] = field(default_factory=list)


_UTIL_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%?\s*(?:util|utilization)", re.IGNORECASE)
_UTIL_RE_ALT = re.compile(r"(?:util|utilization)(?:\s+of|\s*=|\s+at)?\s*(\d+(?:\.\d+)?)\s*%?", re.IGNORECASE)
_AR_RE = re.compile(r"(\d+(?:\.\d+)?)\s*aspect\s*ratio|aspect\s*ratio(?:\s+of|\s*=)?\s*(\d+(?:\.\d+)?)", re.IGNORECASE)
_MARGIN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*um?\s*(?:core\s*)?margin|(?:core\s*)?margin(?:\s+of|\s*=)?\s*(\d+(?:\.\d+)?)\s*um?", re.IGNORECASE)


def parse_stage_intent(prompt: str) -> tuple[str, dict[str, Any], str | None]:
    """Deterministic intent parser mapping natural language to a typed tool request."""
    low = prompt.strip().lower()
    if "rollback" in low or "roll back" in low:
        return "checkpoint.rollback", {}, "stage-floorplan"
    if "floorplan" in low or "utilization" in low or "aspect ratio" in low or "margin" in low:
        args: dict[str, Any] = {}
        m = _UTIL_RE.search(prompt) or _UTIL_RE_ALT.search(prompt)
        if m:
            args["CORE_UTILIZATION"] = float(m.group(1))
        m_ar = _AR_RE.search(prompt)
        if m_ar:
            args["CORE_ASPECT_RATIO"] = float(m_ar.group(1) or m_ar.group(2))
        m_mg = _MARGIN_RE.search(prompt)
        if m_mg:
            args["CORE_MARGIN"] = float(m_mg.group(1) or m_mg.group(2))
        return "floorplan.configure", args, "stage-floorplan"
    if "timing" in low or "slack" in low or "wns" in low:
        return "timing.analyze", {}, "stage-finish"
    if "congestion" in low or "overflow" in low:
        return "congestion.analyze", {}, "stage-route"
    for st in STAGE_ORDER:
        if f"run {st}" in low or f"next {st}" in low or low == st:
            return "experiment.run_stage", {"stage": st}, f"stage-{st}"
    return "design.get_summary", {}, None


class SuperAgent:
    """Plans stage actions using Mental Model + stage SKILL.md + TypedToolRegistry."""

    def __init__(self, registry: TypedToolRegistry | None = None) -> None:
        self.registry = registry or TypedToolRegistry()

    def available_stage_skills(self) -> list[str]:
        return [s.name for s in list_skills() if s.name.startswith("stage-")]

    def build_prompt_context(self, session: FlowSession, stage: str | None = None) -> dict[str, Any]:
        ctx = session.mental_model.build_planning_context()
        skill_text = ""
        if stage and f"stage-{stage}" in self.available_stage_skills():
            skill_text = load_skill_instructions(f"stage-{stage}")
        return {
            "mental_model": ctx,
            "allowed_tools": [t["name"] for t in self.registry.list_tools()],
            "stage_skill": skill_text,
        }

    def plan_from_prompt(
        self,
        prompt: str,
        session: FlowSession,
        *,
        explicit_tool: str | None = None,
        explicit_args: dict[str, Any] | None = None,
    ) -> PlannedAction:
        if explicit_tool is not None:
            tool_name, raw_args, skill_name = explicit_tool, dict(explicit_args or {}), None
        else:
            tool_name, raw_args, skill_name = parse_stage_intent(prompt)

        outcome = self.registry.validate_call(tool_name, raw_args)
        if not outcome.ok:
            status = "needs_clarification" if outcome.clarifications and not outcome.errors else "rejected"
            return PlannedAction(
                prompt=prompt,
                tool_name=tool_name,
                raw_args=raw_args,
                validation=outcome,
                skill_name=skill_name,
                requires_hitl=False,
                permission="NONE",
                status=status,
                notes=outcome.clarifications + outcome.errors,
            )

        spec = self.registry.get(tool_name)
        # Design-profile guard: block CORE_UTILIZATION on FLOORPLAN_DEF designs like aes.
        if tool_name == "floorplan.configure" and "CORE_UTILIZATION" in outcome.validated_args:
            design = session.mental_model.state["design"]["design"]
            if design == "aes":
                return PlannedAction(
                    prompt=prompt,
                    tool_name=tool_name,
                    raw_args=raw_args,
                    validation=outcome,
                    skill_name=skill_name,
                    requires_hitl=spec.requires_hitl,
                    permission=spec.permission,
                    status="rejected",
                    notes=["CORE_UTILIZATION is blocked on aes because FLOORPLAN_DEF is active."],
                )

        session.mental_model.set_user_intent({
            "target_stage": spec.stage,
            "description": prompt,
            "tool": tool_name,
            "parameters": outcome.validated_args,
        })
        return PlannedAction(
            prompt=prompt,
            tool_name=tool_name,
            raw_args=raw_args,
            validation=outcome,
            skill_name=skill_name,
            requires_hitl=spec.requires_hitl,
            permission=spec.permission,
            status="awaiting_approval" if spec.requires_hitl else "ready",
            notes=[],
        )
