"""Structured CLI entrypoint for fire-code RAG demo, degraded edge cases, ask-code, and revoke-clause."""

from __future__ import annotations

import argparse
import json
import tempfile
from decimal import Decimal, getcontext
from pathlib import Path
from typing import Any

from .code_revision_chain import RevisionFilterRequest
from .core import OverlapRevisionError, StaleRevisionError, default_sample_dir, utc_now_iso
from .fire_corpus_version_db import RevokeClauseRequest
from .server import create_app


def _run_demo(db_path: str | Path | None = None) -> dict[str, Any]:
    """Run multi-turn inspector dialog demo using sample_data/inspector_dialogs.json."""
    sample_dir = default_sample_dir()
    with tempfile.TemporaryDirectory() as tmpdir:
        target_db = Path(db_path) if db_path else Path(tmpdir) / "demo_fire_rag.db"
        router = create_app(db_path=target_db, sample_dir=sample_dir)

        dialogs_path = sample_dir / "inspector_dialogs.json"
        with dialogs_path.open("r", encoding="utf-8") as handle:
            dialogs = json.load(handle)

        session_outputs: list[dict[str, Any]] = []
        for dialog in dialogs:
            history: list[str] = []
            last_result: dict[str, Any] = {}
            for turn in dialog["turns"]:
                utterance = turn["utterance"]
                last_result = router.ask_pipeline(
                    {
                        "session_id": dialog["session_id"],
                        "query": utterance,
                        "history_turns": list(history),
                        "brigade_id": dialog["brigade_id"],
                        "battalion_id": dialog["battalion_id"],
                        "role": dialog["role"],
                        "query_time": dialog["query_time"],
                    }
                )
                history.append(utterance)
            session_outputs.append(
                {
                    "session_id": dialog["session_id"],
                    "rewritten_query": last_result["payload"]["rewrite"]["rewritten_query"],
                    "authorized_count": last_result["authorized_count"],
                    "pruned_by_jurisdiction": last_result["pruned_by_jurisdiction"],
                    "pruned_by_secrecy": last_result["pruned_by_secrecy"],
                    "revoked_citation_count": last_result["revoked_citation_count"],
                    "grounded_pass": last_result["grounded_pass"],
                    "verification_memo": last_result["verification_memo"],
                }
            )

        meta = router.store.get_meta()
        return {
            "command": "demo",
            "corpus_revision": meta["revision"],
            "config_hash": meta["config_hash"],
            "sessions_processed": len(session_outputs),
            "results": session_outputs,
        }


