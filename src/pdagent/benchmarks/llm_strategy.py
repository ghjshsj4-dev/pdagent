"""Live LLM-backed benchmark strategy with strict telemetry and configurable RAG modes."""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import random
import re
from typing import Any, Callable
import urllib.request

from pdagent.benchmarks.schema import VALID_RAG_MODES, TrialRecord
from pdagent.benchmarks.strategies import Proposal, _clamp_param, _clock_search_window, _default_params
from pdagent.design.profile import DesignProfile


@dataclass(frozen=True)
class LLMCallResult:
    content: str
    model_id: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


def call_llm_json(messages: list[dict[str, str]], *, timeout_s: int = 120) -> LLMCallResult:
    """Call Gemini or OpenAI OpenAI-compatible chat completions API and return text + token usage.

    Fails loudly with RuntimeError if neither GEMINI_API_KEY nor OPENAI_API_KEY is set.
    """
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    api_key = openai_key or gemini_key
    if not api_key:
        raise RuntimeError(
            "No API key found for llm_stage_agent. "
            "Export GEMINI_API_KEY or OPENAI_API_KEY (or set Codespaces Secrets) before running."
        )

    if os.environ.get("PDAGENT_BASE_URL"):
        url = os.environ["PDAGENT_BASE_URL"].strip()
        model = os.environ.get("PDAGENT_MODEL", "gpt-4o-mini").strip()
    elif gemini_key and not openai_key:
        url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        model = os.environ.get("PDAGENT_MODEL", "gemini-2.5-flash").strip()
    else:
        url = "https://api.openai.com/v1/chat/completions"
        model = os.environ.get("PDAGENT_MODEL", "gpt-4o-mini").strip()

    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.0,
        "response_format": {"type": "json_object"},
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "pdagent/2.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    content = str(data["choices"][0]["message"].get("content") or "")
    usage = data.get("usage") or {}
    ptok = int(usage.get("prompt_tokens") or 0)
    ctok = int(usage.get("completion_tokens") or 0)
    ttok = int(usage.get("total_tokens") or (ptok + ctok))
    resolved_model = str(data.get("model") or model)
    return LLMCallResult(
        content=content,
        model_id=resolved_model,
        prompt_tokens=ptok,
        completion_tokens=ctok,
        total_tokens=ttok,
    )


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("LLM response JSON must be an object.")
    return parsed


def _retrieve_curated_rag(profile: DesignProfile, history: list[TrialRecord], top_k: int = 2) -> str:
    try:
        from pdagent.rag import KnowledgeIndex

        kb = KnowledgeIndex(use_chroma=False)
        if history and ((history[-1].drc_errors or 0) > 0 or (history[-1].drv_violations or 0) > 0):
            query = f"{profile.platform} routing DRC congestion placement density utilization"
        else:
            query = f"{profile.platform} setup timing slack clock period ABC_AREA synthesis"
        hits = kb.retrieve(query, top_k=top_k, log_event=False)
        if not hits:
            return ""
        chunks = [
            f"[{h['doc_id']}] {h.get('title', h['doc_id'])}: {str(h.get('text', h.get('snippet', '')))[:800]}"
            for h in hits
        ]
        return "\n".join(chunks)
    except Exception:
        return ""


