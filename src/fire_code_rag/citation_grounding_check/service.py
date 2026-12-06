"""Service facade for inspection memo synthesis and exact citation span verification."""

from __future__ import annotations

from typing import Any

from ..clause_hybrid_retriever.contracts import RetrievalCandidate, RetrievalResult
from .contracts import GroundingAuditRequest, GroundingAuditResult
from .grounding_auditor import audit_memo_sentences, build_memo_from_candidates


class CitationGroundingCheckService:
    """Synthesizes inspection memos and audits every sentence against active clause spans."""

    def synthesize_and_verify(
        self,
        retrieval_result: RetrievalResult,
        active_clauses: tuple[dict[str, Any], ...],
        all_clauses: tuple[dict[str, Any], ...] = (),
        max_sentences: int = 3,
        retro_locked: bool = False,
        basis_date: str = "",
        allowed_superseded_clause_ids: tuple[str, ...] = (),
    ) -> GroundingAuditResult:
        """Build verification memo from retrieval result and audit every span."""
        if retrieval_result.ood_rejected or retrieval_result.empty_set_count > 0 or not retrieval_result.candidates:
            return audit_memo_sentences(
                memo_sentences=(),
                active_clauses=active_clauses,
                all_clauses=all_clauses,
                abstained=True,
                abstain_reason=retrieval_result.status_code,
            )

        candidates: tuple[RetrievalCandidate, ...] = retrieval_result.candidates
        memo = build_memo_from_candidates(
            candidates,
            max_sentences=max_sentences,
            basis_note=(f"复盘原验收日期 {basis_date} 生效版本" if retro_locked and basis_date else "现行验收版本"),
        )
        return audit_memo_sentences(
            memo_sentences=memo,
            active_clauses=active_clauses,
            all_clauses=all_clauses,
            abstained=False,
            retro_locked=retro_locked,
            basis_date=basis_date,
            allowed_superseded_clause_ids=allowed_superseded_clause_ids,
        )

    def audit_memo(self, request: GroundingAuditRequest) -> GroundingAuditResult:
        """Audit an externally supplied memo against active and historical clause tables."""
        return audit_memo_sentences(
            memo_sentences=request.memo_sentences,
            active_clauses=request.active_clauses,
            all_clauses=request.all_clauses,
            abstained=request.abstained,
            abstain_reason=request.abstain_reason,
            retro_locked=request.retro_locked,
            basis_date=request.basis_date,
            allowed_superseded_clause_ids=request.allowed_superseded_clause_ids,
        )
