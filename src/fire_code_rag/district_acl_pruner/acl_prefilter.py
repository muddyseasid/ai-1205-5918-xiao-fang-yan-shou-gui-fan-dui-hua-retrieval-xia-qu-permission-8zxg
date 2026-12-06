"""Pre-retrieval ACL policy evaluation and config-hash bound permission index."""

from __future__ import annotations

from typing import Any

from ..core import AclViolationError, ConfigHashMismatchError
from .contracts import AclPruneDecision, AclPruneResult, InspectorPrincipal


def clearance_rank(level: str, policies: dict[str, Any]) -> int:
    """Map clearance tier name to comparable integer rank."""
    levels: list[str] = policies.get("clearance_levels", ["NONE", "PUBLIC_CODE", "LOCAL_DETAIL", "CLASSIFIED_SITE"])
    if level not in levels:
        raise AclViolationError(f"Unknown clearance level: {level}")
    return levels.index(level)


def evaluate_clause_acl(
    principal: InspectorPrincipal,
    clause: dict[str, Any],
    policies: dict[str, Any],
) -> AclPruneDecision:
    """Evaluate jurisdiction scope and secrecy tier for a single fire-code clause."""
    roles_cfg = policies.get("roles", {})
    if principal.role not in roles_cfg:
        raise AclViolationError(f"Unknown inspector role: {principal.role}")

    role_spec = roles_cfg[principal.role]
    max_clearance = role_spec["max_clearance"]
    allow_cross_battalion = bool(role_spec.get("allow_cross_battalion", False))

    clause_id = clause["clause_id"]
    clause_clearance = clause.get("clearance_level", "PUBLIC_CODE")
    brigade_scope = clause.get("brigade_scope", "*")
    battalion_scope = clause.get("battalion_scope", "*")

    if clearance_rank(clause_clearance, policies) > clearance_rank(max_clearance, policies):
        return AclPruneDecision(
            clause_id=clause_id,
            allowed=False,
            reason_code="PRUNED_CLEARANCE_INSUFFICIENT",
            clearance_level=clause_clearance,
            brigade_scope=brigade_scope,
            battalion_scope=battalion_scope,
        )

    if brigade_scope != "*" and brigade_scope != principal.brigade_id:
        return AclPruneDecision(
            clause_id=clause_id,
            allowed=False,
            reason_code="PRUNED_BRIGADE_MISMATCH",
            clearance_level=clause_clearance,
            brigade_scope=brigade_scope,
            battalion_scope=battalion_scope,
        )

    if battalion_scope != "*" and battalion_scope != principal.battalion_id and not allow_cross_battalion:
        return AclPruneDecision(
            clause_id=clause_id,
            allowed=False,
            reason_code="PRUNED_BATTALION_MISMATCH",
            clearance_level=clause_clearance,
            brigade_scope=brigade_scope,
            battalion_scope=battalion_scope,
        )

    return AclPruneDecision(
        clause_id=clause_id,
        allowed=True,
        reason_code="PERMITTED",
        clearance_level=clause_clearance,
        brigade_scope=brigade_scope,
        battalion_scope=battalion_scope,
    )


class ConfigBoundAclCache:
    """Caches precomputed clause ACL attributes keyed by corpus config_hash."""

    def __init__(self) -> None:
        self.cached_config_hash: str = ""
        self.cached_clauses: tuple[dict[str, Any], ...] = ()
        self.invalidations: int = 0

    def is_valid_for(self, active_config_hash: str) -> bool:
        return bool(self.cached_config_hash) and self.cached_config_hash == active_config_hash

    def invalidate(self) -> None:
        self.cached_config_hash = ""
        self.cached_clauses = ()
        self.invalidations += 1

    def refresh(self, config_hash: str, clauses: list[dict[str, Any]]) -> None:
        self.cached_config_hash = config_hash
        self.cached_clauses = tuple(clauses)


def run_pre_retrieval_prune(
    principal: InspectorPrincipal,
    clauses: tuple[dict[str, Any], ...],
    policies: dict[str, Any],
    active_config_hash: str,
    expected_config_hash: str = "",
) -> AclPruneResult:
    """Prune unauthorized clauses BEFORE retrieval scoring, rejecting stale config hashes."""
    if expected_config_hash and active_config_hash and expected_config_hash != active_config_hash:
        raise ConfigHashMismatchError(expected_config_hash, active_config_hash)

    authorized_ids: list[str] = []
    authorized_rows: list[dict[str, Any]] = []
    decisions: list[AclPruneDecision] = []
    pruned_jurisdiction = 0
    pruned_secrecy = 0

    for clause in clauses:
        decision = evaluate_clause_acl(principal, clause, policies)
        decisions.append(decision)
        if decision.allowed:
            authorized_ids.append(clause["clause_id"])
            authorized_rows.append(clause)
        elif decision.reason_code == "PRUNED_CLEARANCE_INSUFFICIENT":
            pruned_secrecy += 1
        else:
            pruned_jurisdiction += 1

    return AclPruneResult(
        principal=principal,
        config_hash=active_config_hash,
        authorized_clause_ids=tuple(authorized_ids),
        authorized_clauses=tuple(authorized_rows),
        decisions=tuple(decisions),
        total_clauses=len(clauses),
        pruned_by_jurisdiction=pruned_jurisdiction,
        pruned_by_secrecy=pruned_secrecy,
        pre_filter_enforced=True,
        reason_code="OK" if authorized_ids else "EMPTY_AUTHORIZED_CORPUS",
    )
