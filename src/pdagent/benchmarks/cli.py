"""CLI entrypoint for running PDAgent 4-way benchmark suites."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Sequence

from pdagent.benchmarks.harness import BenchmarkHarness
from pdagent.benchmarks.schema import (
    DEFAULT_DESIGNS,
    DEFAULT_STRATEGIES,
    BenchmarkConfig,
)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="pdagent-bench",
        description="Run reproducible 4-way PDAgent benchmarks (surrogate or live ORFS).",
    )
    p.add_argument(
        "--designs",
        nargs="+",
        default=list(DEFAULT_DESIGNS),
        help="Design profile IDs (default: gcd_nangate45 aes_nangate45 gcd_sky130hd).",
    )
    p.add_argument(
        "--strategies",
        nargs="+",
        default=list(DEFAULT_STRATEGIES),
        help="Strategies to compare (default: all 4).",
    )
    p.add_argument("--budget", type=int, default=5, help="Trial budget per strategy (default: 5).")
    p.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42).")
    p.add_argument(
        "--mode",
        choices=["surrogate", "live_orfs"],
        default="surrogate",
        help="Evaluation backend (default: surrogate).",
    )
    p.add_argument(
        "--memory-limit-mb",
        type=float,
        default=6144.0,
        help="Peak RSS qualification limit in MB (default: 6144).",
    )
    p.add_argument("--timeout-s", type=int, default=600, help="Per-run timeout in seconds.")
    p.add_argument("--num-cores", type=int, default=2, help="ORFS NUM_CORES (default: 2).")
    p.add_argument(
        "--rag-mode",
        choices=["off", "curated", "history"],
        default="off",
        help="RAG context mode for llm_stage_agent (default: off).",
    )
    p.add_argument(
        "--out",
        type=str,
        default="state/benchmarks/latest",
        help="Output directory for benchmark_report.json and benchmark_report.md.",
    )
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = BenchmarkConfig(
        designs=tuple(args.designs),
        strategies=tuple(args.strategies),
        budget=args.budget,
        seed=args.seed,
        mode=args.mode,
        memory_limit_mb=args.memory_limit_mb,
        timeout_s=args.timeout_s,
        num_cores=args.num_cores,
        output_dir=args.out,
        rag_mode=args.rag_mode,
    )
    report = BenchmarkHarness(cfg).run()
    print(report.to_markdown())
    if args.out:
        out = Path(args.out)
        print(f"Wrote {out / 'benchmark_report.json'} and {out / 'benchmark_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
