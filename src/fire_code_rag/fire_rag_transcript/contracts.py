"""Typed contracts for fire-inspection RAG verification transcripts and atomic export."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..citation_grounding_check.contracts import GroundingAuditResult
from ..clause_hybrid_retriever.contracts import RetrievalResult
from ..code_revision_chain.contracts import RevisionFilterResult
from ..district_acl_pruner.contracts import AclPruneResult
from ..fire_dialog_rewriter.contracts import DialogRewriteResult


@dataclass(frozen=True)
class TranscriptAssembleRequest:
    """Complete pipeline stage outputs to assemble into an immutable audit transcript."""

    transcript_id: str
    query_time: str
    corpus_revision: int
    active_config_hash: str
    rewrite_result: DialogRewriteResult
    acl_result: AclPruneResult
    revision_result: RevisionFilterResult
    retrieval_result: RetrievalResult
    grounding_result: GroundingAuditResult
    acceptance_basis: Any = None
    review_time: str = ""
    supersession_chains: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def validate(self) -> None:
        if not self.transcript_id.strip():
            raise ValueError("transcript_id must be non-empty")
        if self.corpus_revision < 0:
            raise ValueError("corpus_revision must be non-negative")


@dataclass(frozen=True)
class TranscriptRecord:
    """Traceable fire-inspection verification memo and permission-audit ledger entry."""

    transcript_id: str
    session_id: str
    query_time: str
    corpus_revision: int
    config_hash: str
    brigade_id: str
    battalion_id: str
    role: str
    status_code: str
    pre_filter_enforced: bool
    authorized_count: int
    pruned_by_jurisdiction: int
    pruned_by_secrecy: int
    revoked_citation_count: int
    ood_rejected: bool
    grounded_pass: bool
    verification_memo: tuple[str, ...]
    payload: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "transcript_id": self.transcript_id,
            "session_id": self.session_id,
            "query_time": self.query_time,
            "corpus_revision": self.corpus_revision,
            "config_hash": self.config_hash,
            "brigade_id": self.brigade_id,
            "battalion_id": self.battalion_id,
            "role": self.role,
            "status_code": self.status_code,
            "pre_filter_enforced": self.pre_filter_enforced,
            "authorized_count": self.authorized_count,
            "pruned_by_jurisdiction": self.pruned_by_jurisdiction,
            "pruned_by_secrecy": self.pruned_by_secrecy,
            "revoked_citation_count": self.revoked_citation_count,
            "ood_rejected": self.ood_rejected,
            "grounded_pass": self.grounded_pass,
            "verification_memo": list(self.verification_memo),
            "payload": self.payload,
        }


@dataclass(frozen=True)
class TranscriptExportResult:
    """Confirmation of atomic JSON transcript export."""

    transcript_id: str
    output_path: str
    config_hash: str
    byte_size: int