class LLMStageAgentStrategy:
    """Live LLM-backed physical-design knob proposer with strict telemetry and RAG ablation."""

    name = "llm_stage_agent"

    def __init__(
        self,
        *,
        rag_mode: str = "off",
        llm_fn: Callable[[list[dict[str, str]]], LLMCallResult] | None = None,
    ) -> None:
        if rag_mode not in VALID_RAG_MODES:
            raise ValueError(f"Unsupported rag_mode {rag_mode!r}; expected one of {VALID_RAG_MODES}")
        self.rag_mode = rag_mode
        self.llm_fn = llm_fn or call_llm_json

    def max_trials(self, budget: int) -> int:
        return budget

    def build_messages(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
    ) -> list[dict[str, str]]:
        lo_clk, hi_clk = _clock_search_window(profile)
        bounds_spec = {}
        for k in profile.parameters.applicable:
            if k == "clock_period_ns":
                bounds_spec[k] = [lo_clk, hi_clk]
            else:
                lo, hi = profile.parameters.bounds.get(k, (0.0, 1.0))
                bounds_spec[k] = [lo, hi]

        trials_summary = [
            {
                "trial_idx": r.trial_idx,
                "params": r.params,
                "status": r.status,
                "valid": r.valid,
                "setup_wns_ns": r.setup_wns_ns,
                "hold_wns_ns": r.hold_wns_ns,
                "fmax_mhz": r.fmax_mhz,
                "drc_errors": r.drc_errors,
                "drv_violations": r.drv_violations,
                "core_area_um2": r.core_area_um2,
                "power_total_w": r.power_total_w,
                "validity_reasons": list(r.validity_reasons),
            }
            for r in history
        ]

        user_payload: dict[str, Any] = {
            "task": (
                "Maximize valid Fmax (minimize passing clock_period_ns) with setup_wns_ns >= 0, "
                "hold_wns_ns >= 0, drc_errors == 0, and drv_violations == 0."
            ),
            "trial": f"{trial_idx}/{budget}",
            "design_profile": {
                "id": profile.id,
                "platform": profile.platform,
                "design": profile.design,
                "has_floorplan_def": profile.has_floorplan_def,
                "default_clock_period_ns": profile.clock.default_period_ns,
                "applicable_params": list(profile.parameters.applicable),
                "inapplicable_params": list(profile.parameters.inapplicable),
                "defaults": _default_params(profile),
                "bounds": bounds_spec,
            },
            "prior_trials": trials_summary,
        }

        if self.rag_mode in {"curated", "history"}:
            rag_text = _retrieve_curated_rag(profile, history, top_k=2)
            if rag_text:
                user_payload["curated_pd_knowledge"] = rag_text

        if self.rag_mode == "history" and history:
            user_payload["history_rationales"] = [
                {
                    "trial_idx": r.trial_idx,
                    "est_t_min_ns": (
                        round(r.clock_period_ns - r.setup_wns_ns, 4)
                        if r.setup_wns_ns is not None
                        else None
                    ),
                    "rationale": r.rationale,
                }
                for r in history
            ]

        system_msg = (
            "You are an expert VLSI Physical Design engineer optimizing OpenROAD-flow-scripts PPA. "
            "Do not assume textbook heuristics blindly—reason strictly from observed WNS, Fmax, DRC, DRV, "
            "area, and power in prior_trials. Never emit inapplicable parameters. "
            "Respond with a single JSON object of the form: "
            '{"params": {"clock_period_ns": <float>, ...}, "rationale": "<concise 1-sentence reason>"}.'
        )
        return [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": json.dumps(user_payload, indent=2)},
        ]

    def propose(
        self,
        profile: DesignProfile,
        history: list[TrialRecord],
        trial_idx: int,
        budget: int,
        rng: random.Random,
    ) -> Proposal:
        del rng  # LLM proposal is driven by model reasoning, not RNG
        messages = self.build_messages(profile, history, trial_idx, budget)
        res = self.llm_fn(messages)
        parsed = _extract_json_object(res.content)
        raw_params = parsed.get("params") if isinstance(parsed.get("params"), dict) else parsed
        rationale = str(parsed.get("rationale") or f"LLM proposal (trial {trial_idx}/{budget}).")

        merged = _default_params(profile)
        for key in profile.parameters.applicable:
            if key in raw_params and raw_params[key] is not None:
                merged[key] = _clamp_param(profile, key, float(raw_params[key]))

        return Proposal(
            params=merged,
            rationale=rationale,
            llm_calls=1,
            prompt_tokens=res.prompt_tokens,
            completion_tokens=res.completion_tokens,
            total_tokens=res.total_tokens,
            model_id=res.model_id,
            rag_mode=self.rag_mode,
        )
