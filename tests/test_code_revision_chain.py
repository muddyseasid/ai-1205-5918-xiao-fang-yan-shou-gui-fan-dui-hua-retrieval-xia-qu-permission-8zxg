"""Independent unit tests for code_revision_chain (including , , )."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fire_code_rag.code_revision_chain import (
    CodeRevisionChainService,
    RevisionFilterRequest,
)
from fire_code_rag.core import (
    ConfigHashMismatchError,
    FireWalStore,
    OverlapRevisionError,
)


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestCodeRevisionChain(unittest.TestCase):
    """Half-open interval [eff_from, eff_to), overlap conflict, and hash-cache tests."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.clauses = tuple(json.load(handle))
        self.service = CodeRevisionChainService()

    def test_half_open_interval_exact_boundary_handoff(self) -> None:
        """Verify [eff_from, eff_to) switches cleanly at 2023-06-01T00:00:00Z without overlap or gap."""
        before_res = self.service.filter_effective(
            RevisionFilterRequest(query_time="2023-05-31T23:59:59Z", clauses=self.clauses)
        )
        self.assertIn("GB50016-2014-5.3.1", before_res.active_clause_ids)
        self.assertNotIn("GB55037-2022-4.1.4", before_res.active_clause_ids)

        at_res = self.service.filter_effective(
            RevisionFilterRequest(query_time="2023-06-01T00:00:00Z", clauses=self.clauses)
        )
        self.assertIn("GB55037-2022-4.1.4", at_res.active_clause_ids)
        self.assertNotIn("GB50016-2014-5.3.1", at_res.active_clause_ids)

    def test_overlapping_effective_windows_detected_and_rejected(self) -> None:
        """Verify overlapping [eff_from, eff_to) intervals for same clause_code are flagged and blocked."""
        overlapping = (
            {
                "clause_id": "GB55037-2022-4.1.4",
                "clause_code": "4.1.4",
                "standard_code": "GB 55037-2022",
                "version_tag": "2022.v1",
                "status": "ACTIVE",
                "eff_from": "2023-06-01T00:00:00Z",
                "eff_to": "2026-01-01T00:00:00Z",
                "supersedes_id": None,
                "raw_text": "old",
            },
            {
                "clause_id": "GB55037-2025-4.1.4-DRAFT",
                "clause_code": "4.1.4",
                "standard_code": "GB 55037-2025",
                "version_tag": "2025.draft",
                "status": "ACTIVE",
                "eff_from": "2025-10-01T00:00:00Z",
                "eff_to": None,
                "supersedes_id": None,
                "raw_text": "new",
            },
        )
        conflicts = self.service.check_overlaps(list(overlapping))
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].reason_code, "REVISION_INTERVAL_OVERLAP")

        non_strict = self.service.filter_effective(
            RevisionFilterRequest(query_time="2025-11-01T00:00:00Z", clauses=overlapping, strict_overlap=False)
        )
        self.assertEqual(non_strict.reason_code, "REVISION_INTERVAL_OVERLAP")
        self.assertEqual(len(non_strict.active_clause_ids), 0)

        with self.assertRaises(OverlapRevisionError):
            self.service.filter_effective(
                RevisionFilterRequest(query_time="2025-11-01T00:00:00Z", clauses=overlapping, strict_overlap=True)
            )

    def test_revoked_clause_always_excluded_even_inside_date_range(self) -> None:
        revoked = (
            {
                "clause_id": "GB55037-2022-7.1.4",
                "clause_code": "7.1.4",
                "standard_code": "GB 55037-2022",
                "version_tag": "2022.v1",
                "status": "REVOKED",
                "eff_from": "2023-06-01T00:00:00Z",
                "eff_to": "2027-01-01T00:00:00Z",
                "supersedes_id": None,
                "raw_text": "revoked text",
            },
        )
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time="2026-05-15T10:00:00Z", clauses=revoked)
        )
        self.assertEqual(len(res.active_clause_ids), 0)
        self.assertIn("GB55037-2022-7.1.4", res.revoked_or_expired_ids)

    def test_timezone_offset_equivalence_plus_0800_vs_utc(self) -> None:
        res_utc = self.service.filter_effective(
            RevisionFilterRequest(query_time="2023-06-01T00:00:00Z", clauses=self.clauses)
        )
        res_cst = self.service.filter_effective(
            RevisionFilterRequest(query_time="2023-06-01T08:00:00+08:00", clauses=self.clauses)
        )
        self.assertEqual(res_utc.active_clause_ids, res_cst.active_clause_ids)

    def test_open_ended_clause_excluded_before_eff_from(self) -> None:
        res = self.service.filter_effective(
            RevisionFilterRequest(query_time="2024-06-01T00:00:00Z", clauses=self.clauses)
        )
        self.assertNotIn("HZ-LOCAL-2025-12", res.active_clause_ids)
        self.assertIn("NB-LOCAL-2024-03", res.active_clause_ids)

    def test_timeline_cache_invalidated_on_config_hash_update(self) -> None:
        """Verify timeline service rejects stale config_hash and invalidates cache on update."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = FireWalStore(db_path=Path(tmpdir) / "rev.db", config_dir=CONFIG_DIR)
            meta = store.ensure_seeded(sample_dir=SAMPLE_DIR)
            svc = CodeRevisionChainService(store=store)

            res = svc.filter_effective(
                RevisionFilterRequest(query_time="2026-05-15T10:00:00Z", expected_config_hash=meta["config_hash"])
            )
            self.assertEqual(res.config_hash, meta["config_hash"])
            self.assertEqual(svc.cached_config_hash, meta["config_hash"])

            with self.assertRaises(ConfigHashMismatchError):
                svc.filter_effective(
                    RevisionFilterRequest(query_time="2026-05-15T10:00:00Z", expected_config_hash="stale-rev-hash")
                )

            svc.on_corpus_config_updated(2, "updated-hash-v2")
            self.assertEqual(svc.cache_invalidations, 1)
            self.assertEqual(svc.cached_config_hash, "")


if __name__ == "__main__":
    unittest.main()
