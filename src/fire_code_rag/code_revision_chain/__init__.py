"""Public facade for GB fire-code revision chain half-open interval resolution and overlap detection."""

from __future__ import annotations

from .acceptance_basis import (
    INTENT_AMBIGUOUS,
    INTENT_NEW,
    INTENT_RETRO,
    AcceptanceBasis,
    AcceptanceDateConflict,
    adjudicate_acceptance_basis,
)
from .contracts import (
    OverlapConflict,
    RevisionFilterRequest,
    RevisionFilterResult,
    RevisionLineageNode,
)
from .service import CodeRevisionChainService
from .supersession import (
    SupersessionChainResult,
    SupersessionStep,
    resolve_supersession_chain,
)

__all__ = [
    "OverlapConflict",
    "RevisionLineageNode",
    "RevisionFilterRequest",
    "RevisionFilterResult",
    "CodeRevisionChainService",
    "AcceptanceBasis",
    "AcceptanceDateConflict",
    "INTENT_RETRO",
    "INTENT_NEW",
    "INTENT_AMBIGUOUS",
    "adjudicate_acceptance_basis",
    "SupersessionChainResult",
    "SupersessionStep",
    "resolve_supersession_chain",
]
