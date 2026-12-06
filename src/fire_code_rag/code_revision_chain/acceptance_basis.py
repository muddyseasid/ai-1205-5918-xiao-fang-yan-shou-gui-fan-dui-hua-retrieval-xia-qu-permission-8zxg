"""Acceptance-date adjudication for new acceptances vs retro reviews of old buildings.

The legal basis of a fire-code citation is the *acceptance date*, not the wall-clock
query time.  A retro review (复盘) of a building accepted years ago must keep using the
version that was in force on that original acceptance date, while a brand-new
acceptance must never inherit an old date and accidentally cite a superseded version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from ..core import (
    REASON_ACCEPTANCE_DATE_CONFLICT,
    REASON_ACCEPTANCE_DATE_IN_FUTURE,
    REASON_ACCEPTANCE_DATE_REQUIRED,
    REASON_INVALID_ACCEPTANCE_DATE,
    REASON_OK,
    REASON_STALE_ACCEPTANCE_DATE,
)

INTENT_NEW = "NEW_ACCEPTANCE"
INTENT_RETRO = "RETRO_REVIEW"
INTENT_AMBIGUOUS = "AMBIGUOUS"

RETRO_MARKERS = (
    "复盘", "复查", "回顾", "追溯", "复核原", "原验收", "当年验收", "历史验收",
    "先前验收", "补充核查原", "重新核查原", "重新复查", "既往验收", "旧楼复盘",
)
NEW_MARKERS = (
    "正在验收", "即将验收", "新验收", "拟验收", "本次验收", "申请验收",
    "现场验收", "待验收", "准备验收", "竣工验收", "初次验收",
)

# Wording that asks specifically for an obsolete/historical version.
OLD_VERSION_MARKERS = (
    "旧版", "旧条文", "原版本", "原规范", "已废止", "废止条文", "被替代",
    "当时的", "当年规范", "依据旧", "按旧", "旧编号", "原条号",
)
# Wording that asks specifically for the currently-in-force version.
CURRENT_VERSION_MARKERS = (
    "现行", "现行规范", "现行版", "最新版", "最新规范", "当前有效", "按现行", "依现行",
)

# 2018-06-01 / 2018年6月1日 / 2018/06/01
_DATE_RE = re.compile(r"(?P<y>\d{4})\s*(?:[-/年])\s*(?P<m>\d{1,2})\s*(?:[-/月])\s*(?P<d>\d{1,2})\s*日?")
# 2018年6月 (day omitted -> first day of month)
_MONTH_RE = re.compile(r"(?P<y>\d{4})\s*年\s*(?P<m>\d{1,2})\s*月(?!\s*\d)")
# 2027年验收 (bare year -> treated as Jan 1, a coarse but safe basis)
_YEAR_RE = re.compile(r"(?P<y>20\d{2})\s*年(?!\s*\d)")
# full ISO timestamp
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")


@dataclass(frozen=True)
class AcceptanceDateConflict:
    """A concrete contradiction between the supplied date and the wording of the dialog."""

    conflict_type: str
    detail: str
    stated_date: str = ""
    supplied_date: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "conflict_type": self.conflict_type,
            "detail": self.detail,
            "stated_date": self.stated_date,
            "supplied_date": self.supplied_date,
        }


@dataclass(frozen=True)
class AcceptanceBasis:
    """Adjudicated acceptance basis determining which version may be cited."""

    intent: str
    basis_date: str
    declared_acceptance_date: str
    query_time: str
    version_locked: bool
    allow_superseded_citations: bool
    reason_code: str = REASON_OK
    conflicts: tuple[AcceptanceDateConflict, ...] = field(default_factory=tuple)
    evidence: tuple[str, ...] = field(default_factory=tuple)

    @property
    def retro(self) -> bool:
        return self.intent == INTENT_RETRO and self.version_locked

    def to_dict(self) -> dict[str, Any]:
        return {
            "intent": self.intent,
            "basis_date": self.basis_date,
            "declared_acceptance_date": self.declared_acceptance_date,
            "query_time": self.query_time,
            "version_locked": self.version_locked,
            "allow_superseded_citations": self.allow_superseded_citations,
            "reason_code": self.reason_code,
            "conflicts": [c.to_dict() for c in self.conflicts],
            "evidence": list(self.evidence),
        }


def _utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(ts_str: str) -> datetime:
    """Parse an ISO-8601 timestamp (Z or explicit offset) into an aware UTC datetime."""
    cleaned = ts_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def extract_acceptance_dates(text: str) -> tuple[str, ...]:
    """Extract distinct acceptance dates expressed in dialog text, normalized to UTC ISO."""
    return tuple(value for value, _ in extract_acceptance_dates_with_precision(text))


def extract_acceptance_dates_with_precision(text: str) -> tuple[tuple[str, str], ...]:
    """Extract acceptance dates with their precision: ``iso`` / ``day`` / ``month`` / ``year``.

    Precision matters for conflict adjudication: a bare ``2016年`` statement must not be
    treated as contradicting a precise declared ``2016-06-01``.
    """
    found: list[tuple[str, str]] = []

    def _add(value: str, precision: str) -> None:
        if all(value != existing for existing, _ in found):
            found.append((value, precision))

    for iso in _ISO_RE.findall(text or ""):
        try:
            _add(_utc(parse_iso_utc(iso)), "iso")
        except ValueError:
            continue
    for match in _DATE_RE.finditer(text or ""):
        try:
            dt = datetime(int(match.group("y")), int(match.group("m")), int(match.group("d")), tzinfo=timezone.utc)
        except ValueError:
            continue
        _add(_utc(dt), "day")
    if not found:
        for match in _MONTH_RE.finditer(text or ""):
            try:
                dt = datetime(int(match.group("y")), int(match.group("m")), 1, tzinfo=timezone.utc)
            except ValueError:
                continue
            _add(_utc(dt), "month")
    if not found:
        for match in _YEAR_RE.finditer(text or ""):
            try:
                dt = datetime(int(match.group("y")), 1, 1, tzinfo=timezone.utc)
            except ValueError:
                continue
            _add(_utc(dt), "year")
    return tuple(found)


def _detect_markers(text: str) -> set[str]:
    hits: set[str] = set()
    for marker in RETRO_MARKERS:
        if marker in text:
            hits.add("RETRO")
    for marker in NEW_MARKERS:
        if marker in text:
            hits.add("NEW")
    return hits


def _calendar_date(ts: str) -> str:
    return parse_iso_utc(ts).date().isoformat()


def _dates_conflict(declared_iso: str, stated: tuple[str, str]) -> bool:
    """Return True when a precise declared date contradicts a stated date at its precision."""
    stated_iso, precision = stated
    if precision == "iso":
        return declared_iso != stated_iso
    if precision == "day":
        return _calendar_date(declared_iso) != _calendar_date(stated_iso)
    if precision == "month":
        return _calendar_date(declared_iso)[:7] != _calendar_date(stated_iso)[:7]
    return _calendar_date(declared_iso)[:4] != _calendar_date(stated_iso)[:4]


def _detect_version_wish(text: str) -> set[str]:
    """Detect whether the wording asks for the old or the current version."""
    hits: set[str] = set()
    if any(marker in text for marker in OLD_VERSION_MARKERS):
        hits.add("OLD")
    if any(marker in text for marker in CURRENT_VERSION_MARKERS):
        hits.add("CURRENT")
    return hits


def adjudicate_acceptance_basis(
    utterance: str,
    history_turns: tuple[str, ...] = (),
    query_time: str = "",
    declared_acceptance_date: str = "",
    clauses: tuple[dict[str, Any], ...] = (),
    review_time: str = "",
) -> AcceptanceBasis:
    """Adjudicate whether old-version citations are lawful for this request.

    ``query_time`` is the supplied version basis; ``review_time`` is the wall-clock time of
    the review (defaults to ``query_time`` for pure/offline use).  Decision rules
    (safe-by-default):

    * Retro-review wording + resolvable original acceptance date -> lock the version
      effective on that date and allow citing the then-effective superseded version.
    * New-acceptance wording -> always use the current version at review time; an
      inherited old date (declared, or a query_time older than the newest version) is
      rejected as stale and never unlocks old-version citation.
    * A wording/date conflict (asking for the old version during a new acceptance, or
      asking for the current version while replaying an old date) -> refuse the citation
      of the version the wording wants and fall back to the safe side with a conflict code.
    """
    query_time = query_time.strip()
    if not query_time:
        raise ValueError("query_time must be non-empty ISO-8601 timestamp")
    parse_iso_utc(query_time)

    review = review_time.strip() or query_time
    parse_iso_utc(review)

    history_text = " ".join(history_turns)
    utterance_text = utterance or ""
    utterance_markers = _detect_markers(utterance_text)
    history_markers = _detect_markers(history_text)

    if "RETRO" in utterance_markers and "NEW" in utterance_markers:
        intent = INTENT_AMBIGUOUS
        evidence = ("utterance contains both retro-review and new-acceptance wording",)
    elif "RETRO" in utterance_markers:
        intent = INTENT_RETRO
        evidence = ("utterance retro-review marker",)
    elif "NEW" in utterance_markers:
        intent = INTENT_NEW
        evidence = ("utterance new-acceptance marker",)
    elif "RETRO" in history_markers:
        intent = INTENT_RETRO
        evidence = ("history retro-review marker",)
    else:
        intent = INTENT_NEW
        evidence = ("default new-acceptance semantics",)

    text_dates = extract_acceptance_dates(utterance_text)
    text_dates_precise = extract_acceptance_dates_with_precision(utterance_text)
    history_dates = extract_acceptance_dates(history_text)
    history_dates_precise = extract_acceptance_dates_with_precision(history_text)
    stated_dates: tuple[str, ...] = text_dates or history_dates
    stated_precise: tuple[tuple[str, str], ...] = text_dates_precise or history_dates_precise
    version_wish = _detect_version_wish(utterance_text)
    if len(text_dates) > 1:
        return AcceptanceBasis(
            intent=INTENT_AMBIGUOUS,
            basis_date=query_time,
            declared_acceptance_date=declared_acceptance_date,
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_CONFLICT,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="MULTIPLE_STATED_ACCEPTANCE_DATES",
                    detail=f"dialog states multiple acceptance dates: {', '.join(text_dates)}",
                ),
            ),
            evidence=evidence + ("multiple stated dates",),
        )

    declared = declared_acceptance_date.strip()
    declared_iso = ""
    if declared:
        try:
            declared_iso = _utc(parse_iso_utc(declared))
        except ValueError:
            return AcceptanceBasis(
                intent=intent,
                basis_date=query_time,
                declared_acceptance_date=declared,
                query_time=query_time,
                version_locked=False,
                allow_superseded_citations=False,
                reason_code=REASON_INVALID_ACCEPTANCE_DATE,
                conflicts=(
                    AcceptanceDateConflict(
                        conflict_type="UNPARSEABLE_DECLARED_DATE",
                        detail=f"declared acceptance date is not ISO-8601: {declared}",
                        supplied_date=declared,
                    ),
                ),
                evidence=evidence + ("invalid declared date",),
            )

    if declared_iso and parse_iso_utc(declared_iso) > parse_iso_utc(query_time):
        return AcceptanceBasis(
            intent=intent,
            basis_date=query_time,
            declared_acceptance_date=declared_iso,
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_IN_FUTURE,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="ACCEPTANCE_DATE_AFTER_QUERY_TIME",
                    detail="declared acceptance date lies in the future relative to query_time",
                    stated_date=query_time,
                    supplied_date=declared_iso,
                ),
            ),
            evidence=evidence + ("future acceptance date",),
        )

    latest_eff_from = _latest_version_start(clauses)

    if intent == INTENT_AMBIGUOUS:
        conflicts = [
            AcceptanceDateConflict(
                conflict_type="RETRO_AND_NEW_WORDING_COEXIST",
                detail="dialog mixes retro-review and new-acceptance wording; old-version citation refused",
            )
        ]
        return AcceptanceBasis(
            intent=INTENT_AMBIGUOUS,
            basis_date=query_time,
            declared_acceptance_date=declared_iso or (stated_dates[0] if stated_dates else ""),
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_CONFLICT,
            conflicts=tuple(conflicts),
            evidence=evidence + ("ambiguous intent fallback to current version",),
        )

    if intent == INTENT_NEW:
        conflicts: list[AcceptanceDateConflict] = []
        candidate_date = declared_iso or (stated_dates[0] if stated_dates else "")
        stale = False
        if "OLD" in version_wish:
            conflicts.append(
                AcceptanceDateConflict(
                    conflict_type="WANTS_OLD_VERSION_FOR_NEW_ACCEPTANCE",
                    detail=(
                        "wording asks for the obsolete version but the acceptance is current; "
                        "old version must not be cited"
                    ),
                    stated_date=latest_eff_from,
                    supplied_date=candidate_date,
                )
            )
            stale = True
        if candidate_date:
            if declared_iso and stated_precise and _dates_conflict(declared_iso, stated_precise[0]):
                conflicts.append(
                    AcceptanceDateConflict(
                        conflict_type="DECLARED_DATE_CONTRADICTS_STATED_DATE",
                        detail="supplied acceptance date does not match the date stated in the dialog",
                        stated_date=stated_precise[0][0],
                        supplied_date=declared_iso,
                    )
                )
                stale = True
            if latest_eff_from and parse_iso_utc(candidate_date) < parse_iso_utc(latest_eff_from):
                conflicts.append(
                    AcceptanceDateConflict(
                        conflict_type="STALE_DATE_FOR_NEW_ACCEPTANCE",
                        detail=(
                            "new acceptance carries a date older than the latest code version "
                            f"({latest_eff_from}); old version must not be cited"
                        ),
                        stated_date=latest_eff_from,
                        supplied_date=candidate_date,
                    )
                )
                stale = True
            if parse_iso_utc(candidate_date) > parse_iso_utc(review):
                conflicts.append(
                    AcceptanceDateConflict(
                        conflict_type="ACCEPTANCE_DATE_AFTER_REVIEW_TIME",
                        detail="acceptance date lies in the future relative to the review time",
                        stated_date=review,
                        supplied_date=candidate_date,
                    )
                )
                stale = True
        # A new acceptance is adjudicated on the currently-in-force version.  If the
        # supplied date is stale, the basis is pushed to the latest version switch so the
        # old version can never be reached through this date.
        basis_date = review
        if not stale and declared_iso and _calendar_date(declared_iso) == _calendar_date(review):
            basis_date = declared_iso
        if stale and latest_eff_from and parse_iso_utc(latest_eff_from) > parse_iso_utc(basis_date):
            basis_date = latest_eff_from
        return AcceptanceBasis(
            intent=INTENT_NEW,
            basis_date=basis_date,
            declared_acceptance_date=candidate_date,
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_STALE_ACCEPTANCE_DATE if stale else REASON_OK,
            conflicts=tuple(conflicts),
            evidence=evidence + (("stale-date rejected" if stale else "current version at acceptance"),),
        )

    # Retro review: the original acceptance date is the legal basis.
    if "CURRENT" in version_wish:
        return AcceptanceBasis(
            intent=INTENT_RETRO,
            basis_date=query_time,
            declared_acceptance_date=declared_iso or (stated_dates[0] if stated_dates else ""),
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_CONFLICT,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="WANTS_CURRENT_VERSION_FOR_RETRO_DATE",
                    detail=(
                        "wording asks for the current version while the basis date is a retro-review "
                        "acceptance date; old-version citation refused and version lock disabled"
                    ),
                ),
            ),
            evidence=evidence + ("wording/date conflict on current-version request",),
        )
    original_date = declared_iso or (stated_dates[0] if stated_dates else "")
    if not original_date:
        return AcceptanceBasis(
            intent=INTENT_RETRO,
            basis_date=query_time,
            declared_acceptance_date="",
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_REQUIRED,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="RETRO_REVIEW_DATE_MISSING",
                    detail="retro review cannot lock a historical version without the original acceptance date",
                ),
            ),
            evidence=evidence + ("retro date missing",),
        )
    if parse_iso_utc(original_date) > parse_iso_utc(review):
        return AcceptanceBasis(
            intent=INTENT_RETRO,
            basis_date=review,
            declared_acceptance_date=original_date,
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_IN_FUTURE,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="ACCEPTANCE_DATE_AFTER_REVIEW_TIME",
                    detail="original acceptance date lies in the future relative to the review time",
                    stated_date=review,
                    supplied_date=original_date,
                ),
            ),
            evidence=evidence + ("future retro date",),
        )
    if declared_iso and stated_precise and _dates_conflict(declared_iso, stated_precise[0]):
        return AcceptanceBasis(
            intent=INTENT_RETRO,
            basis_date=query_time,
            declared_acceptance_date=declared_iso,
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_CONFLICT,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="DECLARED_DATE_CONTRADICTS_STATED_DATE",
                    detail="retro-review supplied date contradicts the original acceptance date in the dialog",
                    stated_date=stated_precise[0][0],
                    supplied_date=declared_iso,
                ),
            ),
            evidence=evidence + ("contradictory retro date; old-version citation refused",),
        )

    if not original_date:
        return AcceptanceBasis(
            intent=INTENT_RETRO,
            basis_date=query_time,
            declared_acceptance_date="",
            query_time=query_time,
            version_locked=False,
            allow_superseded_citations=False,
            reason_code=REASON_ACCEPTANCE_DATE_REQUIRED,
            conflicts=(
                AcceptanceDateConflict(
                    conflict_type="RETRO_REVIEW_DATE_MISSING",
                    detail="retro review cannot lock a historical version without the original acceptance date",
                ),
            ),
            evidence=evidence + ("retro date missing",),
        )

    return AcceptanceBasis(
        intent=INTENT_RETRO,
        basis_date=original_date,
        declared_acceptance_date=original_date,
        query_time=query_time,
        version_locked=True,
        allow_superseded_citations=True,
        reason_code=REASON_OK,
        conflicts=(),
        evidence=evidence + ("retro review locked to original acceptance date",),
    )


def _latest_version_start(clauses: tuple[dict[str, Any], ...]) -> str:
    """Return the latest `eff_from` among currently-in-force (non-revoked) versions."""
    starts = [
        c.get("eff_from")
        for c in clauses
        if c.get("eff_from") and c.get("status", "ACTIVE") in {"ACTIVE", "SUPERSEDED"}
    ]
    if not starts:
        return ""
    return max(starts, key=parse_iso_utc)
