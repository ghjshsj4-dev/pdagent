"""Goal -> typed FlowPlan planner with Gemini option and deterministic fallback."""
from __future__ import annotations

import json
import os
import re
import urllib.request
import uuid
from typing import Any

from pdagent.design.registry import resolve_profile
from pdagent.execution.stage_catalog import STAGE_ORDER
from pdagent.v1.contracts import AutonomyEnvelope, FlowPlan

_STAGE_ALIASES = {
    "synth": "synth", "synthesis": "synth",
    "floorplan": "floorplan", "fp": "floorplan", "pdn": "floorplan",
    "place": "place", "placement": "place",
    "cts": "cts", "clock": "cts",
    "route": "route", "routing": "route",
    "signoff": "finish", "post-route": "finish", "postroute": "finish", "finish": "finish",
}


class Planner:
    def __init__(self, use_llm: bool = False, model: str = "gemini-2.5-flash") -> None:
        self.use_llm = use_llm
        self.model = model

    def plan(
        self,
        goal: str,
        *,
        design: str = "gcd",
        platform: str = "nangate45",
        mode: str = "guided",
        completed_stages: list[str] | None = None,
    ) -> FlowPlan:
        profile = resolve_profile(design=design, platform=platform)
        env = AutonomyEnvelope.for_mode(mode)
        knobs, stages = self._deterministic_parse(goal, completed_stages or [])

        # Respect design profile guard (e.g., never set CORE_UTILIZATION when FLOORPLAN_DEF is fixed).
        if getattr(profile, "floorplan_def", None) and "CORE_UTILIZATION" in knobs:
            knobs.pop("CORE_UTILIZATION", None)

        source = "deterministic"
        if self.use_llm and os.environ.get("GEMINI_API_KEY"):
            llm_out = self._try_gemini_plan(goal, design, platform, stages, knobs)
            if llm_out is not None:
                stages = [s for s in llm_out.get("stages", stages) if s in STAGE_ORDER] or stages
                for k, v in (llm_out.get("knobs") or {}).items():
                    if k in ("CORE_UTILIZATION", "CORE_MARGIN", "PLACE_DENSITY_LB_ADDON"):
                        if not (k == "CORE_UTILIZATION" and getattr(profile, "floorplan_def", None)):
                            knobs[k] = v
                source = f"gemini:{self.model}"

        gates = [
            {"gate": "setup_wns", "threshold": ">= 0.0 ns"},
            {"gate": "hold_wns", "threshold": ">= 0.0 ns"},
            {"gate": "drc_errors", "threshold": "== 0"},
        ]
        return FlowPlan(
            plan_id=f"plan_{uuid.uuid4().hex[:8]}",
            goal=goal.strip(),
            design=design,
            platform=platform,
            stages=stages,
            knobs=knobs,
            gates=gates,
            envelope=env,
            planner_source=source,
        )

    def _deterministic_parse(self, goal: str, completed: list[str]) -> tuple[dict[str, Any], list[str]]:
        low = goal.lower()
        knobs: dict[str, Any] = {}
        m_util = re.search(r"(\d+(?:\.\d+)?)\s*%?\s*(?:util|utilization)", low) or re.search(r"utilization\s*(?:of|at|=|to)?\s*(\d+(?:\.\d+)?)", low)
        if m_util:
            knobs["CORE_UTILIZATION"] = float(m_util.group(1))
        m_margin = re.search(r"(\d+(?:\.\d+)?)\s*u?m?\s*(?:core\s*)?margin", low)
        if m_margin:
            knobs["CORE_MARGIN"] = float(m_margin.group(1))

        # Determine target stage range
        if any(tok in low for tok in ("full flow", "rtl to", "signoff", "post-route", "postroute", "finish", "end-to-end", "all stages")):
            target_idx = len(STAGE_ORDER) - 1
        else:
            found = [STAGE_ORDER.index(st) for kw, st in _STAGE_ALIASES.items() if re.search(rf"\b{re.escape(kw)}\b", low)]
            target_idx = max(found) if found else len(STAGE_ORDER) - 1

        # Include only stages up to target_idx not already completed (or target stage if re-running)
        stages = [s for s in STAGE_ORDER[: target_idx + 1] if s not in completed]
        if not stages:
            stages = [STAGE_ORDER[target_idx]]
        return knobs, stages

    def _try_gemini_plan(self, goal: str, design: str, platform: str, default_stages: list[str], default_knobs: dict[str, Any]) -> dict[str, Any] | None:
        key = os.environ.get("GEMINI_API_KEY", "").strip()
        if not key:
            return None
        prompt = (
            f"Convert this Physical Design goal into JSON with keys 'stages' (subset of {STAGE_ORDER}) and 'knobs' "
            f"(optional CORE_UTILIZATION, CORE_MARGIN, PLACE_DENSITY_LB_ADDON). Design={design}/{platform}. Goal: {goal}. "
            f"Return ONLY valid JSON."
        )
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent?key={key}"
        payload = json.dumps({"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"responseMimeType": "application/json"}}).encode("utf-8")
        try:
            req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception:
            return None
