"""Public facade for GB fire-code revision chain half-open interval resolution and overlap detection."""

from __future__ import annotations

from .contracts import (
    OverlapConflict,
    RevisionFilterRequest,
    RevisionFilterResult,
    RevisionLineageNode,
)
from .service import CodeRevisionChainService

__all__ = [
    "OverlapConflict",
    "RevisionLineageNode",
    "RevisionFilterRequest",
    "RevisionFilterResult",
    "CodeRevisionChainService",
]
