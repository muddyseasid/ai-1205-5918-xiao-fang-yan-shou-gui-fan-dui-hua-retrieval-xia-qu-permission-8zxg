"""Independent unit tests for citation_grounding_check."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from fire_code_rag.citation_grounding_check import (
    CitationGroundingCheckService,
    GroundingAuditRequest,
    MemoSentence,
)
from fire_code_rag.clause_hybrid_retriever import RetrievalCandidate, RetrievalResult


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestCitationGroundingCheck(unittest.TestCase):
    """Sentence-level span verification and zero-revoked-citation tests."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.all_clauses = tuple(json.load(handle))
        self.active_clauses = tuple(c for c in self.all_clauses if c["status"] == "ACTIVE")
        self.service = CitationGroundingCheckService()

    def test_synthesize_and_verify_passes_with_zero_revoked_citations(self) -> None:
        clause = next(c for c in self.active_clauses if c["clause_id"] == "GB55037-2022-4.1.4")
        cand = RetrievalCandidate(
            clause_id=clause["clause_id"],
            clause_code=clause["clause_code"],
            standard_code=clause["standard_code"],
            version_tag=clause["version_tag"],
            raw_text=clause["raw_text"],
            sparse_score=3.2,
            dense_score=0.8,
            exact_code_bonus=3.5,
            raw_logit=5.0,
            calibrated_prob=0.92,
        )
        ret = RetrievalResult(
            query="防火分区",
            config_hash="h1",
            status_code="OK",
            ood_rejected=False,
            free_energy=-1.2,
            max_alignment=0.9,
            max_confidence=0.92,
            empty_set_count=0,
            candidates=(cand,),
        )
        audit = self.service.synthesize_and_verify(ret, self.active_clauses, self.all_clauses)
        self.assertTrue(audit.grounded_pass)
        self.assertEqual(audit.verdict, "GROUNDED_PASS")
        self.assertEqual(audit.revoked_citation_count, 0)
        self.assertEqual(audit.grounded_count, 1)

    def test_revoked_or_superseded_clause_citation_rejected(self) -> None:
        superseded = next(c for c in self.all_clauses if c["clause_id"] == "GB50016-2014-5.3.1")
        excerpt = superseded["raw_text"]
        sent = MemoSentence(
            sentence_index=1,
            statement_text=f"错误引用：{excerpt}",
            cited_clause_id=superseded["clause_id"],
            quoted_excerpt=excerpt,
            span_char_start=0,
            span_char_end=len(excerpt),
            span_byte_start=0,
            span_byte_end=len(excerpt.encode("utf-8")),
        )
        audit = self.service.audit_memo(
            GroundingAuditRequest(
                memo_sentences=(sent,),
                active_clauses=self.active_clauses,
                all_clauses=self.all_clauses,
            )
        )
        self.assertFalse(audit.grounded_pass)
        self.assertEqual(audit.verdict, "GROUNDED_REVOKED_REJECTED")
        self.assertEqual(audit.revoked_citation_count, 1)
        self.assertEqual(audit.reason_code, "GROUNDING_REVOKED_CLAUSE_CITED")

    def test_tampered_quote_fails_span_exact_match(self) -> None:
        clause = next(c for c in self.active_clauses if c["clause_id"] == "GB55037-2022-4.1.4")
        tampered = "地上防火分区最大允许建筑面积不应大于5000平方米"
        sent = MemoSentence(
            sentence_index=1,
            statement_text=tampered,
            cited_clause_id=clause["clause_id"],
            quoted_excerpt=tampered,
            span_char_start=0,
            span_char_end=len(tampered),
            span_byte_start=0,
            span_byte_end=len(tampered.encode("utf-8")),
        )
        audit = self.service.audit_memo(
            GroundingAuditRequest(memo_sentences=(sent,), active_clauses=self.active_clauses)
        )
        self.assertFalse(audit.grounded_pass)
        self.assertEqual(audit.ungrounded_count, 1)
        self.assertEqual(audit.reason_code, "GROUNDING_SPAN_MISMATCH")

    def test_byte_offset_mismatch_detected(self) -> None:
        clause = next(c for c in self.active_clauses if c["clause_id"] == "GB55037-2022-2.2.8")
        excerpt = clause["raw_text"][:20]
        sent = MemoSentence(
            sentence_index=1,
            statement_text=excerpt,
            cited_clause_id=clause["clause_id"],
            quoted_excerpt=excerpt,
            span_char_start=0,
            span_char_end=len(excerpt),
            span_byte_start=0,
            span_byte_end=5,
        )
        audit = self.service.audit_memo(
            GroundingAuditRequest(memo_sentences=(sent,), active_clauses=self.active_clauses)
        )
        self.assertFalse(audit.grounded_pass)
        self.assertEqual(audit.details[0].reason_code, "GROUNDING_SPAN_MISMATCH")

    def test_ood_abstained_retrieval_produces_abstained_pass(self) -> None:
        ret = RetrievalResult(
            query="OOD",
            config_hash="h1",
            status_code="OOD_OUT_OF_DOMAIN",
            ood_rejected=True,
            free_energy=1.5,
            max_alignment=0.02,
            max_confidence=0.0,
            empty_set_count=0,
            candidates=(),
        )
        audit = self.service.synthesize_and_verify(ret, self.active_clauses, self.all_clauses)
        self.assertTrue(audit.grounded_pass)
        self.assertEqual(audit.verdict, "GROUNDED_ABSTAINED")
        self.assertEqual(audit.revoked_citation_count, 0)

    def test_empty_memo_without_abstain_fails(self) -> None:
        audit = self.service.audit_memo(
            GroundingAuditRequest(memo_sentences=(), active_clauses=self.active_clauses, abstained=False)
        )
        self.assertFalse(audit.grounded_pass)
        self.assertEqual(audit.verdict, "GROUNDED_EMPTY")


if __name__ == "__main__":
    unittest.main()
