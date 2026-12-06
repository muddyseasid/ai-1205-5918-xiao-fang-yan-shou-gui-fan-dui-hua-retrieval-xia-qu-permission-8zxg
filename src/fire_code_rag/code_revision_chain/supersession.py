"""Supersession chain traversal from an obsolete clause number to its current successor.

When a query cites an obsolete article number under *current* requirements, retrieval must
follow the ``supersedes_id`` links forward to the version in force today.  Every hop is
gated by the caller's authorized clause set so a chain cannot be used to reach a clause
the principal is not entitled to see (越权).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from ..core import (
    REASON_OK,
    REASON_SUPERSESSION_ACL_DENIED,
    REASON_SUPERSESSION_TERMINAL_NOT_EFFECTIVE,
    REASON_SUPERSESSION_TERMINAL_REVOKED,
)
from .revision_timeline import is_in_half_open_window, parse_utc_timestamp

BARE_CLAUSE_CODE_RE = re.compile(r"(?<![0-9.])(\d+\.\d+\.\d+)(?![0-9.])")
FULL_CLAUSE_ID_RE = re.compile(
    r"([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)*-?\d{4}-\d+(?:\.\d+)+)(?![0-9.])"
)


@dataclass(frozen=True)
class SupersessionStep:
    """One hop of a supersession chain, including authorization and effectiveness state."""

    clause_id: str
    clause_code: str
    standard_code: str
    version_tag: str
    status: str
    eff_from: str
    eff_to: str | None
    effective_at_query: bool
    authorized: bool
    reason_code: str = REASON_OK

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "clause_code": self.clause_code,
            "standard_code": self.standard_code,
            "version_tag": self.version_tag,
            "status": self.status,
            "eff_from": self.eff_from,
            "eff_to": self.eff_to,
            "effective_at_query": self.effective_at_query,
            "authorized": self.authorized,
            "reason_code": self.reason_code,
        }


@dataclass(frozen=True)
class SupersessionChainResult:
    """Resolved supersession chain ending in the clause that governs current requirements."""

    start_clause_id: str
    query_time: str
    steps: tuple[SupersessionStep, ...] = field(default_factory=tuple)
    terminal_clause_id: str = ""
    terminal_authorized: bool = False
    reason_code: str = REASON_OK
    denied_clause_id: str = ""

    @property
    def ok(self) -> bool:
        return self.reason_code == REASON_OK

    def terminal_clause(self, clauses: tuple[dict[str, Any], ...]) -> dict[str, Any] | None:
        for clause in clauses:
            if clause["clause_id"] == self.terminal_clause_id:
                return clause
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_clause_id": self.start_clause_id,
            "query_time": self.query_time,
            "terminal_clause_id": self.terminal_clause_id,
            "terminal_authorized": self.terminal_authorized,
            "reason_code": self.reason_code,
            "denied_clause_id": self.denied_clause_id,
            "steps": [s.to_dict() for s in self.steps],
        }


def _is_citable_snapshot(clause: dict[str, Any], query_time: str, allow_superseded: bool) -> bool:
    """Return True when a clause could ever be cited on the basis date.

    Used for chain as-of traversal; it ignores the stored lifecycle status and only
    requires that the clause's own window covers the date.
    """
    return is_in_half_open_window(clause["eff_from"], clause.get("eff_to"), query_time)


def _clause_effective(clause: dict[str, Any], query_time: str, allow_superseded: bool) -> bool:
    """Return True when a clause is citable at query_time.

    For retro review (``allow_superseded``) a SUPERSEDED row is citable while it is still
    inside its own half-open window; REVOKED rows are never citable.
    """
    if clause.get("status") == "REVOKED":
        return False
    in_window = is_in_half_open_window(clause["eff_from"], clause.get("eff_to"), query_time)
    if allow_superseded:
        return in_window
    return in_window and clause.get("status", "ACTIVE") == "ACTIVE"


def _successors(clauses: list[dict[str, Any]], current_id: str) -> list[dict[str, Any]]:
    """Return every clause that declares it supersedes ``current_id`` (nearest first)."""
    found = [c for c in clauses if c.get("supersedes_id") == current_id and c["clause_id"] != current_id]
    found.sort(key=lambda c: parse_utc_timestamp(c["eff_from"]))
    return found


def resolve_supersession_chain(
    clauses: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    start_clause_id: str,
    query_time: str,
    authorized_clause_ids: tuple[str, ...] | None = None,
    allow_superseded: bool = False,
) -> SupersessionChainResult:
    """Walk ``supersedes_id`` links forward, gating every visited clause on authorization.

    Chain traversal is *as-of* the query date: the successor whose own effective window
    covers the date is followed, even if its stored lifecycle status was later updated to
    ``SUPERSEDED``.  That makes multi-hop chains and retro reviews behave consistently.

    ``authorized_clause_ids=None`` means the caller already pre-pruned the clause list;
    otherwise every visited clause must appear in the authorized set or the chain is
    denied with ``SUPERSESSION_SUCCESSOR_ACL_DENIED`` (越权贯彻).
    """
    clause_list = list(clauses)
    by_id = {c["clause_id"]: c for c in clause_list}
    authorized = set(authorized_clause_ids) if authorized_clause_ids is not None else None

    start = by_id.get(start_clause_id)
    if start is None:
        return SupersessionChainResult(
            start_clause_id=start_clause_id,
            query_time=query_time,
            reason_code="CLAUSE_NOT_FOUND",
        )

    steps: list[SupersessionStep] = []
    visited: set[str] = set()
    current = start

    while True:
        cid = current["clause_id"]
        if cid in visited:
            return SupersessionChainResult(
                start_clause_id=start_clause_id,
                query_time=query_time,
                steps=tuple(steps),
                terminal_clause_id=cid,
                reason_code="SUPERSESSION_CHAIN_CYCLE",
            )
        visited.add(cid)

        authorized_here = authorized is None or cid in authorized
        if not authorized_here:
            steps.append(_step(current, query_time, authorized=False, reason=REASON_SUPERSESSION_ACL_DENIED))
            return SupersessionChainResult(
                start_clause_id=start_clause_id,
                query_time=query_time,
                steps=tuple(steps),
                terminal_clause_id=cid,
                terminal_authorized=False,
                reason_code=REASON_SUPERSESSION_ACL_DENIED,
                denied_clause_id=cid,
            )

        if current.get("status") == "REVOKED":
            steps.append(_step(current, query_time, authorized=True, reason=REASON_SUPERSESSION_TERMINAL_REVOKED))
            return SupersessionChainResult(
                start_clause_id=start_clause_id,
                query_time=query_time,
                steps=tuple(steps),
                terminal_clause_id=cid,
                terminal_authorized=True,
                reason_code=REASON_SUPERSESSION_TERMINAL_REVOKED,
            )

        successors = _successors(clause_list, cid)
        in_window_now = _is_citable_snapshot(current, query_time, allow_superseded)

        if not successors:
            # No successor exists: the terminal is citable if its own window covers the date
            # and it was not revoked (handled above).
            reason = REASON_OK if in_window_now else REASON_SUPERSESSION_TERMINAL_NOT_EFFECTIVE
            steps.append(_step(current, query_time, authorized=True, reason=reason))
            return SupersessionChainResult(
                start_clause_id=start_clause_id,
                query_time=query_time,
                steps=tuple(steps),
                terminal_clause_id=cid,
                terminal_authorized=True,
                reason_code=reason,
            )

        # Prefer the successor that covers the query date.  If none does but this version
        # still covers it (e.g. a future draft exists), stay on the current version.
        covering_successor = next(
            (succ for succ in successors if _is_citable_snapshot(succ, query_time, allow_superseded)),
            None,
        )
        if covering_successor is None and in_window_now:
            steps.append(_step(current, query_time, authorized=True, reason=REASON_OK))
            return SupersessionChainResult(
                start_clause_id=start_clause_id,
                query_time=query_time,
                steps=tuple(steps),
                terminal_clause_id=cid,
                terminal_authorized=True,
                reason_code=REASON_OK,
            )

        steps.append(_step(current, query_time, authorized=True, reason=REASON_OK))
        current = covering_successor if covering_successor is not None else successors[-1]

    return SupersessionChainResult(
        start_clause_id=start_clause_id,
        query_time=query_time,
        steps=tuple(steps),
        reason_code=REASON_OK,
    )


def _step(clause: dict[str, Any], query_time: str, authorized: bool, reason: str) -> SupersessionStep:
    return SupersessionStep(
        clause_id=clause["clause_id"],
        clause_code=clause["clause_code"],
        standard_code=clause["standard_code"],
        version_tag=clause["version_tag"],
        status=clause.get("status", "ACTIVE"),
        eff_from=clause["eff_from"],
        eff_to=clause.get("eff_to"),
        effective_at_query=_clause_effective(clause, query_time, allow_superseded=True),
        authorized=authorized,
        reason_code=reason,
    )


def find_chain_for_clause_code(
    clauses: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    clause_code: str,
    query_time: str,
    authorized_clause_ids: tuple[str, ...] | None = None,
    allow_superseded: bool = False,
) -> SupersessionChainResult | None:
    """Resolve the revision chain for a bare clause number, preferring a version not valid now.

    For a retro review pass ``allow_superseded=True``: the chain then stops at the
    SUPERSEDED version that was in force on the retro basis date.
    """
    candidates = [c for c in clauses if c["clause_code"] == clause_code]
    if not candidates:
        return None
    candidates.sort(key=lambda c: parse_utc_timestamp(c["eff_from"]))
    # Start from the oldest version to walk the full chain; if already current, terminal
    # will be the current version anyway.
    return resolve_supersession_chain(
        clauses=clauses,
        start_clause_id=candidates[0]["clause_id"],
        query_time=query_time,
        authorized_clause_ids=authorized_clause_ids,
        allow_superseded=allow_superseded,
    )


def resolve_successor_for_code(
    clauses: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    clause_code: str,
    query_time: str,
    authorized_clause_ids: tuple[str, ...] | None = None,
) -> SupersessionChainResult | None:
    """Resolve the successor governing *current* requirements for a bare article number.

    Starts from the oldest version of the code and walks the supersession chain forward
    *as of* the query date.  Starting from the oldest version (rather than the newest)
    guarantees an unauthorized intermediate/terminal clause is visited and denied instead
    of being silently skipped in favor of a newer visible version.
    """
    candidates = [
        c for c in clauses
        if c["clause_code"] == clause_code and c.get("status") != "REVOKED"
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda c: parse_utc_timestamp(c["eff_from"]))
    return resolve_supersession_chain(
        clauses=clauses,
        start_clause_id=candidates[0]["clause_id"],
        query_time=query_time,
        authorized_clause_ids=authorized_clause_ids,
    )


def extract_clause_codes(text: str) -> tuple[str, ...]:
    """Extract bare article numbers such as ``4.1.4`` from a rewritten query."""
    codes: list[str] = []
    for match in BARE_CLAUSE_CODE_RE.finditer(text or ""):
        code = match.group(1)
        if code not in codes:
            codes.append(code)
    return tuple(codes)


def _normalize_for_match(text: str) -> str:
    return re.sub(r"[\s\-‐-–—]+", "", text or "").lower()


def extract_clause_ids(text: str) -> tuple[str, ...]:
    """Extract full clause ids such as ``GB55037-2022-4.1.4`` from a rewritten query."""
    ids: list[str] = []
    for match in FULL_CLAUSE_ID_RE.finditer(text or ""):
        cid = match.group(1)
        if cid not in ids:
            ids.append(cid)
    return tuple(ids)


def resolve_mentioned_clause(
    clauses: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    text: str,
    query_time: str,
    authorized_clause_ids: tuple[str, ...] | None = None,
) -> SupersessionChainResult | None:
    """Resolve the supersession chain for the oldest clause id mentioned in ``text``.

    Matching is whitespace/hyphen tolerant, so ``GB50016-2014 5.3.1`` still finds the
    corpus clause ``GB50016-2014-5.3.1`` even when the user splits the standard code from
    the article number.
    """
    clause_list = list(clauses)
    normalized_text = _normalize_for_match(text)
    matched = [
        c for c in clause_list
        if c.get("status") != "REVOKED"
        and _normalize_for_match(c["clause_id"]) in normalized_text
    ]
    if not matched:
        # Fall back to explicit regex extraction for ids whose separators differ.
        by_id = {c["clause_id"]: c for c in clause_list}
        for cid in extract_clause_ids(text):
            if cid in by_id and by_id[cid].get("status") != "REVOKED":
                matched = [by_id[cid]]
                break
    if not matched:
        return None
    matched.sort(key=lambda c: parse_utc_timestamp(c["eff_from"]))
    return resolve_supersession_chain(
        clauses=clauses,
        start_clause_id=matched[0]["clause_id"],
        query_time=query_time,
        authorized_clause_ids=authorized_clause_ids,
    )
