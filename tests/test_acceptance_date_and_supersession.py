"""Tests for acceptance-date adjudication, retro-review version locking, supersession
chain traversal, and refusal to revise retired clauses."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from fire_code_rag.code_revision_chain import (
    INTENT_NEW,
    INTENT_RETRO,
    RevisionFilterRequest,
    adjudicate_acceptance_basis,
)
from fire_code_rag.code_revision_chain.supersession import (
    extract_clause_codes,
    resolve_successor_for_code,
    resolve_supersession_chain,
)
from fire_code_rag.core import (
    FireWalStore,
    RetiredClauseRevisionError,
    SupersessionAclDeniedError,
)
from fire_code_rag.fire_corpus_version_db import (
    FireCorpusVersionDbService,
    ReviseClauseRequest,
    RevokeClauseRequest,
)
from fire_code_rag.server import create_app


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"
CONFIG_DIR = Path(__file__).resolve().parents[1] / "configs"


class TestAcceptanceBasis(unittest.TestCase):
    """Adjudicate whether old-version citations are lawful from date + wording."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.clauses = tuple(json.load(handle))

    def test_retro_review_locks_original_acceptance_date(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="请复盘2018年6月1日验收的旧楼，按4.1.4核查防火分区。",
            query_time="2026-12-06T10:00:00Z",
            clauses=self.clauses,
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertEqual(basis.intent, INTENT_RETRO)
        self.assertTrue(basis.version_locked)
        self.assertTrue(basis.allow_superseded_citations)
        self.assertEqual(basis.basis_date, "2018-06-01T00:00:00Z")
        self.assertEqual(basis.reason_code, "OK")

    def test_new_acceptance_with_inherited_old_date_is_rejected_as_stale(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="正在验收某建筑，按4.1.4核查防火分区。",
            query_time="2026-12-06T10:00:00Z",
            declared_acceptance_date="2018-06-01T00:00:00Z",
            clauses=self.clauses,
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertEqual(basis.intent, INTENT_NEW)
        self.assertFalse(basis.version_locked)
        self.assertFalse(basis.allow_superseded_citations)
        self.assertEqual(basis.reason_code, "STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE")
        self.assertIn("STALE_DATE_FOR_NEW_ACCEPTANCE", [c.conflict_type for c in basis.conflicts])
        # Basis must fall at/after the latest version switch, never back in the old window.
        self.assertGreaterEqual(basis.basis_date, "2023-06-01T00:00:00Z")

    def test_wording_date_conflict_current_version_for_retro(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="请复盘2018年6月验收的旧楼，按现行4.1.4重新核对。",
            query_time="2026-12-06T10:00:00Z",
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertEqual(basis.reason_code, "ACCEPTANCE_DATE_PHRASING_CONFLICT")
        self.assertFalse(basis.version_locked)
        self.assertFalse(basis.allow_superseded_citations)

    def test_missing_retro_date_requires_acceptance_date(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="请复盘这栋旧楼的防火分区条文。",
            query_time="2026-12-06T10:00:00Z",
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertEqual(basis.reason_code, "ACCEPTANCE_DATE_REQUIRED")
        self.assertFalse(basis.version_locked)

    def test_contradictory_declared_and_stated_dates(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="正在验收某建筑，验收日期为2026年12月1日，按4.1.4核查。",
            query_time="2026-12-06T10:00:00Z",
            declared_acceptance_date="2018-06-01T00:00:00Z",
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertIn("DECLARED_DATE_CONTRADICTS_STATED_DATE", [c.conflict_type for c in basis.conflicts])
        self.assertFalse(basis.version_locked)

    def test_future_acceptance_date_rejected(self) -> None:
        basis = adjudicate_acceptance_basis(
            utterance="请复盘2027年验收的旧楼，按4.1.4核查。",
            query_time="2026-12-06T10:00:00Z",
            review_time="2026-12-06T10:00:00Z",
        )
        self.assertEqual(basis.reason_code, "ACCEPTANCE_DATE_IN_FUTURE")
        self.assertFalse(basis.version_locked)


class TestRetroReviewPipeline(unittest.TestCase):
    """End-to-end: retro review cites original version; new acceptance never does."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.router = create_app(db_path=Path(self.tmpdir.name) / "retro.db", sample_dir=SAMPLE_DIR)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def _ask(self, **extra: object) -> dict:
        payload = {
            "session_id": "rb-test",
            "brigade_id": "HZ-ZHIDUI-01",
            "battalion_id": "XH-DADUI-01",
            "role": "FIELD_INSPECTOR",
            "query_time": "2026-12-06T10:00:00Z",
            "review_time": "2026-12-06T10:00:00Z",
        }
        payload.update(extra)
        return self.router.ask_pipeline(payload)

    def test_retro_review_recalls_and_verifies_original_version(self) -> None:
        res = self._ask(
            query="请复盘2018年6月1日验收的旧楼，按原条号4.1.4核查地上防火分区面积。",
            acceptance_date="2018-06-01T00:00:00Z",
        )
        self.assertTrue(res["grounded_pass"])
        self.assertEqual(res["revoked_citation_count"], 0)
        cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
        self.assertIn("GB50016-2014-5.3.1", cited)
        self.assertNotIn("GB55037-2022-4.1.4", cited)
        self.assertEqual(res["payload"]["acceptance_basis"]["intent"], INTENT_RETRO)
        self.assertTrue(res["payload"]["acceptance_basis"]["version_locked"])
        # Checklist line names the applicable version it was verified against.
        memo = res["verification_memo"]
        self.assertTrue(any("2018.r1" in line and "原版本" in line for line in memo))

    def test_new_acceptance_with_old_date_never_cites_old_version(self) -> None:
        res = self._ask(
            query="正在验收某建筑，按4.1.4核查地上防火分区面积。",
            acceptance_date="2018-06-01T00:00:00Z",
        )
        cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
        self.assertNotIn("GB50016-2014-5.3.1", cited)
        self.assertIn("GB55037-2022-4.1.4", cited)
        self.assertEqual(
            res["payload"]["acceptance_basis"]["reason_code"],
            "STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE",
        )
        self.assertTrue(any("版本基准冲突" in line for line in res["verification_memo"]))

    def test_revoked_clause_never_citable_even_in_retro_window(self) -> None:
        db = self.router.version_db
        db.revoke_clause(
            RevokeClauseRequest(
                expected_revision=1,
                clause_id="GB50016-2014-5.3.1",
                effective_at="2019-06-01T00:00:00Z",
            )
        )
        res = self._ask(
            query="请复盘2018年6月1日验收的旧楼，按4.1.4核查防火分区面积。",
            acceptance_date="2018-06-01T00:00:00Z",
        )
        cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
        self.assertNotIn("GB50016-2014-5.3.1", cited)

    def test_explicit_retro_review_flag_forces_version_lock(self) -> None:
        res = self._ask(
            query="按4.1.4核查地上防火分区面积。",
            acceptance_date="2018-06-01T00:00:00Z",
            retro_review=True,
        )
        self.assertEqual(res["payload"]["acceptance_basis"]["intent"], INTENT_RETRO)
        cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
        self.assertIn("GB50016-2014-5.3.1", cited)

    def test_retro_basis_does_not_cross_into_unauthorized_successor(self) -> None:
        """An HZ inspector reviewing a 2016 acceptance must not reach a NB-classified successor."""
        with tempfile.TemporaryDirectory() as tmpdir:
            sample = Path(tmpdir) / "sample_data"
            sample.mkdir()
            old = dict(self.router.store.load_all_clauses()[0])
            old.update(
                {
                    "clause_id": "PUB-OLD-9.9.9",
                    "clause_code": "9.9.9",
                    "status": "SUPERSEDED",
                    "eff_from": "2015-01-01T00:00:00Z",
                    "eff_to": "2025-01-01T00:00:00Z",
                    "supersedes_id": None,
                    "clearance_level": "PUBLIC_CODE",
                    "brigade_scope": "*",
                    "battalion_scope": "*",
                }
            )
            secret = dict(old)
            secret.update(
                {
                    "clause_id": "NB-SECRET-9.9.9",
                    "status": "ACTIVE",
                    "eff_from": "2025-01-01T00:00:00Z",
                    "eff_to": None,
                    "supersedes_id": "PUB-OLD-9.9.9",
                    "clearance_level": "CLASSIFIED_SITE",
                    "brigade_scope": "NB-ZHIDUI-02",
                    "battalion_scope": "BL-DADUI-02",
                }
            )
            (sample / "fire_code_clauses.json").write_text(
                json.dumps([old, secret], ensure_ascii=False), encoding="utf-8"
            )
            router = create_app(db_path=Path(tmpdir) / "retro-acl.db", sample_dir=sample)
            res = router.ask_pipeline(
                {
                    "query": "请复盘2016年验收的旧楼，按9.9.9核查条文。",
                    "acceptance_date": "2016-06-01T00:00:00Z",
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "XH-DADUI-01",
                    "role": "FIELD_INSPECTOR",
                    "query_time": "2026-12-06T10:00:00Z",
                }
            )
            cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
            self.assertNotIn("NB-SECRET-9.9.9", cited)
            self.assertIn("PUB-OLD-9.9.9", cited)

    def test_old_clause_id_maps_to_current_successor(self) -> None:
        res = self._ask(
            query="按旧条号GB50016-2014 5.3.1核查地上防火分区最大允许建筑面积。",
        )
        cited = [s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]]
        self.assertIn("GB55037-2022-4.1.4", cited)
        self.assertNotIn("GB50016-2014-5.3.1", cited)
        chains = res["payload"]["supersession_chains"]
        self.assertEqual(len(chains), 1)
        self.assertEqual(chains[0]["start_clause_id"], "GB50016-2014-5.3.1")
        self.assertEqual(chains[0]["terminal_clause_id"], "GB55037-2022-4.1.4")


class TestSupersessionChain(unittest.TestCase):
    """Chain traversal, as-of date semantics, and authorization gating."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            self.clauses = tuple(json.load(handle))

    def test_chain_from_old_clause_reaches_current_successor(self) -> None:
        result = resolve_supersession_chain(
            self.clauses, "GB50016-2014-5.3.1", "2026-12-06T10:00:00Z"
        )
        self.assertEqual(result.terminal_clause_id, "GB55037-2022-4.1.4")
        self.assertEqual(result.reason_code, "OK")
        self.assertEqual([s.clause_id for s in result.steps], ["GB50016-2014-5.3.1", "GB55037-2022-4.1.4"])

    def test_chain_denies_unauthorized_successor(self) -> None:
        result = resolve_supersession_chain(
            self.clauses,
            "GB50016-2014-5.3.1",
            "2026-12-06T10:00:00Z",
            authorized_clause_ids=("GB50016-2014-5.3.1",),
        )
        self.assertEqual(result.reason_code, "SUPERSESSION_SUCCESSOR_ACL_DENIED")
        self.assertEqual(result.denied_clause_id, "GB55037-2022-4.1.4")

    def test_multi_hop_chain_as_of_dates(self) -> None:
        chain = (
            {"clause_id": "A", "clause_code": "9.9.9", "standard_code": "S", "version_tag": "v1",
             "status": "SUPERSEDED", "eff_from": "2015-01-01T00:00:00Z", "eff_to": "2020-01-01T00:00:00Z",
             "supersedes_id": None},
            {"clause_id": "B", "clause_code": "9.9.9", "standard_code": "S", "version_tag": "v2",
             "status": "SUPERSEDED", "eff_from": "2020-01-01T00:00:00Z", "eff_to": "2024-01-01T00:00:00Z",
             "supersedes_id": "A"},
            {"clause_id": "C", "clause_code": "9.9.9", "standard_code": "S", "version_tag": "v3",
             "status": "ACTIVE", "eff_from": "2024-01-01T00:00:00Z", "eff_to": None,
             "supersedes_id": "B"},
        )
        self.assertEqual(resolve_supersession_chain(chain, "A", "2018-01-01T00:00:00Z").terminal_clause_id, "A")
        self.assertEqual(resolve_supersession_chain(chain, "A", "2021-01-01T00:00:00Z").terminal_clause_id, "B")
        self.assertEqual(resolve_supersession_chain(chain, "A", "2030-01-01T00:00:00Z").terminal_clause_id, "C")

    def test_successor_lookup_for_bare_code(self) -> None:
        result = resolve_successor_for_code(self.clauses, "4.1.4", "2026-12-06T10:00:00Z")
        self.assertIsNotNone(result)
        self.assertEqual(result.terminal_clause_id, "GB55037-2022-4.1.4")

    def test_acl_denied_chain_blocks_pipeline(self) -> None:
        """A chain crossing an unauthorized successor must be denied, not silently followed."""
        with tempfile.TemporaryDirectory() as tmpdir:
            sample = Path(tmpdir) / "sample_data"
            sample.mkdir()
            budget = dict(self.clauses[0])
            budget.update(
                {
                    "clause_id": "PUB-OLD-9.9.9",
                    "clause_code": "9.9.9",
                    "status": "SUPERSEDED",
                    "eff_from": "2015-01-01T00:00:00Z",
                    "eff_to": "2025-01-01T00:00:00Z",
                    "supersedes_id": None,
                    "clearance_level": "PUBLIC_CODE",
                    "brigade_scope": "*",
                    "battalion_scope": "*",
                }
            )
            secret = dict(self.clauses[0])
            secret.update(
                {
                    "clause_id": "NB-SECRET-9.9.9",
                    "clause_code": "9.9.9",
                    "status": "ACTIVE",
                    "eff_from": "2025-01-01T00:00:00Z",
                    "eff_to": None,
                    "supersedes_id": "PUB-OLD-9.9.9",
                    "clearance_level": "CLASSIFIED_SITE",
                    "brigade_scope": "NB-ZHIDUI-02",
                    "battalion_scope": "BL-DADUI-02",
                }
            )
            rows = [budget, secret, dict(self.clauses[0])]
            (sample / "fire_code_clauses.json").write_text(
                json.dumps(rows, ensure_ascii=False), encoding="utf-8"
            )
            router = create_app(db_path=Path(tmpdir) / "aclchain.db", sample_dir=sample)
            code, body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/ask",
                {
                    "query": "按9.9.9核查继任条文",
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "XH-DADUI-01",
                    "role": "FIELD_INSPECTOR",
                    "query_time": "2026-12-06T10:00:00Z",
                },
            )
            self.assertEqual(code, 403)
            self.assertEqual(body["reason_code"], "SUPERSESSION_SUCCESSOR_ACL_DENIED")


class TestRefuseReviseRetiredClause(unittest.TestCase):
    """Revising a REVOKED/SUPERSEDED clause must be refused, preserving the chain."""

    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.store = FireWalStore(db_path=Path(self.tmpdir.name) / "retire.db", config_dir=CONFIG_DIR)
        self.store.ensure_seeded(sample_dir=SAMPLE_DIR)
        self.db = FireCorpusVersionDbService(store=self.store)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_revise_revoked_clause_refused(self) -> None:
        self.db.revoke_clause(
            RevokeClauseRequest(
                expected_revision=1,
                clause_id="GB55037-2022-7.1.4",
                effective_at="2026-05-15T12:00:00Z",
            )
        )
        with self.assertRaises(RetiredClauseRevisionError) as ctx:
            self.db.revise_clause(
                ReviseClauseRequest(
                    expected_revision=2,
                    target_clause_id="GB55037-2022-7.1.4",
                    new_clause_id="GB55037-2026-7.1.4-R2",
                    new_version_tag="2026.r2",
                    new_raw_text="不应发布的废止条文修订",
                    effective_at="2026-06-01T00:00:00Z",
                )
            )
        self.assertEqual(ctx.exception.reason_code, "REVISE_RETIRED_CLAUSE_REJECTED")
        # Revision untouched and clause still revoked.
        self.assertEqual(self.store.get_meta()["revision"], 2)
        revoked = next(c for c in self.store.load_all_clauses() if c["clause_id"] == "GB55037-2022-7.1.4")
        self.assertEqual(revoked["status"], "REVOKED")

    def test_revise_already_superseded_clause_refused_and_chain_preserved(self) -> None:
        self.db.revise_clause(
            ReviseClauseRequest(
                expected_revision=1,
                target_clause_id="GB55037-2022-4.1.4",
                new_clause_id="GB55037-2026-4.1.4-R2",
                new_version_tag="2026.r2",
                new_raw_text="修订后的防火分区条文",
                effective_at="2026-06-01T00:00:00Z",
            )
        )
        # Original is now SUPERSEDED; revising it again would sever the chain.
        with self.assertRaises(RetiredClauseRevisionError):
            self.db.revise_clause(
                ReviseClauseRequest(
                    expected_revision=2,
                    target_clause_id="GB55037-2022-4.1.4",
                    new_clause_id="GB55037-2026-4.1.4-R3",
                    new_version_tag="2026.r3",
                    new_raw_text="错误地在已替代版本上再修订",
                    effective_at="2026-07-01T00:00:00Z",
                )
            )
        self.assertEqual(self.store.get_meta()["revision"], 2)
        successor = next(c for c in self.store.load_all_clauses() if c["clause_id"] == "GB55037-2026-4.1.4-R2")
        self.assertEqual(successor["supersedes_id"], "GB55037-2022-4.1.4")
        self.assertEqual(successor["status"], "ACTIVE")

    def test_revise_current_active_clause_still_allowed(self) -> None:
        self.db.revise_clause(
            ReviseClauseRequest(
                expected_revision=1,
                target_clause_id="GB55037-2022-4.1.4",
                new_clause_id="GB55037-2026-4.1.4-R2",
                new_version_tag="2026.r2",
                new_raw_text="修订后的防火分区条文",
                effective_at="2026-06-01T00:00:00Z",
            )
        )
        # Revising the *new current* version is allowed and extends the chain.
        self.db.revise_clause(
            ReviseClauseRequest(
                expected_revision=2,
                target_clause_id="GB55037-2026-4.1.4-R2",
                new_clause_id="GB55037-2026-4.1.4-R3",
                new_version_tag="2026.r3",
                new_raw_text="再次修订后的防火分区条文",
                effective_at="2026-07-01T00:00:00Z",
            )
        )
        chain = resolve_supersession_chain(
            tuple(self.store.load_all_clauses()),
            "GB55037-2022-4.1.4",
            "2026-12-06T10:00:00Z",
        )
        self.assertEqual(chain.terminal_clause_id, "GB55037-2026-4.1.4-R3")
        self.assertEqual(
            [s.clause_id for s in chain.steps],
            ["GB55037-2022-4.1.4", "GB55037-2026-4.1.4-R2", "GB55037-2026-4.1.4-R3"],
        )


if __name__ == "__main__":
    unittest.main()
