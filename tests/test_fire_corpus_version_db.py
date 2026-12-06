"""Independent unit tests for fire_corpus_version_db."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from fire_code_rag.code_revision_chain import CodeRevisionChainService
from fire_code_rag.core import FireWalStore, OverlapRevisionError, StaleRevisionError
from fire_code_rag.district_acl_pruner import DistrictAclPrunerService
from fire_code_rag.fire_corpus_version_db import (
    FireCorpusVersionDbService,
    ReviseClauseRequest,
    RevokeClauseRequest,
    RollbackVersionRequest,
)
from fire_code_rag.fire_rag_transcript import FireRagTranscriptService


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestFireCorpusVersionDb(unittest.TestCase):
    """SQLite WAL BEGIN IMMEDIATE optimistic locking and hash broadcast tests."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = FireWalStore(db_path=Path(self.tmpdir.name) / "corpus.db", config_dir=CONFIG_DIR)
        self.meta = self.store.ensure_seeded(sample_dir=SAMPLE_DIR)
        self.acl = DistrictAclPrunerService(store=self.store)
        self.rev_chain = CodeRevisionChainService(store=self.store)
        self.transcripts = FireRagTranscriptService(store=self.store)
        self.db_svc = FireCorpusVersionDbService(
            store=self.store,
            acl_pruner=self.acl,
            revision_chain=self.rev_chain,
            transcript_service=self.transcripts,
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_stale_revision_revise_and_revoke_rejected(self) -> None:
        """Verify BEGIN IMMEDIATE optimistic lock rejects stale expected_revision without overwriting."""
        first = self.db_svc.revoke_clause(
            RevokeClauseRequest(
                expected_revision=1,
                clause_id="GB55037-2022-7.1.4",
                effective_at="2026-05-15T12:00:00Z",
                reason="first-valid-revoke",
            )
        )
        self.assertEqual(first.to_revision, 2)

        with self.assertRaises(StaleRevisionError) as ctx:
            self.db_svc.revise_clause(
                ReviseClauseRequest(
                    expected_revision=1,
                    target_clause_id="GB55037-2022-4.1.4",
                    new_clause_id="GB55037-2026-4.1.4-R2",
                    new_version_tag="2026.r2",
                    new_raw_text="不应写入的陈旧修订文本",
                    effective_at="2026-06-01T00:00:00Z",
                )
            )
        self.assertEqual(ctx.exception.reason_code, "STALE_REVISION_CONFLICT")
        self.assertEqual(self.store.get_meta()["revision"], 2)

    def test_revise_broadcasts_new_config_hash_to_three_modules(self) -> None:
        """Verify corpus mutation broadcasts new config_hash to ACL, timeline, and transcript."""
        # Prime caches in ACL and timeline
        self.acl._cache.refresh(self.meta["config_hash"], self.store.load_all_clauses())
        self.rev_chain._cache.refresh(self.meta["config_hash"], self.store.load_all_clauses())
        self.transcripts._cache.active_config_hash = self.meta["config_hash"]

        mutation = self.db_svc.revise_clause(
            ReviseClauseRequest(
                expected_revision=1,
                target_clause_id="GB55037-2022-4.1.4",
                new_clause_id="GB55037-2026-4.1.4-R2",
                new_version_tag="2026.r2",
                new_raw_text="修订后的民用建筑地上防火分区最大允许建筑面积规定。",
                effective_at="2026-06-01T00:00:00Z",
            )
        )
        self.assertEqual(mutation.to_revision, 2)
        self.assertNotEqual(mutation.previous_config_hash, mutation.new_config_hash)
        self.assertEqual(
            set(mutation.notified_modules),
            {"district_acl_pruner", "code_revision_chain", "fire_rag_transcript"},
        )
        self.assertEqual(self.acl.cache_invalidations, 1)
        self.assertEqual(self.rev_chain.cache_invalidations, 1)
        self.assertEqual(self.transcripts.cache_invalidations, 1)

    def test_rollback_restores_prior_clauses_and_increments_revision(self) -> None:
        rev2 = self.db_svc.revoke_clause(
            RevokeClauseRequest(
                expected_revision=1,
                clause_id="GB55037-2022-2.2.8",
                effective_at="2026-05-15T13:00:00Z",
            )
        )
        rev3 = self.db_svc.rollback_version(
            RollbackVersionRequest(expected_revision=rev2.to_revision, target_revision=1)
        )
        self.assertEqual(rev3.to_revision, 3)
        self.assertEqual(rev3.new_config_hash, self.meta["config_hash"])
        restored = next(c for c in self.store.load_all_clauses() if c["clause_id"] == "GB55037-2022-2.2.8")
        self.assertEqual(restored["status"], "ACTIVE")

    def test_revise_overlap_with_historical_window_rejected(self) -> None:
        with self.assertRaises(OverlapRevisionError):
            self.db_svc.revise_clause(
                ReviseClauseRequest(
                    expected_revision=1,
                    target_clause_id="GB55037-2022-4.1.4",
                    new_clause_id="GB55037-2026-4.1.4-OVERLAP",
                    new_version_tag="2026.bad",
                    new_raw_text="重叠历史生效区间测试",
                    effective_at="2020-01-01T00:00:00Z",
                )
            )

    def test_sqlite_wal_mode_enabled_on_db(self) -> None:
        conn = self.store.connect()
        try:
            mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
            self.assertEqual(mode.lower(), "wal")
        finally:
            conn.close()

    def test_version_events_audit_trail_recorded(self) -> None:
        self.db_svc.revoke_clause(
            RevokeClauseRequest(
                expected_revision=1,
                clause_id="GB55037-2022-8.3.2",
                effective_at="2026-05-15T15:00:00Z",
            )
        )
        events = self.store.list_version_events(limit=5)
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0]["action"], "REVOKE")
        self.assertEqual(events[0]["target_clause_id"], "GB55037-2022-8.3.2")


if __name__ == "__main__":
    unittest.main()
