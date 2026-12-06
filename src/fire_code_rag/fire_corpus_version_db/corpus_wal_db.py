"""SQLite WAL BEGIN IMMEDIATE optimistic-locking mutations for fire-code corpus versions."""

from __future__ import annotations

import json
from typing import Any

from ..code_revision_chain.contracts import OverlapConflict
from ..core import (
    FireRagError,
    FireWalStore,
    OverlapRevisionError,
    RetiredClauseRevisionError,
    StaleRevisionError,
    compute_config_hash,
    utc_now_iso,
)
from .contracts import (
    ReviseClauseRequest,
    RevokeClauseRequest,
    RollbackVersionRequest,
)


def _load_clauses_inside_tx(conn: Any) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM clause_versions ORDER BY clause_id ASC").fetchall()
    clauses: list[dict[str, Any]] = []
    for row in rows:
        clauses.append(
            {
                "clause_id": row["clause_id"],
                "clause_code": row["clause_code"],
                "standard_code": row["standard_code"],
                "standard_title": row["standard_title"],
                "version_tag": row["version_tag"],
                "status": row["status"],
                "eff_from": row["eff_from"],
                "eff_to": row["eff_to"],
                "supersedes_id": row["supersedes_id"],
                "brigade_scope": row["brigade_scope"],
                "battalion_scope": row["battalion_scope"],
                "clearance_level": row["clearance_level"],
                "building_categories": json.loads(row["building_categories_json"]),
                "fire_resistance_grades": json.loads(row["fire_resistance_grades_json"]),
                "keywords": json.loads(row["keywords_json"]),
                "raw_text": row["raw_text"],
            }
        )
    return clauses


