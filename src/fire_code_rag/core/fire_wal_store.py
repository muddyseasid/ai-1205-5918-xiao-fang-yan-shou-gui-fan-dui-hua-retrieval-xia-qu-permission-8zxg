"""SQLite WAL storage, optimistic version control, config hashing, and atomic JSON helpers."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

REASON_OK = "OK"
REASON_STALE_REVISION = "STALE_REVISION_CONFLICT"
REASON_HASH_MISMATCH = "STALE_CONFIG_HASH_MISMATCH"
REASON_OVERLAP_INTERVAL = "REVISION_INTERVAL_OVERLAP"
REASON_EMPTY_CORPUS = "EMPTY_AUTHORIZED_CORPUS"
REASON_OOD_REJECTED = "OOD_OUT_OF_DOMAIN"
REASON_SPAN_MISMATCH = "GROUNDING_SPAN_MISMATCH"
REASON_REVOKED_CITED = "GROUNDING_REVOKED_CLAUSE_CITED"
REASON_ACL_DENIED = "ACL_JURISDICTION_DENIED"

# Acceptance-date deliberation and supersession-chain reason codes
REASON_ACCEPTANCE_DATE_REQUIRED = "ACCEPTANCE_DATE_REQUIRED"
REASON_INVALID_ACCEPTANCE_DATE = "INVALID_ACCEPTANCE_DATE"
REASON_ACCEPTANCE_DATE_IN_FUTURE = "ACCEPTANCE_DATE_IN_FUTURE"
REASON_STALE_ACCEPTANCE_DATE = "STALE_ACCEPTANCE_DATE_FOR_NEW_ACCEPTANCE"
REASON_ACCEPTANCE_DATE_CONFLICT = "ACCEPTANCE_DATE_PHRASING_CONFLICT"
REASON_NO_VERSION_AT_ACCEPTANCE = "NO_VERSION_EFFECTIVE_AT_ACCEPTANCE_DATE"
REASON_AMBIGUOUS_ACCEPTANCE_DATE = "AMBIGUOUS_ACCEPTANCE_DATE_USES_CURRENT_VERSION"
REASON_SUPERSESSION_ACL_DENIED = "SUPERSESSION_SUCCESSOR_ACL_DENIED"
REASON_SUPERSESSION_TERMINAL_REVOKED = "SUPERSESSION_TERMINAL_REVOKED"
REASON_SUPERSESSION_TERMINAL_NOT_EFFECTIVE = "SUPERSESSION_TERMINAL_NOT_EFFECTIVE"
REASON_REVISE_RETIRED = "REVISE_RETIRED_CLAUSE_REJECTED"


class FireRagError(Exception):
    """Base domain error carrying a structured reason code and HTTP status hint."""

    def __init__(self, message: str, reason_code: str = REASON_OK, status_code: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.reason_code = reason_code
        self.status_code = status_code


class StaleRevisionError(FireRagError):
    """Raised when an optimistic-lock revision expectation is stale."""

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"Expected revision {expected} does not match active revision {actual}",
            reason_code=REASON_STALE_REVISION,
            status_code=409,
        )
        self.expected = expected
        self.actual = actual


class ConfigHashMismatchError(FireRagError):
    """Raised when a downstream module uses a stale corpus config_hash."""

    def __init__(self, provided_hash: str, active_hash: str) -> None:
        super().__init__(
            f"Stale config_hash {provided_hash} != active {active_hash}",
            reason_code=REASON_HASH_MISMATCH,
            status_code=409,
        )
        self.provided_hash = provided_hash
        self.active_hash = active_hash


class OverlapRevisionError(FireRagError):
    """Raised when clause effective intervals overlap illegally."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_OVERLAP_INTERVAL, status_code=409)


