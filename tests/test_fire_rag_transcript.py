"""Independent unit tests for fire_rag_transcript (including )."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fire_code_rag.citation_grounding_check.contracts import GroundingAuditResult, MemoSentence
from fire_code_rag.clause_hybrid_retriever.contracts import RetrievalResult
from fire_code_rag.code_revision_chain.contracts import RevisionFilterResult
from fire_code_rag.core import ConfigHashMismatchError, FireWalStore
from fire_code_rag.district_acl_pruner.contracts import AclPruneResult, InspectorPrincipal
from fire_code_rag.fire_dialog_rewriter.contracts import DialogRewriteResult, DialogTurnContext
from fire_code_rag.fire_rag_transcript import (
    FireRagTranscriptService,
    TranscriptAssembleRequest,
)


CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestFireRagTranscript(unittest.TestCase):
    """Transcript ledger assembly, config_hash validation, and atomic JSON export tests."""

    def _sample_request(self, active_hash: str, acl_hash: str | None = None, ood: bool = False) -> TranscriptAssembleRequest:
        principal = InspectorPrincipal(brigade_id="HZ-ZHIDUI-01", battalion_id="XH-DADUI-01")
        rewrite_res = DialogRewriteResult(
            session_id="sess-tr-1",
            raw_utterance="查防火分区",
            normalized_utterance="查防火分区",
            rewritten_query="查防火分区",
            context=DialogTurnContext(building_category="民用建筑"),
        )
        acl_res = AclPruneResult(
            principal=principal,
            config_hash=acl_hash if acl_hash is not None else active_hash,
            authorized_clause_ids=("GB55037-2022-4.1.4",),
            authorized_clauses=(),
            total_clauses=10,
            pruned_by_jurisdiction=1,
            pruned_by_secrecy=1,
        )
        rev_res = RevisionFilterResult(
            query_time="2026-05-15T10:00:00Z",
            config_hash=active_hash,
            active_clauses=(),
            active_clause_ids=("GB55037-2022-4.1.4",),
            revoked_or_expired_ids=("GB50016-2014-5.3.1",),
        )
        ret_res = RetrievalResult(
            query="查防火分区",
            config_hash=active_hash,
            status_code="OOD_OUT_OF_DOMAIN" if ood else "OK",
            ood_rejected=ood,
            free_energy=1.2 if ood else -0.8,
            max_alignment=0.05 if ood else 0.85,
            max_confidence=0.0 if ood else 0.91,
            empty_set_count=0,
            candidates=(),
        )
        sent = MemoSentence(
            sentence_index=1,
            statement_text="核查依据[1]：依据《GB 55037-2022》第4.1.4条。",
            cited_clause_id="GB55037-2022-4.1.4",
            quoted_excerpt="测试引文",
            span_char_start=0,
            span_char_end=4,
            span_byte_start=0,
            span_byte_end=12,
        )
        ground_res = GroundingAuditResult(
            verdict="GROUNDED_ABSTAINED" if ood else "GROUNDED_PASS",
            grounded_pass=True,
            total_sentences=0 if ood else 1,
            grounded_count=0 if ood else 1,
            ungrounded_count=0,
            revoked_citation_count=0,
            memo_sentences=() if ood else (sent,),
            reason_code="OOD_OUT_OF_DOMAIN" if ood else "OK",
        )
        return TranscriptAssembleRequest(
            transcript_id="tr-unit-001",
            query_time="2026-05-15T10:00:00Z",
            corpus_revision=1,
            active_config_hash=active_hash,
            rewrite_result=rewrite_res,
            acl_result=acl_res,
            revision_result=rev_res,
            retrieval_result=ret_res,
            grounding_result=ground_res,
        )

    def test_record_persists_to_sqlite_and_lists_recent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = FireWalStore(db_path=Path(tmpdir) / "tr.db", config_dir=CONFIG_DIR)
            svc = FireRagTranscriptService(store=store)
            record = svc.record_transcript(self._sample_request("hash-abc"))
            self.assertTrue(record.grounded_pass)
            self.assertEqual(record.revoked_citation_count, 0)
            recent = svc.recent_transcripts(limit=10)
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0]["transcript_id"], "tr-unit-001")

    def test_atomic_json_export_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            svc = FireRagTranscriptService()
            record = svc.record_transcript(self._sample_request("hash-abc"))
            out_file = Path(tmpdir) / "exports" / "tr-unit-001.json"
            export_res = svc.export_atomic(record, out_file)
            self.assertTrue(out_file.exists())
            self.assertGreater(export_res.byte_size, 50)
            loaded = json.loads(out_file.read_text(encoding="utf-8"))
            self.assertEqual(loaded["transcript_id"], "tr-unit-001")
            self.assertEqual(loaded["config_hash"], "hash-abc")

    def test_stage_hash_mismatch_raises_error(self) -> None:
        """Verify transcript assembly rejects stale upstream ACL config_hash."""
        svc = FireRagTranscriptService()
        bad_req = self._sample_request(active_hash="hash-rev2", acl_hash="hash-rev1")
        with self.assertRaises(ConfigHashMismatchError):
            svc.record_transcript(bad_req)

    def test_ood_transcript_generates_explicit_rejection_memo(self) -> None:
        svc = FireRagTranscriptService()
        record = svc.record_transcript(self._sample_request("hash-ood", ood=True))
        self.assertTrue(record.ood_rejected)
        self.assertEqual(record.status_code, "OOD_OUT_OF_DOMAIN")
        self.assertIn("域外拒识", record.verification_memo[0])

    def test_config_update_hook_invalidates_transcript_cache(self) -> None:
        svc = FireRagTranscriptService()
        svc.record_transcript(self._sample_request("hash-v1"))
        self.assertEqual(svc.active_config_hash, "hash-v1")
        svc.on_corpus_config_updated(2, "hash-v2")
        self.assertEqual(svc.cache_invalidations, 1)
        self.assertEqual(svc.active_config_hash, "hash-v2")

    def test_empty_transcript_id_raises_value_error(self) -> None:
        svc = FireRagTranscriptService()
        req = self._sample_request("hash-v1")
        bad_req = TranscriptAssembleRequest(
            transcript_id="",
            query_time=req.query_time,
            corpus_revision=1,
            active_config_hash="hash-v1",
            rewrite_result=req.rewrite_result,
            acl_result=req.acl_result,
            revision_result=req.revision_result,
            retrieval_result=req.retrieval_result,
            grounding_result=req.grounding_result,
        )
        with self.assertRaises(ValueError):
            svc.record_transcript(bad_req)


if __name__ == "__main__":
    unittest.main()
