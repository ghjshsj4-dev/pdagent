"""Typed benchmark contracts and report serializers for PDAgent 2.0."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

DEFAULT_STRATEGIES: tuple[str, ...] = (
    "default_orfs",
    "seeded_autotuner",
    "no_llm_optimizer",
    "stage_aware_agent",
)

DEFAULT_DESIGNS: tuple[str, ...] = (
    "gcd_nangate45",
    "aes_nangate45",
    "gcd_sky130hd",
)

VALID_RAG_MODES: tuple[str, ...] = ("off", "curated", "history")


@dataclass(frozen=True)
class BenchmarkConfig:
    designs: tuple[str, ...] = DEFAULT_DESIGNS
    strategies: tuple[str, ...] = DEFAULT_STRATEGIES
    budget: int = 5
    seed: int = 42
    mode: str = "surrogate"  # "surrogate" | "live_orfs"
    memory_limit_mb: float = 6144.0  # Safe headroom inside 8 GB Codespaces
    timeout_s: int = 600
    num_cores: int = 2
    output_dir: str | None = None
    rag_mode: str = "off"  # "off" | "curated" | "history"

    def validate(self) -> None:
        if self.mode not in {"surrogate", "live_orfs"}:
            raise ValueError(f"Unsupported benchmark mode: {self.mode!r}")
        if self.rag_mode not in VALID_RAG_MODES:
            raise ValueError(f"Unsupported rag_mode: {self.rag_mode!r}; expected {VALID_RAG_MODES}")
        if self.budget < 1:
            raise ValueError(f"budget must be >= 1, got {self.budget}")
        if self.memory_limit_mb <= 0:
            raise ValueError(f"memory_limit_mb must be > 0, got {self.memory_limit_mb}")
        if not self.designs:
            raise ValueError("designs must be non-empty")
        if not self.strategies:
            raise ValueError("strategies must be non-empty")


@dataclass(frozen=True)
class TrialRecord:
    trial_idx: int
    run_id: str
    strategy: str
    design_id: str
    params: dict[str, Any]
    status: str  # "ok" | "failed" | "timeout" | "policy_rejected"
    valid: bool
    validity_reasons: tuple[str, ...]
    clock_period_ns: float
    setup_wns_ns: float | None
    hold_wns_ns: float | None
    drc_errors: int | None
    drv_violations: int | None
    fmax_mhz: float | None
    core_area_um2: float | None
    power_total_w: float | None
    duration_s: float
    peak_rss_mb: float
    reused_upstream: bool = False
    fidelity: str = "detailed_route"
    rationale: str = ""
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model_id: str | None = None
    rag_mode: str = "off"
    rag_hits: tuple[str, ...] = ()
    skill_specs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class StrategyReport:
    strategy: str
    design_id: str
    platform: str
    design: str
    seed: int
    budget: int
    total_trials: int
    valid_trials: int
    policy_rejections: int
    valid_rate: float
    best_run_id: str | None
    best_passing_period_ns: float | None
    best_fmax_mhz: float | None
    best_area_um2: float | None
    best_power_w: float | None
    total_duration_s: float
    max_peak_rss_mb: float
    memory_budget_ok: bool
    trials: tuple[TrialRecord, ...] = field(default_factory=tuple)
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model_id: str | None = None
    rag_mode: str = "off"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BenchmarkSuiteReport:
    suite_id: str
    created_at_utc: str
    mode: str
    seed: int
    budget: int
    memory_limit_mb: float
    designs: tuple[str, ...]
    strategies: tuple[str, ...]
    results: dict[str, dict[str, StrategyReport]]
    rag_mode: str = "off"

    @staticmethod
    def new_suite_id(mode: str, seed: int) -> str:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"bench_{mode}_s{seed}_{ts}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "suite_id": self.suite_id,
            "created_at_utc": self.created_at_utc,
            "mode": self.mode,
            "seed": self.seed,
            "budget": self.budget,
            "memory_limit_mb": self.memory_limit_mb,
            "designs": list(self.designs),
            "strategies": list(self.strategies),
            "rag_mode": self.rag_mode,
            "results": {
                did: {strat: rep.to_dict() for strat, rep in strat_map.items()}
                for did, strat_map in self.results.items()
            },
        }

    def to_markdown(self) -> str:
        lines = [
            f"# PDAgent Benchmark Report (`{self.suite_id}`)",
            "",
            f"- **Mode**: `{self.mode}` | **Seed**: `{self.seed}` | **Budget**: `{self.budget}` trials | **RAG Mode**: `{self.rag_mode}` | **Memory Limit**: `{self.memory_limit_mb:.0f} MB`",
            f"- **Generated (UTC)**: `{self.created_at_utc}`",
            "",
            "| Design | Strategy | Valid / Total | Best Fmax (MHz) | Best Period (ns) | Area (um^2) | Power (mW) | Peak RSS (MB) | Mem OK | Time (s) | LLM Calls | Tokens | Model |",
            "|---|---|---:|---:|---:|---:|---:|---:|:---:|---:|---:|---:|---|",
        ]
        for did in self.designs:
            strat_map = self.results.get(did, {})
            for strat in self.strategies:
                rep = strat_map.get(strat)
                if rep is None:
                    continue
                fmax_s = f"{rep.best_fmax_mhz:.2f}" if rep.best_fmax_mhz is not None else "—"
                per_s = f"{rep.best_passing_period_ns:.4f}" if rep.best_passing_period_ns is not None else "—"
                area_s = f"{rep.best_area_um2:.1f}" if rep.best_area_um2 is not None else "—"
                pwr_s = f"{rep.best_power_w * 1000.0:.3f}" if rep.best_power_w is not None else "—"
                mem_s = "PASS" if rep.memory_budget_ok else "EXCEEDED"
                lines.append(
                    f"| `{did}` | `{strat}` | {rep.valid_trials}/{rep.total_trials} | "
                    f"{fmax_s} | {per_s} | {area_s} | {pwr_s} | "
                    f"{rep.max_peak_rss_mb:.1f} | {mem_s} | {rep.total_duration_s:.2f} | "
                    f"{rep.llm_calls} | {rep.total_tokens} | {rep.model_id or '—'} |"
                )
        lines.append("")
        return "\n".join(lines)

    def write(self, out_dir: Path) -> tuple[Path, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        json_path = out_dir / "benchmark_report.json"
        md_path = out_dir / "benchmark_report.md"
        json_path.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        md_path.write_text(self.to_markdown(), encoding="utf-8")
        return json_path, md_path