class AclViolationError(FireRagError):
    """Raised on invalid jurisdiction or clearance policy configuration."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_ACL_DENIED, status_code=403)


class AcceptanceDateError(FireRagError):
    """Raised when an acceptance/retro-review date cannot be adjudicated safely."""

    def __init__(self, message: str, reason_code: str = REASON_INVALID_ACCEPTANCE_DATE, status_code: int = 400) -> None:
        super().__init__(message, reason_code=reason_code, status_code=status_code)
        self.reason_code_value = reason_code


class SupersessionAclDeniedError(FireRagError):
    """Raised when a successor clause in the supersession chain is not authorized."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_SUPERSESSION_ACL_DENIED, status_code=403)


class RetiredClauseRevisionError(FireRagError):
    """Raised when trying to revise a revoked or already-superseded clause."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_REVISE_RETIRED, status_code=409)


class EmptyCorpusError(FireRagError):
    """Raised when caller explicitly requires non-empty authorized corpus."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_EMPTY_CORPUS, status_code=200)


class OodRejectedError(FireRagError):
    """Raised when an out-of-domain query fails free-energy gate."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason_code=REASON_OOD_REJECTED, status_code=200)


def utc_now_iso() -> str:
    """Return current UTC timestamp formatted with Z suffix."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def project_root() -> Path:
    """Resolve repository root directory from package location."""
    return Path(__file__).resolve().parents[3]


def default_config_dir() -> Path:
    """Return default configs directory, respecting FIRE_RAG_CONFIG_DIR."""
    env_dir = os.environ.get("FIRE_RAG_CONFIG_DIR")
    return Path(env_dir) if env_dir else project_root() / "configs"


def default_sample_dir() -> Path:
    """Return default sample_data directory, respecting FIRE_RAG_SAMPLE_DIR."""
    env_dir = os.environ.get("FIRE_RAG_SAMPLE_DIR")
    return Path(env_dir) if env_dir else project_root() / "sample_data"


def default_db_path() -> Path:
    """Return SQLite database path from FIRE_RAG_DB_PATH or local fallback."""
    env_db = os.environ.get("FIRE_RAG_DB_PATH")
    if env_db:
        return Path(env_db)
    return project_root() / "var" / "fire_code_rag.db"


