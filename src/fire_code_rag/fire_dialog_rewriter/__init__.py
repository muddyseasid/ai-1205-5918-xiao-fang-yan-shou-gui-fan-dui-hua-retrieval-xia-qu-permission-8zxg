"""Public facade for multi-turn fire inspection dialog rewriting and UTF-8 offset alignment."""

from __future__ import annotations

from .contracts import (
    DialogRewriteRequest,
    DialogRewriteResult,
    DialogTurnContext,
    EntitySpan,
    NormalizedOffsetMap,
)
from .service import FireDialogRewriterService

__all__ = [
    "DialogTurnContext",
    "EntitySpan",
    "NormalizedOffsetMap",
    "DialogRewriteRequest",
    "DialogRewriteResult",
    "FireDialogRewriterService",
]
