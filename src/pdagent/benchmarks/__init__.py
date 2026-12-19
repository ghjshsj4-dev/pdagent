"""PDAgent 2.0 reproducible 4-way benchmark foundation."""

from pdagent.benchmarks.harness import BenchmarkHarness, LiveORFSEvaluator
from pdagent.benchmarks.profiler import (
    ProcessGroupRSSMonitor,
    ResourceSample,
    measure_callable,
    read_process_group_rss_mb,
)
from pdagent.benchmarks.schema import (
    DEFAULT_DESIGNS,
    DEFAULT_STRATEGIES,
    BenchmarkConfig,
    BenchmarkSuiteReport,
    StrategyReport,
    TrialRecord,
)
from pdagent.benchmarks.strategies import STRATEGY_REGISTRY, get_strategy
from pdagent.benchmarks.surrogate import SurrogateEvaluator

__all__ = [
    "BenchmarkConfig",
    "BenchmarkHarness",
    "BenchmarkSuiteReport",
    "DEFAULT_DESIGNS",
    "DEFAULT_STRATEGIES",
    "LiveORFSEvaluator",
    "ProcessGroupRSSMonitor",
    "ResourceSample",
    "STRATEGY_REGISTRY",
    "StrategyReport",
    "SurrogateEvaluator",
    "TrialRecord",
    "get_strategy",
    "measure_callable",
    "read_process_group_rss_mb",
]
