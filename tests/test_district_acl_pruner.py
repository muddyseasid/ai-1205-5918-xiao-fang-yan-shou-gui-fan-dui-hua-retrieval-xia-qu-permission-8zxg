"""Independent unit tests for district_acl_pruner (including )."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fire_code_rag.core import AclViolationError, ConfigHashMismatchError, FireWalStore
from fire_code_rag.district_acl_pruner import (
    AclPruneRequest,
    DistrictAclPrunerService,
    InspectorPrincipal,
)


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestDistrictAclPruner(unittest.TestCase):
    """Contract and pre-retrieval ACL pruning tests."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.clauses = tuple(json.load(handle))
        with (CONFIG_DIR / "fire_acl_policies.json").open("r", encoding="utf-8") as handle:
            self.policies = json.load(handle)
        self.service = DistrictAclPrunerService(policies=self.policies)

    def test_field_inspector_prunes_classified_and_other_brigade_before_retrieval(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="XH-DADUI-01",
            role="FIELD_INSPECTOR",
        )
        res = self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertTrue(res.pre_filter_enforced)
        self.assertIn("HZ-LOCAL-2025-12", res.authorized_clause_ids)
        self.assertNotIn("HZ-SECRET-2025-01", res.authorized_clause_ids)
        self.assertNotIn("NB-LOCAL-2024-03", res.authorized_clause_ids)
        self.assertEqual(res.pruned_by_secrecy, 1)
        self.assertEqual(res.pruned_by_jurisdiction, 1)

    def test_senior_inspector_accesses_classified_site_in_brigade(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="SC-DADUI-02",
            role="SENIOR_INSPECTOR",
        )
        res = self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertIn("HZ-SECRET-2025-01", res.authorized_clause_ids)
        self.assertIn("HZ-LOCAL-2025-12", res.authorized_clause_ids)
        self.assertNotIn("NB-LOCAL-2024-03", res.authorized_clause_ids)

    def test_trainee_only_receives_public_national_codes(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="XH-DADUI-01",
            role="TRAINEE",
        )
        res = self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertNotIn("HZ-LOCAL-2025-12", res.authorized_clause_ids)
        self.assertNotIn("HZ-SECRET-2025-01", res.authorized_clause_ids)
        self.assertIn("GB55037-2022-4.1.4", res.authorized_clause_ids)

    def test_guest_auditor_produces_empty_authorized_set(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="XH-DADUI-01",
            role="GUEST_AUDITOR",
        )
        res = self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))
        self.assertEqual(len(res.authorized_clause_ids), 0)
        self.assertEqual(res.reason_code, "EMPTY_AUTHORIZED_CORPUS")

    def test_unknown_role_raises_acl_violation(self) -> None:
        principal = InspectorPrincipal(
            brigade_id="HZ-ZHIDUI-01",
            battalion_id="XH-DADUI-01",
            role="UNKNOWN_ROLE",
        )
        with self.assertRaises(AclViolationError):
            self.service.prune(AclPruneRequest(principal=principal, clauses=self.clauses))

    def test_acl_cache_invalidates_and_rejects_stale_config_hash(self) -> None:
        """Verify config_hash mismatch is rejected and broadcast invalidates stale ACL cache."""
        with tempfile.TemporaryDirectory() as tmpdir:
            store = FireWalStore(db_path=Path(tmpdir) / "acl.db", config_dir=CONFIG_DIR)
            meta = store.ensure_seeded(sample_dir=SAMPLE_DIR)
            svc = DistrictAclPrunerService(store=store)

            principal = InspectorPrincipal(brigade_id="HZ-ZHIDUI-01", battalion_id="XH-DADUI-01")
            res1 = svc.prune(AclPruneRequest(principal=principal, expected_config_hash=meta["config_hash"]))
            self.assertEqual(res1.config_hash, meta["config_hash"])
            self.assertEqual(svc.cached_config_hash, meta["config_hash"])

            with self.assertRaises(ConfigHashMismatchError):
                svc.prune(AclPruneRequest(principal=principal, expected_config_hash="stale-hash-000"))

            svc.on_corpus_config_updated(2, "new-hash-rev2")
            self.assertEqual(svc.cache_invalidations, 1)
            self.assertEqual(svc.cached_config_hash, "")


if __name__ == "__main__":
    unittest.main()
