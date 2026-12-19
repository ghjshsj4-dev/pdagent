"""Three-way RAG ablation harness: No RAG vs Curated RAG vs RAG + Stage Context."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any

from pdagent.agents.stage_agent import StageAgent
from pdagent.benchmarks.schema import DEFAULT_DESIGNS
from pdagent.benchmarks.surrogate import SurrogateEvaluator
from pdagent.contracts.core import StageName
from pdagent.design.registry import get_registry
from pdagent.orchestrator.judge import JudgeOrchestrator
from pdagent.rag import DEFAULT_KNOWLEDGE_DIR, KnowledgeIndex

RAG_ABLATION_MODES: tuple[str, ...] = (
    "no_rag",
    "curated_rag",
    "rag_plus_stage_context",
)


@dataclass(frozen=True)
class RagAblationRow:
    design_id: str
    rag_mode: str
    budget: int
    valid_steps: int
    executed_steps: int
    valid_rate: float
    best_fmax_mhz: float | None
    best_period_ns: float | None
    branch_count: int
    rollbacks: int
    avg_docs_retrieved: float
    avg_context_chars: float
    unique_docs_cited: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RagAblationReport:
    seed: int
    budget: int
    designs: tuple[str, ...]
    modes: tuple[str, ...]
    rows: tuple[RagAblationRow, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "budget": self.budget,
            "designs": list(self.designs),
            "modes": list(self.modes),
            "rows": [r.to_dict() for r in self.rows],
        }

    def to_markdown(self) -> str:
        lines = [
            f"# PDAgent 3-Way RAG Ablation Report (seed={self.seed}, budget={self.budget})",
            "",
            "| Design | RAG Mode | Valid / Exec | Best Fmax (MHz) | Branches | Rollbacks | Avg Docs | Avg Context Chars |",
            "|---|---|---:|---:|---:|---:|---:|---:|",
        ]
        for r in self.rows:
            fmax_s = f"{r.best_fmax_mhz:.2f}" if r.best_fmax_mhz is not None else "—"
            lines.append(
                f"| `{r.design_id}` | `{r.rag_mode}` | {r.valid_steps}/{r.executed_steps} | "
                f"{fmax_s} | {r.branch_count} | {r.rollbacks} | "
                f"{r.avg_docs_retrieved:.2f} | {r.avg_context_chars:.0f} |"
            )
        lines.append("")
        return "\n".join(lines)

    def write(self, out_dir: Path) -> tuple[Path, Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        j = out_dir / "rag_ablation_report.json"
        m = out_dir / "rag_ablation_report.md"
        j.write_text(json.dumps(self.to_dict(), indent=2) + "\n", encoding="utf-8")
        m.write_text(self.to_markdown(), encoding="utf-8")
        return j, m


def run_rag_ablation(
    *,
    designs: tuple[str, ...] = DEFAULT_DESIGNS,
    modes: tuple[str, ...] = RAG_ABLATION_MODES,
    budget: int = 5,
    seed: int = 42,
    knowledge_dir: Path = DEFAULT_KNOWLEDGE_DIR,
    output_dir: Path | None = None,
) -> RagAblationReport:
    """Run reproducible 3-way RAG ablation across designs under identical seed & budget."""
    reg = get_registry()
    index = KnowledgeIndex(knowledge_dir=knowledge_dir, use_chroma=False)
    rows: list[RagAblationRow] = []

    for did in designs:
        profile = reg.get(did)
        for mode in modes:
            agent = StageAgent(
                stage=StageName.FINISH,
                profile=profile,
                rag_mode=mode,
                knowledge_index=index,
            )
            orch = JudgeOrchestrator(
                profile=profile,
                agent=agent,
                evaluator=SurrogateEvaluator(seed=seed),
                seed=seed,
            )
            summary = orch.run(budget=budget)
            nodes = summary.tree.nodes()
            traces = [n.retrieval for n in nodes if n.retrieval is not None]
            avg_docs = round(sum(len(t.doc_ids) for t in traces) / len(traces), 2) if traces else 0.0
            avg_chars = round(sum(t.context_chars for t in traces) / len(traces), 1) if traces else 0.0
            unique_docs = tuple(sorted({doc for t in traces for doc in t.doc_ids}))
            rows.append(
                RagAblationRow(
                    design_id=did,
                    rag_mode=mode,
                    budget=budget,
                    valid_steps=summary.valid_steps,
                    executed_steps=summary.executed_steps,
                    valid_rate=round(summary.valid_steps / summary.executed_steps, 4)
                    if summary.executed_steps
                    else 0.0,
                    best_fmax_mhz=summary.best_fmax_mhz,
                    best_period_ns=summary.best_period_ns,
                    branch_count=summary.branch_count,
                    rollbacks=summary.rollbacks,
                    avg_docs_retrieved=avg_docs,
                    avg_context_chars=avg_chars,
                    unique_docs_cited=unique_docs,
                )
            )

    report = RagAblationReport(
        seed=seed,
        budget=budget,
        designs=tuple(designs),
        modes=tuple(modes),
        rows=tuple(rows),
    )
    if output_dir is not None:
        report.write(Path(output_dir))
    return report
