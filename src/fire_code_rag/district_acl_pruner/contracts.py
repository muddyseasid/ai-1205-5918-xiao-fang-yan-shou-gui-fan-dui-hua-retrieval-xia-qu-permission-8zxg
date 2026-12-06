"""Typed contracts for brigade/battalion jurisdiction ACL pre-pruning."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class InspectorPrincipal:
    """Authenticated fire inspector identity with jurisdiction and clearance tier."""

    brigade_id: str
    battalion_id: str
    role: str = "FIELD_INSPECTOR"
    inspector_id: str = "anonymous"

    def validate(self) -> None:
        if not self.brigade_id.strip():
            raise ValueError("brigade_id must be non-empty")
        if not self.battalion_id.strip():
            raise ValueError("battalion_id must be non-empty")
        if not self.role.strip():
            raise ValueError("role must be non-empty")

    def to_dict(self) -> dict[str, Any]:
        return {
            "brigade_id": self.brigade_id,
            "battalion_id": self.battalion_id,
            "role": self.role,
            "inspector_id": self.inspector_id,
        }


@dataclass(frozen=True)
class AclPruneRequest:
    """Pre-retrieval ACL pruning request bound to corpus config_hash."""

    principal: InspectorPrincipal
    expected_config_hash: str = ""
    clauses: tuple[dict[str, Any], ...] | None = None

    def validate(self) -> None:
        self.principal.validate()


@dataclass(frozen=True)
class AclPruneDecision:
    """Per-clause ACL decision explaining why a clause was permitted or pruned."""

    clause_id: str
    allowed: bool
    reason_code: str
    clearance_level: str
    brigade_scope: str
    battalion_scope: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "allowed": self.allowed,
            "reason_code": self.reason_code,
            "clearance_level": self.clearance_level,
            "brigade_scope": self.brigade_scope,
            "battalion_scope": self.battalion_scope,
        }


@dataclass(frozen=True)
class AclPruneResult:
    """Authorized clause subset and pre-filter audit metrics bound to config_hash."""

    principal: InspectorPrincipal
    config_hash: str
    authorized_clause_ids: tuple[str, ...]
    authorized_clauses: tuple[dict[str, Any], ...]
    decisions: tuple[AclPruneDecision, ...] = field(default_factory=tuple)
    total_clauses: int = 0
    pruned_by_jurisdiction: int = 0
    pruned_by_secrecy: int = 0
    pre_filter_enforced: bool = True
    reason_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "principal": self.principal.to_dict(),
            "config_hash": self.config_hash,
            "authorized_clause_ids": list(self.authorized_clause_ids),
            "total_clauses": self.total_clauses,
            "authorized_count": len(self.authorized_clause_ids),
            "pruned_by_jurisdiction": self.pruned_by_jurisdiction,
            "pruned_by_secrecy": self.pruned_by_secrecy,
            "pre_filter_enforced": self.pre_filter_enforced,
            "reason_code": self.reason_code,
            "decisions": [d.to_dict() for d in self.decisions],
        }
