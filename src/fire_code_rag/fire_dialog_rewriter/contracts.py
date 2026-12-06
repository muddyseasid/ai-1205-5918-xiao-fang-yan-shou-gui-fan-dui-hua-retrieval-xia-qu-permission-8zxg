"""Typed contracts for fire-inspection dialog state tracking and byte-offset entity spans."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class DialogTurnContext:
    """Extracted building and fire-protection attributes from prior inspector turns."""

    building_category: str = ""
    fire_resistance_grade: str = ""
    building_height_m: float | None = None
    has_sprinkler: bool | None = None
    facility_focus: str = ""
    referenced_clause_codes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "building_category": self.building_category,
            "fire_resistance_grade": self.fire_resistance_grade,
            "building_height_m": self.building_height_m,
            "has_sprinkler": self.has_sprinkler,
            "facility_focus": self.facility_focus,
            "referenced_clause_codes": list(self.referenced_clause_codes),
        }


@dataclass(frozen=True)
class EntitySpan:
    """Entity or anaphora mention mapped to both character and UTF-8 byte offsets in raw text."""

    entity_type: str
    normalized_value: str
    raw_substring: str
    norm_start: int
    norm_end: int
    orig_char_start: int
    orig_char_end: int
    orig_byte_start: int
    orig_byte_end: int
    resolved_to: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "entity_type": self.entity_type,
            "normalized_value": self.normalized_value,
            "raw_substring": self.raw_substring,
            "norm_start": self.norm_start,
            "norm_end": self.norm_end,
            "orig_char_start": self.orig_char_start,
            "orig_char_end": self.orig_char_end,
            "orig_byte_start": self.orig_byte_start,
            "orig_byte_end": self.orig_byte_end,
            "resolved_to": self.resolved_to,
        }


@dataclass(frozen=True)
class NormalizedOffsetMap:
    """Normalized string along with per-character raw character and UTF-8 byte boundaries."""

    raw_text: str
    normalized_text: str
    char_spans: tuple[tuple[int, int], ...]
    byte_spans: tuple[tuple[int, int], ...]

    def slice_raw_by_norm_span(self, norm_start: int, norm_end: int) -> tuple[int, int, int, int, str]:
        """Recover exact raw character/byte offsets and original substring from a normalized span."""
        if norm_start < 0 or norm_end > len(self.normalized_text) or norm_start >= norm_end:
            raise ValueError(f"Invalid normalized span ({norm_start}, {norm_end}) for length {len(self.normalized_text)}")
        orig_c_start = self.char_spans[norm_start][0]
        orig_c_end = self.char_spans[norm_end - 1][1]
        orig_b_start = self.byte_spans[norm_start][0]
        orig_b_end = self.byte_spans[norm_end - 1][1]
        raw_bytes = self.raw_text.encode("utf-8")
        recovered = raw_bytes[orig_b_start:orig_b_end].decode("utf-8")
        return orig_c_start, orig_c_end, orig_b_start, orig_b_end, recovered


@dataclass(frozen=True)
class DialogRewriteRequest:
    """Input payload for resolving multi-turn fire inspection queries."""

    session_id: str
    utterance: str
    history_turns: tuple[str, ...] = ()

    def validate(self) -> None:
        if not self.session_id.strip():
            raise ValueError("session_id must be non-empty")
        if not self.utterance.strip():
            raise ValueError("utterance must be non-empty")


@dataclass(frozen=True)
class DialogRewriteResult:
    """Resolved query with inherited architectural context and exact UTF-8 entity spans."""

    session_id: str
    raw_utterance: str
    normalized_utterance: str
    rewritten_query: str
    context: DialogTurnContext
    entity_spans: tuple[EntitySpan, ...] = field(default_factory=tuple)
    coreference_applied: bool = False
    reason_code: str = "OK"

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "raw_utterance": self.raw_utterance,
            "normalized_utterance": self.normalized_utterance,
            "rewritten_query": self.rewritten_query,
            "context": self.context.to_dict(),
            "entity_spans": [span.to_dict() for span in self.entity_spans],
            "coreference_applied": self.coreference_applied,
            "reason_code": self.reason_code,
        }
