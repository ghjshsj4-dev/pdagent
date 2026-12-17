"""Deterministic Local & Global Self-Correction engine for pdagent v0.9."""
from pdagent.correction.engine import (
    CorrectionDecision,
    CorrectionEngine,
    FailureClassification,
    OscillationDetector,
    classify_failure,
)

__all__ = [
    "CorrectionDecision",
    "CorrectionEngine",
    "FailureClassification",
    "OscillationDetector",
    "classify_failure",
]
