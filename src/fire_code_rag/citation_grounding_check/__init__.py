"""Public facade for sentence-level citation span grounding and zero-revoked-clause auditing."""

from __future__ import annotations

from .contracts import (
    GroundingAuditRequest,
    GroundingAuditResult,
    MemoSentence,
    SentenceAuditDetail,
)
from .service import CitationGroundingCheckService

__all__ = [
    "MemoSentence",
    "SentenceAuditDetail",
    "GroundingAuditRequest",
    "GroundingAuditResult",
    "CitationGroundingCheckService",
]
