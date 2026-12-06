"""Transcript assembly, config_hash cross-stage consistency validation, and atomic JSON ledger."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from ..core import ConfigHashMismatchError, atomic_write_json
from .contracts import TranscriptAssembleRequest, TranscriptExportResult, TranscriptRecord


class TranscriptLedgerCache:
    """Tracks recent transcript summaries invalidated on corpus config_hash updates."""

    def __init__(self) -> None:
        self.active_config_hash: str = ""
        self.cached_ids: list[str] = []
        self.invalidations: int = 0

    def invalidate(self, new_config_hash: str) -> None:
        if self.active_config_hash != new_config_hash:
            self.cached_ids.clear()
            self.active_config_hash = new_config_hash
            self.invalidations += 1


def verify_stage_config_hashes(request: TranscriptAssembleRequest) -> None:
    """Verify ACL, revision, and retrieval stages all share the active corpus config_hash."""
    expected = request.active_config_hash
    if not expected:
        return
    for stage_hash in (
        request.acl_result.config_hash,
        request.revision_result.config_hash,
        request.retrieval_result.config_hash,
    ):
        if stage_hash and stage_hash != expected:
            raise ConfigHashMismatchError(stage_hash, expected)


def assemble_transcript_record(request: TranscriptAssembleRequest) -> TranscriptRecord:
    """Assemble all 5 upstream stage outputs into a traceable inspection verification ledger."""
    request.validate()
    verify_stage_config_hashes(request)

    memo_lines: list[str] = []
    if request.retrieval_result.ood_rejected:
        status_code = request.retrieval_result.status_code
        memo_lines.append(
            f"[域外拒识] 当前提问超出消防验收规范检索域（自由能={request.retrieval_result.free_energy:.4f}），拒绝输出条文引用。"
        )
    elif request.retrieval_result.empty_set_count > 0:
        status_code = request.retrieval_result.status_code
        memo_lines.append(
            f"[空授权集合] 辖区({request.acl_result.principal.brigade_id}/{request.acl_result.principal.battalion_id})"
            f"在当前权限({request.acl_result.principal.role})与生效时点({request.query_time})下无在效可用条文。"
        )
    else:
        status_code = request.grounding_result.reason_code
        # Each checklist item already names the version it was verified against; keep that
        # tag so the printed checklist states its applicable version explicitly.
        for sent in request.grounding_result.memo_sentences:
            memo_lines.append(sent.statement_text)

    basis = request.acceptance_basis
    basis_payload: dict[str, Any] = {}
    if basis is not None:
        basis_payload = basis.to_dict() if hasattr(basis, "to_dict") else dict(basis)
        if basis_payload.get("reason_code") == "OK":
            if basis_payload.get("version_locked"):
                memo_lines.insert(
                    0,
                    f"[版本基准] 复盘沿用原验收日期 {basis_payload.get('basis_date')} 生效版本，"
                    f"复核时刻 {request.review_time or request.query_time}。",
                )
            else:
                memo_lines.insert(
                    0,
                    f"[版本基准] 新验收按 {basis_payload.get('basis_date')} 现行版本核查。",
                )
        else:
            memo_lines.insert(
                0,
                f"[版本基准冲突] {basis_payload.get('reason_code')}："
                f"不得引用旧版，已回退至现行版本（基准 {basis_payload.get('basis_date')}）。",
            )

    payload: dict[str, Any] = {
        "transcript_id": request.transcript_id,
        "session_id": request.rewrite_result.session_id,
        "query_time": request.query_time,
        "review_time": request.review_time or request.query_time,
        "corpus_revision": request.corpus_revision,
        "config_hash": request.active_config_hash,
        "acceptance_basis": basis_payload,
        "supersession_chains": [dict(c) for c in request.supersession_chains],
        "rewrite": request.rewrite_result.to_dict(),
        "acl_pruning": request.acl_result.to_dict(),
        "revision_chain": request.revision_result.to_dict(),
        "retrieval": request.retrieval_result.to_dict(),
        "grounding": request.grounding_result.to_dict(),
        "verification_memo": memo_lines,
    }

    return TranscriptRecord(
        transcript_id=request.transcript_id,
        session_id=request.rewrite_result.session_id,
        query_time=request.query_time,
        corpus_revision=request.corpus_revision,
        config_hash=request.active_config_hash,
        brigade_id=request.acl_result.principal.brigade_id,
        battalion_id=request.acl_result.principal.battalion_id,
        role=request.acl_result.principal.role,
        status_code=status_code,
        pre_filter_enforced=request.acl_result.pre_filter_enforced,
        authorized_count=len(request.acl_result.authorized_clause_ids),
        pruned_by_jurisdiction=request.acl_result.pruned_by_jurisdiction,
        pruned_by_secrecy=request.acl_result.pruned_by_secrecy,
        revoked_citation_count=request.grounding_result.revoked_citation_count,
        ood_rejected=request.retrieval_result.ood_rejected,
        grounded_pass=request.grounding_result.grounded_pass,
        verification_memo=tuple(memo_lines),
        payload=payload,
    )


def export_record_atomic(record: TranscriptRecord, output_path: str | Path) -> TranscriptExportResult:
    """Write transcript record JSON atomically to disk via temp file and os.replace."""
    written = atomic_write_json(output_path, record.to_dict())
    size = written.stat().st_size
    return TranscriptExportResult(
        transcript_id=record.transcript_id,
        output_path=str(written),
        config_hash=record.config_hash,
        byte_size=size,
    )
