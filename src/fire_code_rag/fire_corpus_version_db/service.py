"""Service facade for optimistic corpus mutations and downstream config_hash broadcasting."""

from __future__ import annotations

from ..code_revision_chain.service import CodeRevisionChainService
from ..core import FireWalStore
from ..district_acl_pruner.service import DistrictAclPrunerService
from ..fire_rag_transcript.service import FireRagTranscriptService
from .contracts import (
    CorpusMutationResult,
    ReviseClauseRequest,
    RevokeClauseRequest,
    RollbackVersionRequest,
)
from .corpus_wal_db import apply_revise_tx, apply_revoke_tx, apply_rollback_tx


class FireCorpusVersionDbService:
    """Manages SQLite WAL corpus revisions and broadcasts config_hash updates."""

    def __init__(
        self,
        store: FireWalStore,
        acl_pruner: DistrictAclPrunerService | None = None,
        revision_chain: CodeRevisionChainService | None = None,
        transcript_service: FireRagTranscriptService | None = None,
    ) -> None:
        self.store = store
        self.acl_pruner = acl_pruner
        self.revision_chain = revision_chain if revision_chain is not None else CodeRevisionChainService(store)
        self.transcript_service = transcript_service

    def _broadcast_config_hash(self, new_revision: int, new_config_hash: str) -> tuple[str, ...]:
        """Notify downstream ACL, revision timeline, and transcript services of config_hash change."""
        notified: list[str] = []
        if self.acl_pruner is not None:
            self.acl_pruner.on_corpus_config_updated(new_revision, new_config_hash)
            notified.append("district_acl_pruner")
        if self.revision_chain is not None:
            self.revision_chain.on_corpus_config_updated(new_revision, new_config_hash)
            notified.append("code_revision_chain")
        if self.transcript_service is not None:
            self.transcript_service.on_corpus_config_updated(new_revision, new_config_hash)
            notified.append("fire_rag_transcript")
        return tuple(notified)

    def revise_clause(self, request: ReviseClauseRequest) -> CorpusMutationResult:
        """Publish a clause revision with optimistic locking and broadcast new config_hash."""
        request.validate()
        from_rev, to_rev, prev_hash, new_hash = apply_revise_tx(
            store=self.store,
            request=request,
            overlap_checker=self.revision_chain.check_overlaps,
        )
        notified = self._broadcast_config_hash(to_rev, new_hash)
        return CorpusMutationResult(
            action="REVISE",
            from_revision=from_rev,
            to_revision=to_rev,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            affected_clause_id=request.new_clause_id,
            notified_modules=notified,
            reason_code="OK",
        )

    def revoke_clause(self, request: RevokeClauseRequest) -> CorpusMutationResult:
        """Revoke an active clause with optimistic locking and broadcast new config_hash."""
        request.validate()
        from_rev, to_rev, prev_hash, new_hash = apply_revoke_tx(store=self.store, request=request)
        notified = self._broadcast_config_hash(to_rev, new_hash)
        return CorpusMutationResult(
            action="REVOKE",
            from_revision=from_rev,
            to_revision=to_rev,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            affected_clause_id=request.clause_id,
            notified_modules=notified,
            reason_code="OK",
        )

    def rollback_version(self, request: RollbackVersionRequest) -> CorpusMutationResult:
        """Rollback corpus to a historical revision snapshot and broadcast new config_hash."""
        request.validate()
        from_rev, to_rev, prev_hash, new_hash = apply_rollback_tx(store=self.store, request=request)
        notified = self._broadcast_config_hash(to_rev, new_hash)
        return CorpusMutationResult(
            action="ROLLBACK",
            from_revision=from_rev,
            to_revision=to_rev,
            previous_config_hash=prev_hash,
            new_config_hash=new_hash,
            affected_clause_id=f"rev:{request.target_revision}",
            notified_modules=notified,
            reason_code="OK",
        )