def atomic_write_json(target_path: str | Path, payload: Any) -> Path:
    """Write JSON deterministically to a temp file and replace atomically."""
    dest = Path(target_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    serialized = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(serialized)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return dest


def compute_config_hash(clauses: list[dict[str, Any]], acl_policies: dict[str, Any]) -> str:
    """Compute canonical SHA-256 digest over corpus clauses and ACL policies."""
    normalized_clauses = sorted(
        (
            {
                "clause_id": c["clause_id"],
                "clause_code": c["clause_code"],
                "version_tag": c["version_tag"],
                "status": c["status"],
                "eff_from": c["eff_from"],
                "eff_to": c["eff_to"],
                "brigade_scope": c["brigade_scope"],
                "battalion_scope": c["battalion_scope"],
                "clearance_level": c["clearance_level"],
                "raw_text": c["raw_text"],
            }
            for c in clauses
        ),
        key=lambda item: (item["clause_id"], item["eff_from"]),
    )
    canonical = json.dumps(
        {"clauses": normalized_clauses, "acl_policies": acl_policies},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


class FireWalStore:
    """SQLite WAL storage managing corpus versions, ACL policy snapshots, and transcripts."""

    def __init__(self, db_path: str | Path | None = None, config_dir: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else default_db_path()
        self.config_dir = Path(config_dir) if config_dir else default_config_dir()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def connect(self) -> sqlite3.Connection:
        """Open a SQLite connection configured for WAL concurrency."""
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def begin_immediate(self) -> Iterator[sqlite3.Connection]:
        """Acquire an immediate SQLite write lock for optimistic concurrency transactions."""
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self.connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS corpus_meta (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    revision INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS clause_versions (
                    clause_id TEXT PRIMARY KEY,
                    clause_code TEXT NOT NULL,
                    standard_code TEXT NOT NULL,
                    standard_title TEXT NOT NULL,
                    version_tag TEXT NOT NULL,
                    status TEXT NOT NULL,
                    eff_from TEXT NOT NULL,
                    eff_to TEXT,
                    supersedes_id TEXT,
                    brigade_scope TEXT NOT NULL,
                    battalion_scope TEXT NOT NULL,
                    clearance_level TEXT NOT NULL,
                    building_categories_json TEXT NOT NULL,
                    fire_resistance_grades_json TEXT NOT NULL,
                    keywords_json TEXT NOT NULL,
                    raw_text TEXT NOT NULL,
                    corpus_revision INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS corpus_snapshots (
                    revision INTEGER PRIMARY KEY,
                    config_hash TEXT NOT NULL,
                    clauses_json TEXT NOT NULL,
                    acl_policies_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    note TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS version_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    from_revision INTEGER NOT NULL,
                    to_revision INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    target_clause_id TEXT NOT NULL,
                    config_hash TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS transcript_ledger (
                    transcript_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    brigade_id TEXT NOT NULL,
                    battalion_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    corpus_revision INTEGER NOT NULL,
                    config_hash TEXT NOT NULL,
                    status_code TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
        finally:
            conn.close()

    def load_defaults_config(self) -> dict[str, Any]:
        """Read retrieval, grounding, and WAL defaults JSON."""
        path = self.config_dir / "fire_code_defaults.json"
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def load_acl_policies(self) -> dict[str, Any]:
        """Read brigade/battalion hierarchy and clearance policy JSON."""
        path = self.config_dir / "fire_acl_policies.json"
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)

    def is_initialized(self) -> bool:
        """Check whether corpus_meta has been seeded."""
        conn = self.connect()
        try:
            row = conn.execute("SELECT revision FROM corpus_meta WHERE id = 1").fetchone()
            return row is not None
        finally:
            conn.close()

    def ensure_seeded(self, sample_dir: str | Path | None = None) -> dict[str, Any]:
        """Seed database from sample fire clauses if empty and return active meta."""
        if self.is_initialized():
            return self.get_meta()
        sdir = Path(sample_dir) if sample_dir else default_sample_dir()
        clauses_path = sdir / "fire_code_clauses.json"
        with clauses_path.open("r", encoding="utf-8") as handle:
            clauses = json.load(handle)
        acl_policies = self.load_acl_policies()
        return self.seed_clauses(clauses, acl_policies, note="Initial seed from fire_code_clauses.json")

    def seed_clauses(
        self,
        clauses: list[dict[str, Any]],
        acl_policies: dict[str, Any] | None = None,
        note: str = "Initial corpus seed",
    ) -> dict[str, Any]:
        """Populate initial corpus revision=1 atomically if uninitialized."""
        policies = acl_policies if acl_policies is not None else self.load_acl_policies()
        cfg_hash = compute_config_hash(clauses, policies)
        now = utc_now_iso()
        with self.begin_immediate() as conn:
            existing = conn.execute("SELECT revision, config_hash, updated_at, note FROM corpus_meta WHERE id = 1").fetchone()
            if existing is not None:
                return dict(existing)
            self._write_clauses_in_tx(conn, clauses, revision=1)
            conn.execute(
                "INSERT INTO corpus_meta (id, revision, config_hash, updated_at, note) VALUES (1, 1, ?, ?, ?)",
                (cfg_hash, now, note),
            )
            conn.execute(
                """
                INSERT INTO corpus_snapshots (revision, config_hash, clauses_json, acl_policies_json, created_at, note)
                VALUES (1, ?, ?, ?, ?, ?)
                """,
                (
                    cfg_hash,
                    json.dumps(clauses, ensure_ascii=False),
                    json.dumps(policies, ensure_ascii=False),
                    now,
                    note,
                ),
            )
            conn.execute(
                """
                INSERT INTO version_events (from_revision, to_revision, action, target_clause_id, config_hash, actor, reason, created_at)
                VALUES (0, 1, 'SEED', '*', ?, 'system', ?, ?)
                """,
                (cfg_hash, note, now),
            )
        return {"revision": 1, "config_hash": cfg_hash, "updated_at": now, "note": note}

    def _write_clauses_in_tx(self, conn: sqlite3.Connection, clauses: list[dict[str, Any]], revision: int) -> None:
        conn.execute("DELETE FROM clause_versions")
        for clause in clauses:
            conn.execute(
                """
                INSERT INTO clause_versions (
                    clause_id, clause_code, standard_code, standard_title, version_tag,
                    status, eff_from, eff_to, supersedes_id, brigade_scope, battalion_scope,
                    clearance_level, building_categories_json, fire_resistance_grades_json,
                    keywords_json, raw_text, corpus_revision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    clause["clause_id"],
                    clause["clause_code"],
                    clause["standard_code"],
                    clause["standard_title"],
                    clause["version_tag"],
                    clause["status"],
                    clause["eff_from"],
                    clause.get("eff_to"),
                    clause.get("supersedes_id"),
                    clause.get("brigade_scope", "*"),
                    clause.get("battalion_scope", "*"),
                    clause.get("clearance_level", "PUBLIC_CODE"),
                    json.dumps(clause.get("building_categories", []), ensure_ascii=False),
                    json.dumps(clause.get("fire_resistance_grades", []), ensure_ascii=False),
                    json.dumps(clause.get("keywords", []), ensure_ascii=False),
                    clause["raw_text"],
                    revision,
                ),
            )

    def get_meta(self) -> dict[str, Any]:
        """Return active revision and config_hash metadata."""
        conn = self.connect()
        try:
            row = conn.execute("SELECT revision, config_hash, updated_at, note FROM corpus_meta WHERE id = 1").fetchone()
            if row is None:
                return {"revision": 0, "config_hash": "", "updated_at": "", "note": "uninitialized"}
            return dict(row)
        finally:
            conn.close()

    def load_all_clauses(self) -> list[dict[str, Any]]:
        """Load all clause rows regardless of status or effective window."""
        conn = self.connect()
        try:
            rows = conn.execute("SELECT * FROM clause_versions ORDER BY clause_id ASC").fetchall()
            return [self._row_to_clause(row) for row in rows]
        finally:
            conn.close()

    def _row_to_clause(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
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
            "corpus_revision": row["corpus_revision"],
        }

    def list_version_events(self, limit: int = 20) -> list[dict[str, Any]]:
        """Return recent corpus revision events in reverse chronological order."""
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM version_events ORDER BY event_id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def insert_transcript(
        self,
        transcript_id: str,
        session_id: str,
        brigade_id: str,
        battalion_id: str,
        role: str,
        corpus_revision: int,
        config_hash: str,
        status_code: str,
        payload: dict[str, Any],
    ) -> None:
        """Persist an inspection RAG transcript record inside an immediate WAL transaction."""
        now = utc_now_iso()
        with self.begin_immediate() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO transcript_ledger (
                    transcript_id, session_id, brigade_id, battalion_id, role,
                    corpus_revision, config_hash, status_code, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    transcript_id,
                    session_id,
                    brigade_id,
                    battalion_id,
                    role,
                    corpus_revision,
                    config_hash,
                    status_code,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                ),
            )

    def fetch_recent_transcripts(self, limit: int = 20) -> list[dict[str, Any]]:
        """Read recent transcript records."""
        conn = self.connect()
        try:
            rows = conn.execute(
                "SELECT * FROM transcript_ledger ORDER BY rowid DESC LIMIT ?",
                (limit,),
            ).fetchall()
            results: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["payload"] = json.loads(item.pop("payload_json"))
                results.append(item)
            return results
        finally:
            conn.close()
