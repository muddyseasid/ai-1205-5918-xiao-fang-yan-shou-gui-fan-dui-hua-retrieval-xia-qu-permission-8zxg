"""Typed contracts for optimistic-locking corpus revisions, revocations, and rollbacks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ReviseClauseRequest:
    """Optimistic-locked request to publish a revised fire clause version."""

    expected_revision: int
    target_clause_id: str
    new_clause_id: str
    new_version_tag: str
    new_raw_text: str
    effective_at: str
    eff_to: str | None = None
    actor: str = "system-editor"
    reason: str = "规范条文修订"

    def validate(self) -> None:
        if self.expected_revision < 0:
            raise ValueError("expected_revision must be non-negative")
        if not self.target_clause_id.strip():
            raise ValueError("target_clause_id must be non-empty")
        if not self.new_clause_id.strip():
            raise ValueError("new_clause_id must be non-empty")
        if not self.new_raw_text.strip():
            raise ValueError("new_raw_text must be non-empty")
        if not self.effective_at.strip():
            raise ValueError("effective_at must be non-empty")


@dataclass(frozen=True)
class RevokeClauseRequest:
    """Optimistic-locked request to revoke an active or obsolete fire clause."""

    expected_revision: int
    clause_id: str
    effective_at: str
    actor: str = "system-supervisor"
    reason: str = "条文废止失效"

    def validate(self) -> None:
        if self.expected_revision < 0:
            raise ValueError("expected_revision must be non-negative")
        if not self.clause_id.strip():
            raise ValueError("clause_id must be non-empty")
        if not self.effective_at.strip():
            raise ValueError("effective_at must be non-empty")


@dataclass(frozen=True)
class RollbackVersionRequest:
    """Optimistic-locked request to restore corpus clauses from a historical snapshot revision."""

    expected_revision: int
    target_revision: int
    actor: str = "system-supervisor"
    reason: str = "版本回退"

    def validate(self) -> None:
        if self.expected_revision < 0 or self.target_revision <= 0:
            raise ValueError("revision numbers must be valid positive targets")


@dataclass(frozen=True)
class CorpusMutationResult:
    """Result of an atomic corpus revision, revocation, or rollback with broadcast stats."""

    action: str
    from_revision: int
    to_revision: int
    previous_config_hash: str
    new_config_hash: str
    affected_clause_id: str
    notified_modules: tuple[str, ...]
    reason_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "action": self.action,
            "from_revision": self.from_revision,
            "to_revision": self.to_revision,
            "previous_config_hash": self.previous_config_hash,
            "new_config_hash": self.new_config_hash,
            "affected_clause_id": self.affected_clause_id,
            "notified_modules": list(self.notified_modules),
            "reason_code": self.reason_code,
        }
