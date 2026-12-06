"""End-to-end integration tests across all 7 modules, CLI subcommands, and live ThreadingHTTPServer."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from fire_code_rag.server import create_app, create_http_server


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SAMPLE_DIR = PROJECT_ROOT / "sample_data"


class TestEndToEndFireCodeRag(unittest.TestCase):
    """End-to-end tests verifying cross-module version propagation, CLI, and live HTTP server."""

    def test_full_multi_turn_workflow_zero_revoked_citations(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            router = create_app(db_path=Path(tmpdir) / "e2e.db", sample_dir=SAMPLE_DIR)
            res = router.ask_pipeline(
                {
                    "session_id": "e2e-hz-01",
                    "query": "请核查该建筑地上防火分区最大允许建筑面积以及消防电梯载重要求。",
                    "history_turns": ["正在验收西湖区某58米一级耐火等级一类高层公共建筑，地上已设自动喷水灭火系统。"],
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "XH-DADUI-01",
                    "role": "FIELD_INSPECTOR",
                    "query_time": "2026-05-15T10:30:00Z",
                }
            )
            self.assertTrue(res["pre_filter_enforced"])
            self.assertTrue(res["grounded_pass"])
            self.assertEqual(res["revoked_citation_count"], 0)
            self.assertGreaterEqual(res["pruned_by_secrecy"], 1)
            self.assertGreaterEqual(res["pruned_by_jurisdiction"], 1)
            cited_ids = {s["cited_clause_id"] for s in res["payload"]["grounding"]["memo_sentences"]}
            self.assertNotIn("GB50016-2014-5.3.1", cited_ids)
            self.assertNotIn("HZ-SECRET-2025-01", cited_ids)

    def test_cross_module_config_hash_propagation_on_revoke_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            router = create_app(db_path=Path(tmpdir) / "prop.db", sample_dir=SAMPLE_DIR)
            # First query populates caches across ACL and revision chain
            first = router.ask_pipeline(
                {
                    "session_id": "prop-1",
                    "query": "核查GB55037 4.1.4地上防火分区建筑面积",
                    "brigade_id": "HZ-ZHIDUI-01",
                    "battalion_id": "XH-DADUI-01",
                    "role": "FIELD_INSPECTOR",
                    "query_time": "2026-05-15T10:00:00Z",
                }
            )
            hash_v1 = first["config_hash"]
            self.assertEqual(router.acl_pruner.cached_config_hash, hash_v1)
            self.assertEqual(router.revision_chain.cached_config_hash, hash_v1)

            # Revoke 4.1.4 -> broadcasts new hash across >=3 modules
            code, rev_body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/corpus/revise",
                {
                    "action": "REVOKE",
                    "expected_revision": 1,
                    "clause_id": "GB55037-2022-4.1.4",
                    "effective_at": "2026-05-15T11:00:00Z",
                    "reason": "e2e-revoke",
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(len(rev_body["notified_modules"]), 3)
            self.assertEqual(router.acl_pruner.cache_invalidations, 1)
            self.assertEqual(router.revision_chain.cache_invalidations, 1)
            self.assertEqual(router.transcripts.cache_invalidations, 1)

            # Re-query using stale v1 config_hash is rejected with 409
            stale_code, stale_body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/ask",
                {
                    "query": "核查4.1.4防火分区",
                    "expected_config_hash": hash_v1,
                },
            )
            self.assertEqual(stale_code, 409)
            self.assertEqual(stale_body["reason_code"], "STALE_CONFIG_HASH_MISMATCH")

            # Re-query with active v2 never cites revoked GB55037-2022-4.1.4
            ok_code, ok_body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/ask",
                {
                    "query": "核查4.1.4防火分区",
                    "query_time": "2026-05-15T11:05:00Z",
                },
            )
            self.assertEqual(ok_code, 200)
            cited_after = {s["cited_clause_id"] for s in ok_body["payload"]["grounding"]["memo_sentences"]}
            self.assertNotIn("GB55037-2022-4.1.4", cited_after)

            # Rollback to rev 1 restores active clause
            rb_code, rb_body = router.dispatch(
                "POST",
                "/api/v1/fire-rag/corpus/rollback",
                {"expected_revision": 2, "target_revision": 1},
            )
            self.assertEqual(rb_code, 200)
            self.assertEqual(rb_body["new_config_hash"], hash_v1)

    def test_live_threading_http_server_ephemeral_port(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            server = create_http_server(host="127.0.0.1", port=0, db_path=Path(tmpdir) / "http.db")
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    health = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(health["status"], "ok")

                with urllib.request.urlopen(f"http://127.0.0.1:{port}/routes", timeout=3) as resp:
                    routes_data = json.loads(resp.read().decode("utf-8"))
                    paths = {r["path"] for r in routes_data["routes"]}
                    self.assertIn("/api/v1/fire-rag/ask", paths)

                ask_req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/v1/fire-rag/ask",
                    data=json.dumps(
                        {
                            "query": "涉密地下指挥所七氟丙烷气体灭火系统泄压口位置要求",
                            "brigade_id": "HZ-ZHIDUI-01",
                            "battalion_id": "XH-DADUI-01",
                            "role": "SENIOR_INSPECTOR",
                            "query_time": "2026-05-15T12:00:00Z",
                        }
                    ).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(ask_req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                    ask_data = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(ask_data["grounded_pass"])
                    self.assertEqual(ask_data["revoked_citation_count"], 0)

                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/api/v1/fire-rag/transcripts/recent?limit=5",
                    timeout=3,
                ) as resp:
                    recent_data = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(recent_data["count"], 1)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

    def test_cli_demo_outputs_valid_json(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "fire_code_rag.cli", "demo"],
            cwd=str(PROJECT_ROOT),
            env={"PYTHONPATH": str(PROJECT_ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["command"], "demo")
        self.assertEqual(data["sessions_processed"], 3)
        self.assertTrue(all(item["revoked_citation_count"] == 0 for item in data["results"]))

    def test_cli_degraded_outputs_valid_json_and_all_traps_pass(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-m", "fire_code_rag.cli", "degraded"],
            cwd=str(PROJECT_ROOT),
            env={"PYTHONPATH": str(PROJECT_ROOT / "src")},
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        self.assertEqual(data["command"], "degraded")
        self.assertTrue(data["guard_45_byte_offset_roundtrip"])
        self.assertEqual(data["guard_23_boundary_active_4_1_4"], ["GB55037-2022-4.1.4"])
        self.assertEqual(data["guard_23_pre_boundary_active_4_1_4"], ["GB50016-2014-5.3.1"])
        self.assertTrue(data["guard_25_strict_rejected"])
        self.assertLess(data["guard_31_extreme_softmax_max_err"], 1e-6)
        self.assertEqual(data["guard_43_empty_acl_status"], "EMPTY_AUTHORIZED_CORPUS")
        self.assertTrue(data["guard_44_ood_rejected"])
        self.assertTrue(data["guard_26_stale_revision_rejected"])
        self.assertEqual(len(data["guard_54_notified_modules"]), 3)

    def test_router_returns_404_on_unknown_route(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            router = create_app(db_path=Path(tmpdir) / "404.db", sample_dir=SAMPLE_DIR)
            code, body = router.dispatch("GET", "/api/v1/fire-rag/unknown")
            self.assertEqual(code, 404)
            self.assertEqual(body["reason_code"], "ROUTE_NOT_FOUND")


if __name__ == "__main__":
    unittest.main()
