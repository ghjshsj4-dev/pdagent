"""Experiment provenance manifests and multi-objective verification for pdagent."""

from pdagent.verification.manifest import (
    VALID_FIDELITIES,
    ExperimentManifest,
    create_manifest,
    get_lineage,
    load_manifest,
    save_manifest,
    sha256_file,
    sha256_json,
    verify_manifest,
)
from pdagent.verification.objectives import (
    DEFAULT_OBJECTIVES,
    GateResult,
    ParetoReport,
    compute_pareto_frontier,
    evaluate_hard_gates,
)

__all__ = [
    "DEFAULT_OBJECTIVES",
    "ExperimentManifest",
    "GateResult",
    "ParetoReport",
    "VALID_FIDELITIES",
    "compute_pareto_frontier",
    "create_manifest",
    "evaluate_hard_gates",
    "get_lineage",
    "load_manifest",
    "save_manifest",
    "sha256_file",
    "sha256_json",
    "verify_manifest",
]
