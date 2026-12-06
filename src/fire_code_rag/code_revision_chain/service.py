"""Service facade for half-open revision window evaluation and overlap detection."""

from __future__ import annotations

from typing import Any

from ..core import ConfigHashMismatchError, FireWalStore
from .contracts import OverlapConflict, RevisionFilterRequest, RevisionFilterResult
from .revision_timeline import (
    ConfigBoundTimelineCache,
    detect_overlap_conflicts,
    resolve_active_revisions,
)


class CodeRevisionChainService:
    """Resolves active fire-code clauses at query_time and invalidates on corpus config_hash updates."""

    def __init__(self, store: FireWalStore | None = None) -> None:
        self.store = store
        self._cache = ConfigBoundTimelineCache()

    def on_corpus_config_updated(self, new_revision: int, new_config_hash: str) -> None:
        """Broadcast hook invoked on corpus change to drop stale timeline cache."""
        _ = new_revision
        if self._cache.cached_config_hash != new_config_hash:
            self._cache.invalidate()

    @property
    def cache_invalidations(self) -> int:
        return self._cache.invalidations

    @property
    def cached_config_hash(self) -> str:
        return self._cache.cached_config_hash

    def filter_effective(self, request: RevisionFilterRequest) -> RevisionFilterResult:
        """Filter candidate clauses to active versions in [eff_from, eff_to) at query_time."""
        request.validate()
        if request.clauses is not None:
            active_hash = request.expected_config_hash or "inline-clauses"
            clauses = request.clauses
        elif self.store is not None:
            meta = self.store.get_meta()
            active_hash = meta["config_hash"]
            if request.expected_config_hash and request.expected_config_hash != active_hash:
                raise ConfigHashMismatchError(request.expected_config_hash, active_hash)
            if not self._cache.is_valid_for(active_hash):
                self._cache.refresh(active_hash, self.store.load_all_clauses())
            clauses = self._cache.cached_clauses
        else:
            active_hash = request.expected_config_hash or ""
            clauses = ()

        return resolve_active_revisions(
            clauses=clauses,
            query_time=request.query_time,
            active_config_hash=active_hash,
            expected_config_hash=request.expected_config_hash,
            strict_overlap=request.strict_overlap,
            allowed_clause_ids=request.allowed_clause_ids,
        )

    def check_overlaps(self, clauses: list[dict[str, Any]]) -> list[OverlapConflict]:
        """Inspect a candidate clause list for overlapping half-open validity intervals."""
        return detect_overlap_conflicts(clauses)
