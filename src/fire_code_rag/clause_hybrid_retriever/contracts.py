"""Typed contracts for hybrid fire-clause retrieval, calibration, and OOD rejection."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class RetrievalCandidate:
    """Scored active and authorized fire-code clause candidate."""

    clause_id: str
    clause_code: str
    standard_code: str
    version_tag: str
    raw_text: str
    sparse_score: float
    dense_score: float
    exact_code_bonus: float
    raw_logit: float
    calibrated_prob: float
    matched_terms: tuple[str, ...] = ()
    status: str = "ACTIVE"
    superseded_by_id: str | None = None
    applicable_version_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "clause_id": self.clause_id,
            "clause_code": self.clause_code,
            "standard_code": self.standard_code,
            "version_tag": self.version_tag,
            "raw_text": self.raw_text,
            "sparse_score": round(self.sparse_score, 6),
            "dense_score": round(self.dense_score, 6),
            "exact_code_bonus": round(self.exact_code_bonus, 6),
            "raw_logit": round(self.raw_logit, 6),
            "calibrated_prob": round(self.calibrated_prob, 6),
            "matched_terms": list(self.matched_terms),
            "status": self.status,
            "superseded_by_id": self.superseded_by_id,
            "applicable_version_note": self.applicable_version_note,
        }


@dataclass(frozen=True)
class RetrievalRequest:
    """Input query with pre-pruned authorized active clauses and config_hash."""

    rewritten_query: str
    authorized_active_clauses: tuple[dict[str, Any], ...]
    config_hash: str = ""
    top_k: int = 5
    temperature: float = 1.35
    ood_energy_threshold: float = 0.45
    ood_min_alignment: float = 0.40
    retro_locked: bool = False
    basis_date: str = ""

    def validate(self) -> None:
        if not self.rewritten_query.strip():
            raise ValueError("rewritten_query must be non-empty")
        if self.top_k <= 0:
            raise ValueError("top_k must be positive")
        if self.temperature <= 0.0:
            raise ValueError("temperature must be positive")
        if self.retro_locked and not self.basis_date:
            raise ValueError("basis_date is required when retro_locked=True")


@dataclass(frozen=True)
class RetrievalResult:
    """Hybrid retrieval output including free-energy OOD verdict and empty-corpus safety."""

    query: str
    config_hash: str
    status_code: str
    ood_rejected: bool
    free_energy: float
    max_alignment: float
    max_confidence: float
    empty_set_count: int
    candidates: tuple[RetrievalCandidate, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "query": self.query,
            "config_hash": self.config_hash,
            "status_code": self.status_code,
            "ood_rejected": self.ood_rejected,
            "free_energy": round(self.free_energy, 6),
            "max_alignment": round(self.max_alignment, 6),
            "max_confidence": round(self.max_confidence, 6),
            "empty_set_count": self.empty_set_count,
            "candidates": [c.to_dict() for c in self.candidates],
        }


@dataclass(frozen=True)
class CalibrationReport:
    """Comparison of uncalibrated vs temperature-scaled Expected Calibration Error (ECE)."""

    raw_ece: float
    calibrated_ece: float
    optimal_temperature: float
    sample_count: int


@dataclass(frozen=True)
class RetrievalEvalMetrics:
    """Offline evaluation metrics guarding against empty positive sets."""

    precision_at_k: float
    recall_at_k: float
    mrr: float
    pr_auc: float
    total_queries: int
    empty_positive_queries: int
    status_code: str = "OK"
