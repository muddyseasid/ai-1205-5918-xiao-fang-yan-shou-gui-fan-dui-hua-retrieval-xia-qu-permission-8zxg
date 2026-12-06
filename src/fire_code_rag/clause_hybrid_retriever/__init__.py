"""Public facade for pre-pruned hybrid fire-code retrieval, stable softmax, and OOD gating."""

from __future__ import annotations

from .contracts import (
    CalibrationReport,
    RetrievalCandidate,
    RetrievalEvalMetrics,
    RetrievalRequest,
    RetrievalResult,
)
from .service import ClauseHybridRetrieverService

__all__ = [
    "RetrievalCandidate",
    "RetrievalRequest",
    "RetrievalResult",
    "CalibrationReport",
    "RetrievalEvalMetrics",
    "ClauseHybridRetrieverService",
]
