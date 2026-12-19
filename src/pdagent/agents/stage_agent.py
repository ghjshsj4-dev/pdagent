"""Reusable StageAgent contract parameterized by StageSkillSpec, DesignProfile, and RAG mode."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import random
from typing import Any, Callable

from pdagent.contracts.core import ExperimentProposal, ProposalSource, StageName
from pdagent.design.profile import DesignProfile
from pdagent.rag import KnowledgeIndex
from pdagent.skills.stage_spec import StageSkillSpec, get_stage_skill_spec

VALID_RAG_MODES: frozenset[str] = frozenset({
    "no_rag",
    "curated_rag",
    "rag_plus_stage_context",
})


@dataclass(frozen=True)
class StageContext:
    design_id: str
    stage: StageName
    active_params: dict[str, Any] = field(default_factory=dict)
    setup_wns_ns: float | None = None
    hold_wns_ns: float | None = None
    drc_errors: int | None = None
    drv_violations: int | None = None
    utilization: float | None = None
    failure_code: str | None = None
    parent_checkpoint_id: str | None = None
    best_valid_period_ns: float | None = None
    best_valid_params: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["stage"] = self.stage.value
        return d


@dataclass(frozen=True)
class RetrievalTrace:
    rag_mode: str
    query: str
    doc_ids: tuple[str, ...]
    context_chars: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _clamp_param(profile: DesignProfile, key: str, value: float) -> Any:
    lo, hi = profile.parameters.bounds.get(key, (value, value))
    clamped = min(max(value, lo), hi)
    if key in {"CORE_UTILIZATION", "ABC_AREA", "TNS_END_PERCENT"}:
        return int(round(clamped))
    return round(clamped, 4)


def _default_params(profile: DesignProfile) -> dict[str, Any]:
    params: dict[str, Any] = {"clock_period_ns": round(float(profile.clock.default_period_ns), 4)}
    for key in profile.parameters.applicable:
        if key == "clock_period_ns":
            continue
        if key in profile.parameters.defaults:
            params[key] = profile.parameters.defaults[key]
    return params


def build_rag_context(
    spec: StageSkillSpec,
    profile: DesignProfile,
    ctx: StageContext,
    *,
    rag_mode: str,
    knowledge_index: KnowledgeIndex | None,
    top_k: int = 2,
) -> tuple[str, RetrievalTrace]:
    """Build deterministic retrieval context according to one of the 3 locked RAG modes."""
    if rag_mode not in VALID_RAG_MODES:
        raise ValueError(f"Unsupported rag_mode={rag_mode!r}. Expected one of {sorted(VALID_RAG_MODES)}")

    if rag_mode == "no_rag" or knowledge_index is None:
        return "", RetrievalTrace(rag_mode=rag_mode, query="", doc_ids=(), context_chars=0)

    if rag_mode == "curated_rag":
        query = f"{spec.stage} setup timing slack area utilization"
    else:
        # rag_plus_stage_context: enrich query with concrete structured stage telemetry
        parts = [spec.stage, profile.platform]
        if ctx.failure_code:
            parts.append(ctx.failure_code)
        if ctx.setup_wns_ns is not None and ctx.setup_wns_ns < 0.0:
            parts.extend(["setup", "slack", "abc", "delay", "tns"])
        if ctx.drc_errors is not None and ctx.drc_errors > 0:
            parts.extend(["congestion", "drc", "density", "routing"])
        if ctx.drv_violations is not None and ctx.drv_violations > 0:
            parts.extend(["slew", "cap", "drv", "density"])
        if profile.has_floorplan_def:
            parts.append("floorplan")
        else:
            parts.append("utilization")
        query = " ".join(parts)

    docs = knowledge_index.retrieve(query, top_k=top_k, log_event=False)
    doc_ids = tuple(str(d["doc_id"]) for d in docs)
    text = "\n\n".join(f"[{d['doc_id']}]\n{d['text']}" for d in docs)
    return text, RetrievalTrace(
        rag_mode=rag_mode,
        query=query,
        doc_ids=doc_ids,
        context_chars=len(text),
    )


class StageAgent:
    """Reusable stage-aware agent backed by deterministic StageSkillSpec + optional RAG/LLM."""

    def __init__(
        self,
        stage: StageName | str,
        profile: DesignProfile,
        *,
        rag_mode: str = "no_rag",
        knowledge_index: KnowledgeIndex | None = None,
        llm_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> None:
        if rag_mode not in VALID_RAG_MODES:
            raise ValueError(f"Unsupported rag_mode={rag_mode!r}")
        self.stage = StageName(stage) if isinstance(stage, str) else stage
        self.profile = profile
        self.spec = get_stage_skill_spec(self.stage.value)
        self.rag_mode = rag_mode
        self.knowledge_index = knowledge_index
        self.llm_fn = llm_fn

    def propose(
        self,
        ctx: StageContext,
        *,
        proposal_id: str,
        step_idx: int = 1,
        seen_clocks: set[float] | None = None,
        rng: random.Random | None = None,
    ) -> tuple[ExperimentProposal, RetrievalTrace]:
        rag_text, trace = build_rag_context(
            self.spec,
            self.profile,
            ctx,
            rag_mode=self.rag_mode,
            knowledge_index=self.knowledge_index,
        )

        # Optional custom LLM hook (validated through DesignProfile before returning).
        if self.llm_fn is not None:
            payload = {
                "stage": self.stage.value,
                "skill_spec": self.spec.to_dict(),
                "applicable_knobs": list(self.spec.applicable_knobs(self.profile)),
                "context": ctx.to_dict(),
                "rag_context": rag_text,
            }
            llm_out = self.llm_fn(payload)
            raw_params = dict(llm_out.get("params") or {})
            validated = self.profile.validate_params(raw_params)
            prop = ExperimentProposal(
                proposal_id=proposal_id,
                design_id=self.profile.id,
                stage=self.stage,
                params=validated,
                source=ProposalSource.STAGE_AGENT,
                rationale=str(llm_out.get("rationale", "LLM stage-agent proposal")),
                parent_checkpoint_id=ctx.parent_checkpoint_id,
            )
            return prop, trace

        # Deterministic stage-aware policy grounded in StageSkillSpec + DesignProfile + RAG signals
        params = dict(ctx.best_valid_params or ctx.active_params or _default_params(self.profile))
        applicable = set(self.profile.parameters.applicable)
        seen = seen_clocks or set()

        lo_b, hi_b = self.profile.parameters.bounds.get("clock_period_ns", (0.10, 10.0))
        default_p = self.profile.clock.default_period_ns
        lo_win = max(lo_b, round(default_p * 0.85, 4))
        hi_win = min(hi_b, round(max(default_p * 2.8, default_p + 0.45), 4))

        # Step 1: initial probe using delay-oriented synthesis if applicable.
        if step_idx == 1 and ctx.setup_wns_ns is None:
            if "ABC_AREA" in applicable:
                params["ABC_AREA"] = 0
            if "TNS_END_PERCENT" in applicable:
                params["TNS_END_PERCENT"] = 100
            probe_clk = round(lo_win + 0.55 * (hi_win - lo_win), 4)
            params["clock_period_ns"] = _clamp_param(self.profile, "clock_period_ns", probe_clk)
            rationale = f"[{self.stage.value}] Step 1 delay-mode probe (rag={self.rag_mode})."
        elif (ctx.drc_errors or 0) > 0 or (ctx.drv_violations or 0) > 0:
            # Congestion / DRC / DRV remediation respecting profile guards
            if "PLACE_DENSITY_LB_ADDON" in applicable:
                cur_d = float(params.get("PLACE_DENSITY_LB_ADDON", 0.20))
                params["PLACE_DENSITY_LB_ADDON"] = _clamp_param(
                    self.profile, "PLACE_DENSITY_LB_ADDON", cur_d - 0.05
                )
            if "CORE_UTILIZATION" in applicable:
                cur_u = float(params.get("CORE_UTILIZATION", 50))
                params["CORE_UTILIZATION"] = _clamp_param(
                    self.profile, "CORE_UTILIZATION", cur_u - 8
                )
            if ctx.setup_wns_ns is not None:
                cur_clk = float(params.get("clock_period_ns", default_p))
                est_t = cur_clk - ctx.setup_wns_ns
                params["clock_period_ns"] = _clamp_param(self.profile, "clock_period_ns", est_t + 0.015)
            rationale = f"[{self.stage.value}] Remediating DRC/DRV by relaxing applicable congestion knobs."
        else:
            if "ABC_AREA" in applicable:
                params["ABC_AREA"] = 0
            cur_clk = float(params.get("clock_period_ns", default_p))
            est_t = round(cur_clk - ctx.setup_wns_ns, 4) if ctx.setup_wns_ns is not None else cur_clk

            # Tune stage-appropriate physical knob on early steps
            if step_idx == 2:
                if "CORE_UTILIZATION" in applicable:
                    params["CORE_UTILIZATION"] = _clamp_param(self.profile, "CORE_UTILIZATION", 46)
                elif "PLACE_DENSITY_LB_ADDON" in applicable:
                    params["PLACE_DENSITY_LB_ADDON"] = _clamp_param(
                        self.profile, "PLACE_DENSITY_LB_ADDON", 0.18
                    )
                margin = max(0.0025, round(est_t * 0.006, 4))
                target = round(est_t + margin, 4)
            elif step_idx == 3 and "PLACE_DENSITY_LB_ADDON" in applicable:
                # RAG + stage context encourages density sweet-spot tuning when congestion-free
                target_d = 0.20 if self.rag_mode == "rag_plus_stage_context" else 0.22
                params["PLACE_DENSITY_LB_ADDON"] = _clamp_param(
                    self.profile, "PLACE_DENSITY_LB_ADDON", target_d
                )
                margin = max(0.002, round(est_t * 0.004, 4))
                target = round(est_t + margin, 4)
            elif ctx.best_valid_period_ns is not None:
                best_est = est_t if ctx.setup_wns_ns is not None else ctx.best_valid_period_ns
                target = round(best_est + max(0.0015, (ctx.best_valid_period_ns - best_est) * 0.25), 4)
                if target >= ctx.best_valid_period_ns or target in seen:
                    target = round(ctx.best_valid_period_ns - 0.003, 4)
            else:
                target = round(est_t + max(0.004, est_t * 0.012), 4)
                while target in seen:
                    target = round(target + 0.004, 4)

            params["clock_period_ns"] = _clamp_param(self.profile, "clock_period_ns", target)
            rationale = (
                f"[{self.stage.value}] Step {step_idx} slack-guided targeting "
                f"clk={params['clock_period_ns']}ns (rag={self.rag_mode}, docs={len(trace.doc_ids)})."
            )

        validated = self.profile.validate_params(params)
        expected_fmax = round(1000.0 / float(validated["clock_period_ns"]), 2)
        prop = ExperimentProposal(
            proposal_id=proposal_id,
            design_id=self.profile.id,
            stage=self.stage,
            params=validated,
            source=ProposalSource.STAGE_AGENT,
            rationale=rationale,
            parent_checkpoint_id=ctx.parent_checkpoint_id,
            expected_fmax_mhz=expected_fmax,
        )
        return prop, trace
