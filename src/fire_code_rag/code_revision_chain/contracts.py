"""Typed contracts for half-open revision timelines and overlap conflict detection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class OverlapConflict:
    """Detected overlapping effective window between two versions of the same clause code."""

    clause_code: str
    clause_id_a: str
    clause_id_b: str
    interval_a: str
    interval_b: str
    reason_code: str = "REVISION_INTERVAL_OVERLAP"

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_code": self.clause_code,
            "clause_id_a": self.clause_id_a,
            "clause_id_b": self.clause_id_b,
            "interval_a": self.interval_a,
            "interval_b": self.interval_b,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class RevisionLineageNode:
    """Audit record describing a clause's effective state at query_time."""

    clause_id: str
    clause_code: str
    standard_code: str
    version_tag: str
    status: str
    eff_from: str
    eff_to: str | None
    supersedes_id: str | None
    effective_at_query: bool
    exclusion_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "clause_code": self.clause_code,
            "standard_code": self.standard_code,
            "version_tag": self.version_tag,
            "status": self.status,
            "eff_from": self.eff_from,
            "eff_to": self.eff_to,
            "supersedes_id": self.supersedes_id,
            "effective_at_query": self.effective_at_query,
            "exclusion_reason": self.exclusion_reason,
        }


@dataclass(frozen=True)
class RevisionFilterRequest:
    """Request to resolve active non-revoked clauses at query_time bound to config_hash."""

    query_time: str
    clauses: tuple[dict[str, Any], ...] | None = None
    allowed_clause_ids: tuple[str, ...] | None = None
    expected_config_hash: str = ""
    strict_overlap: bool = False

    def validate(self) -> None:
        if not self.query_time.strip():
            raise ValueError("query_time must be non-empty ISO-8601 timestamp")


@dataclass(frozen=True)
class RevisionFilterResult:
    """Active clauses at query_time, excluded superseded/revoked clauses, and overlap conflicts."""

    query_time: str
    config_hash: str
    active_clauses: tuple[dict[str, Any], ...]
    active_clause_ids: tuple[str, ...]
    revoked_or_expired_ids: tuple[str, ...]
    lineage: tuple[RevisionLineageNode, ...] = field(default_factory=tuple)
    overlap_conflicts: tuple[OverlapConflict, ...] = field(default_factory=tuple)
    reason_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "query_time": self.query_time,
            "config_hash": self.config_hash,
            "active_clause_ids": list(self.active_clause_ids),
            "revoked_or_expired_ids": list(self.revoked_or_expired_ids),
            "overlap_conflicts": [c.to_dict() for c in self.overlap_conflicts],
            "lineage": [node.to_dict() for node in self.lineage],
            "reason_code": self.reason_code,
        }