def _run_degraded(db_path: str | Path | None = None) -> dict[str, Any]:
    """Run all degraded/dirty edge cases from sample_data/dirty_fire_acl_cases.json."""
    sample_dir = default_sample_dir()
    with tempfile.TemporaryDirectory() as tmpdir:
        target_db = Path(db_path) if db_path else Path(tmpdir) / "degraded_fire_rag.db"
        router = create_app(db_path=target_db, sample_dir=sample_dir)

        dirty_path = sample_dir / "dirty_fire_acl_cases.json"
        with dirty_path.open("r", encoding="utf-8") as handle:
            dirty = json.load(handle)

        # 1. Fullwidth / Emoji / Combining char UTF-8 byte offsets
        offset_case = dirty["offset_cases"][0]
        offset_res = router.rewriter.rewrite(
            __import__("fire_code_rag.fire_dialog_rewriter", fromlist=["DialogRewriteRequest"]).DialogRewriteRequest(
                session_id=offset_case["case_id"],
                utterance=offset_case["utterance"],
                history_turns=tuple(offset_case["history"]),
            )
        )
        raw_bytes = offset_case["utterance"].encode("utf-8")
        roundtrip_ok = all(
            raw_bytes[s.orig_byte_start : s.orig_byte_end].decode("utf-8") == s.raw_substring
            for s in offset_res.entity_spans
        )

        # 2. Half-open boundary [eff_from, eff_to)
        boundary_case = dirty["interval_cases"][0]
        all_clauses = tuple(router.store.load_all_clauses())
        at_boundary = router.revision_chain.filter_effective(
            RevisionFilterRequest(query_time=boundary_case["boundary_timestamp"], clauses=all_clauses)
        )
        before_boundary = router.revision_chain.filter_effective(
            RevisionFilterRequest(query_time=boundary_case["pre_boundary_timestamp"], clauses=all_clauses)
        )

        # 3. Overlapping revision conflict detection
        overlap_case = dirty["interval_cases"][1]
        conflicts = router.revision_chain.check_overlaps(overlap_case["conflicting_versions"])
        overlap_rejected = False
        try:
            router.revision_chain.filter_effective(
                RevisionFilterRequest(
                    query_time="2025-11-01T00:00:00Z",
                    clauses=tuple(overlap_case["conflicting_versions"]),
                    strict_overlap=True,
                )
            )
        except OverlapRevisionError:
            overlap_rejected = True

        # 4. Extreme +/-500 logits Softmax parity vs Decimal
        logits_case = dirty["numerical_and_empty_cases"][0]["logits"]
        probs = router.retriever.softmax(logits_case)
        getcontext().prec = 50
        max_l = max(logits_case)
        dec_exps = [Decimal(str(x - max_l)).exp() for x in logits_case]
        dec_sum = sum(dec_exps)
        max_err = max(abs(p - float(d / dec_sum)) for p, d in zip(probs, dec_exps))

        # 5. Empty authorized corpus safe handling
        empty_case = dirty["numerical_and_empty_cases"][1]
        empty_res = router.ask_pipeline(
            {
                "session_id": empty_case["case_id"],
                "query": empty_case["query"],
                "brigade_id": empty_case["brigade_id"],
                "battalion_id": empty_case["battalion_id"],
                "role": empty_case["role"],
                "query_time": "2026-05-15T12:00:00Z",
            }
        )

        # 6. OOD query free-energy rejection
        ood_case = dirty["numerical_and_empty_cases"][2]
        ood_res = router.ask_pipeline(
            {
                "session_id": ood_case["case_id"],
                "query": ood_case["query"],
                "brigade_id": ood_case["brigade_id"],
                "battalion_id": ood_case["battalion_id"],
                "role": ood_case["role"],
                "query_time": "2026-05-15T12:05:00Z",
            }
        )

        # 7.  & Optimistic lock stale revision rejection & hash broadcast on revoke
        conc_case = dirty["concurrency_and_hash_cases"]
        stale_rejected = False
        try:
            router.version_db.revoke_clause(
                RevokeClauseRequest(
                    expected_revision=int(conc_case["stale_expected_revision"]),
                    clause_id=conc_case["target_revise_clause_id"],
                    effective_at="2026-05-15T12:10:00Z",
                )
            )
        except StaleRevisionError:
            stale_rejected = True

        active_rev = router.store.get_meta()["revision"]
        revoke_res = router.version_db.revoke_clause(
            RevokeClauseRequest(
                expected_revision=active_rev,
                clause_id=conc_case["target_revise_clause_id"],
                effective_at="2026-05-15T12:10:00Z",
                reason="degraded-test-revoke",
            )
        )

        return {
            "command": "degraded",
            "guard_45_byte_offset_roundtrip": roundtrip_ok,
            "guard_23_boundary_active_4_1_4": [
                cid for cid in at_boundary.active_clause_ids if "4.1.4" in cid or "5.3.1" in cid
            ],
            "guard_23_pre_boundary_active_4_1_4": [
                cid for cid in before_boundary.active_clause_ids if "4.1.4" in cid or "5.3.1" in cid
            ],
            "guard_25_overlap_conflicts": len(conflicts),
            "guard_25_strict_rejected": overlap_rejected,
            "guard_31_extreme_softmax_max_err": max_err,
            "guard_43_empty_acl_status": empty_res["status_code"],
            "guard_44_ood_rejected": ood_res["ood_rejected"],
            "guard_44_ood_status": ood_res["status_code"],
            "guard_26_stale_revision_rejected": stale_rejected,
            "guard_54_notified_modules": list(revoke_res.notified_modules),
            "guard_54_new_config_hash": revoke_res.new_config_hash,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fire-code-rag", description="Fire inspection RAG CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run normal multi-turn inspector demo")
    p_demo.add_argument("--db-path", default=None)

    p_deg = sub.add_parser("degraded", help="Run dirty/degraded edge-case verification")
    p_deg.add_argument("--db-path", default=None)

    p_ask = sub.add_parser("ask-code", help="Query fire code specifications with ACL pre-pruning")
    p_ask.add_argument("--query", required=True)
    p_ask.add_argument("--session-id", default="cli-session")
    p_ask.add_argument("--brigade", default="HZ-ZHIDUI-01")
    p_ask.add_argument("--battalion", default="XH-DADUI-01")
    p_ask.add_argument("--role", default="FIELD_INSPECTOR")
    p_ask.add_argument("--query-time", default=None)
    p_ask.add_argument("--review-time", default=None, help="复核时刻（默认取 query-time）")
    p_ask.add_argument("--acceptance-date", default=None, help="原验收日期（复盘时必填）")
    p_ask.add_argument("--retro-review", action="store_true", help="显式标记为旧楼复盘")
    p_ask.add_argument("--history-json", default="[]")
    p_ask.add_argument("--db-path", default=None)

    p_rev = sub.add_parser("revoke-clause", help="Revoke a fire code clause with optimistic lock")
    p_rev.add_argument("--clause-id", required=True)
    p_rev.add_argument("--expected-revision", type=int, required=True)
    p_rev.add_argument("--effective-at", default=None)
    p_rev.add_argument("--reason", default="CLI条文废止")
    p_rev.add_argument("--db-path", default=None)

    args = parser.parse_args(argv)

    if args.command == "demo":
        print(json.dumps(_run_demo(args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "degraded":
        print(json.dumps(_run_degraded(args.db_path), ensure_ascii=False, indent=2))
        return 0

    if args.command == "ask-code":
        router = create_app(db_path=args.db_path)
        history = json.loads(args.history_json)
        res = router.ask_pipeline(
            {
                "session_id": args.session_id,
                "query": args.query,
                "history_turns": history,
                "brigade_id": args.brigade,
                "battalion_id": args.battalion,
                "role": args.role,
                "query_time": args.query_time or utc_now_iso(),
                "review_time": args.review_time or args.query_time or utc_now_iso(),
                "acceptance_date": args.acceptance_date or "",
                "retro_review": bool(args.retro_review),
            }
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "revoke-clause":
        router = create_app(db_path=args.db_path)
        res = router.version_db.revoke_clause(
            RevokeClauseRequest(
                expected_revision=args.expected_revision,
                clause_id=args.clause_id,
                effective_at=args.effective_at or utc_now_iso(),
                reason=args.reason,
            )
        )
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