def _persist_revision_inside_tx(
    store: FireWalStore,
    conn: Any,
    clauses: list[dict[str, Any]],
    acl_policies: dict[str, Any],
    from_rev: int,
    action: str,
    target_clause_id: str,
    actor: str,
    reason: str,
) -> tuple[int, str]:
    to_rev = from_rev + 1
    new_hash = compute_config_hash(clauses, acl_policies)
    now = utc_now_iso()

    store._write_clauses_in_tx(conn, clauses, revision=to_rev)
    conn.execute(
        "UPDATE corpus_meta SET revision = ?, config_hash = ?, updated_at = ?, note = ? WHERE id = 1",
        (to_rev, new_hash, now, reason),
    )
    conn.execute(
        """
        INSERT INTO corpus_snapshots (revision, config_hash, clauses_json, acl_policies_json, created_at, note)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            to_rev,
            new_hash,
            json.dumps(clauses, ensure_ascii=False),
            json.dumps(acl_policies, ensure_ascii=False),
            now,
            reason,
        ),
    )
    conn.execute(
        """
        INSERT INTO version_events (from_revision, to_revision, action, target_clause_id, config_hash, actor, reason, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (from_rev, to_rev, action, target_clause_id, new_hash, actor, reason, now),
    )
    return to_rev, new_hash


def apply_revise_tx(
    store: FireWalStore,
    request: ReviseClauseRequest,
    overlap_checker: Any,
) -> tuple[int, int, str, str]:
    """Supersede target clause and publish new revision inside WAL BEGIN IMMEDIATE."""
    acl_policies = store.load_acl_policies()
    with store.begin_immediate() as conn:
        meta = conn.execute("SELECT revision, config_hash FROM corpus_meta WHERE id = 1").fetchone()
        if meta is None:
            raise FireRagError("Corpus database is not initialized", reason_code="UNINITIALIZED_DB", status_code=400)
        current_rev = int(meta["revision"])
        prev_hash = str(meta["config_hash"])
        if request.expected_revision != current_rev:
            raise StaleRevisionError(request.expected_revision, current_rev)

        clauses = _load_clauses_inside_tx(conn)
        target_row = next((c for c in clauses if c["clause_id"] == request.target_clause_id), None)
        if target_row is None:
            raise FireRagError(
                f"Target clause {request.target_clause_id} not found",
                reason_code="CLAUSE_NOT_FOUND",
                status_code=404,
            )

        # A REVOKED or already-SUPERSEDED clause is retired: revising it would rewrite
        # historical evidence and could sever the supersession chain.  Refuse publication
        # and leave the original chain untouched.
        if target_row.get("status") == "REVOKED":
            raise RetiredClauseRevisionError(
                f"Clause {request.target_clause_id} is REVOKED and cannot be revised; "
                "historical evidence and supersession chain are preserved"
            )
        if target_row.get("status") == "SUPERSEDED":
            raise RetiredClauseRevisionError(
                f"Clause {request.target_clause_id} is already SUPERSEDED by an existing successor; "
                "revise the current version in the chain instead"
            )

        if any(c["clause_id"] == request.new_clause_id for c in clauses):
            raise FireRagError(
                f"New clause_id {request.new_clause_id} already exists",
                reason_code="DUPLICATE_CLAUSE_ID",
                status_code=409,
            )

        target_row["status"] = "SUPERSEDED"
        target_row["eff_to"] = request.effective_at

        new_clause = {
            **target_row,
            "clause_id": request.new_clause_id,
            "version_tag": request.new_version_tag,
            "status": "ACTIVE",
            "eff_from": request.effective_at,
            "eff_to": request.eff_to,
            "supersedes_id": request.target_clause_id,
            "raw_text": request.new_raw_text,
        }
        clauses.append(new_clause)

        conflicts: list[OverlapConflict] = overlap_checker(clauses)
        if conflicts:
            first = conflicts[0]
            raise OverlapRevisionError(
                f"Revision overlap detected for {first.clause_code}: {first.clause_id_a} vs {first.clause_id_b}"
            )

        to_rev, new_hash = _persist_revision_inside_tx(
            store=store,
            conn=conn,
            clauses=clauses,
            acl_policies=acl_policies,
            from_rev=current_rev,
            action="REVISE",
            target_clause_id=request.new_clause_id,
            actor=request.actor,
            reason=request.reason,
        )
        return current_rev, to_rev, prev_hash, new_hash


def apply_revoke_tx(store: FireWalStore, request: RevokeClauseRequest) -> tuple[int, int, str, str]:
    """Revoke a clause inside WAL BEGIN IMMEDIATE with optimistic revision check."""
    acl_policies = store.load_acl_policies()
    with store.begin_immediate() as conn:
        meta = conn.execute("SELECT revision, config_hash FROM corpus_meta WHERE id = 1").fetchone()
        if meta is None:
            raise FireRagError("Corpus database is not initialized", reason_code="UNINITIALIZED_DB", status_code=400)
        current_rev = int(meta["revision"])
        prev_hash = str(meta["config_hash"])
        if request.expected_revision != current_rev:
            raise StaleRevisionError(request.expected_revision, current_rev)

        clauses = _load_clauses_inside_tx(conn)
        target_row = next((c for c in clauses if c["clause_id"] == request.clause_id), None)
        if target_row is None:
            raise FireRagError(
                f"Clause {request.clause_id} not found",
                reason_code="CLAUSE_NOT_FOUND",
                status_code=404,
            )

        target_row["status"] = "REVOKED"
        target_row["eff_to"] = request.effective_at

        to_rev, new_hash = _persist_revision_inside_tx(
            store=store,
            conn=conn,
            clauses=clauses,
            acl_policies=acl_policies,
            from_rev=current_rev,
            action="REVOKE",
            target_clause_id=request.clause_id,
            actor=request.actor,
            reason=request.reason,
        )
        return current_rev, to_rev, prev_hash, new_hash


def apply_rollback_tx(store: FireWalStore, request: RollbackVersionRequest) -> tuple[int, int, str, str]:
    """Restore corpus clauses from a historical snapshot inside WAL BEGIN IMMEDIATE."""
    with store.begin_immediate() as conn:
        meta = conn.execute("SELECT revision, config_hash FROM corpus_meta WHERE id = 1").fetchone()
        if meta is None:
            raise FireRagError("Corpus database is not initialized", reason_code="UNINITIALIZED_DB", status_code=400)
        current_rev = int(meta["revision"])
        prev_hash = str(meta["config_hash"])
        if request.expected_revision != current_rev:
            raise StaleRevisionError(request.expected_revision, current_rev)

        snap = conn.execute(
            "SELECT clauses_json, acl_policies_json FROM corpus_snapshots WHERE revision = ?",
            (request.target_revision,),
        ).fetchone()
        if snap is None:
            raise FireRagError(
                f"Snapshot revision {request.target_revision} does not exist",
                reason_code="SNAPSHOT_NOT_FOUND",
                status_code=404,
            )

        restored_clauses = json.loads(snap["clauses_json"])
        restored_policies = json.loads(snap["acl_policies_json"])
        to_rev, new_hash = _persist_revision_inside_tx(
            store=store,
            conn=conn,
            clauses=restored_clauses,
            acl_policies=restored_policies,
            from_rev=current_rev,
            action="ROLLBACK",
            target_clause_id=f"rev:{request.target_revision}",
            actor=request.actor,
            reason=request.reason,
        )
        return current_rev, to_rev, prev_hash, new_hash
