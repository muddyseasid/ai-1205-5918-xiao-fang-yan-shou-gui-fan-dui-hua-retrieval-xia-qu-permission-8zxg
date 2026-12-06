"""Service facade for pre-retrieval jurisdiction ACL pruning and config_hash cache control."""

from __future__ import annotations

from typing import Any

from ..core import ConfigHashMismatchError, FireWalStore
from .acl_prefilter import ConfigBoundAclCache, run_pre_retrieval_prune
from .contracts import AclPruneRequest, AclPruneResult


class DistrictAclPrunerService:
    """Enforces brigade/battalion/clearance ACL before retrieval and invalidates on config_hash change."""

    def __init__(self, store: FireWalStore | None = None, policies: dict[str, Any] | None = None) -> None:
        self.store = store
        self._explicit_policies = policies
        self._cache = ConfigBoundAclCache()

    def _load_policies(self) -> dict[str, Any]:
        if self._explicit_policies is not None:
            return self._explicit_policies
        if self.store is not None:
            return self.store.load_acl_policies()
        return {
            "clearance_levels": ["NONE", "PUBLIC_CODE", "LOCAL_DETAIL", "CLASSIFIED_SITE"],
            "roles": {
                "SENIOR_INSPECTOR": {"max_clearance": "CLASSIFIED_SITE", "allow_cross_battalion": True},
                "FIELD_INSPECTOR": {"max_clearance": "LOCAL_DETAIL", "allow_cross_battalion": False},
                "TRAINEE": {"max_clearance": "PUBLIC_CODE", "allow_cross_battalion": False},
                "GUEST_AUDITOR": {"max_clearance": "NONE", "allow_cross_battalion": False},
            },
        }

    def on_corpus_config_updated(self, new_revision: int, new_config_hash: str) -> None:
        """Broadcast hook invoked when corpus version changes; invalidates stale ACL cache."""
        _ = new_revision
        if self._cache.cached_config_hash != new_config_hash:
            self._cache.invalidate()

    @property
    def cache_invalidations(self) -> int:
        return self._cache.invalidations

    @property
    def cached_config_hash(self) -> str:
        return self._cache.cached_config_hash

    def prune(self, request: AclPruneRequest) -> AclPruneResult:
        """Prune corpus clauses prior to retrieval, enforcing active config_hash parity."""
        request.validate()
        policies = self._load_policies()

        if request.clauses is not None:
            active_hash = request.expected_config_hash or "inline-clauses"
            clauses = request.clauses
        elif self.store is not None:
            meta = self.store.get_meta()
            active_hash = meta["config_hash"]
            if request.expected_config_hash and request.expected_config_hash != active_hash:
                raise ConfigHashMismatchError(request.expected_config_hash, active_hash)
            if not self._cache.is_valid_for(active_hash):
                loaded = self.store.load_all_clauses()
                self._cache.refresh(active_hash, loaded)
            clauses = self._cache.cached_clauses
        else:
            active_hash = request.expected_config_hash or ""
            clauses = ()

        return run_pre_retrieval_prune(
            principal=request.principal,
            clauses=clauses,
            policies=policies,
            active_config_hash=active_hash,
            expected_config_hash=request.expected_config_hash,
        )
