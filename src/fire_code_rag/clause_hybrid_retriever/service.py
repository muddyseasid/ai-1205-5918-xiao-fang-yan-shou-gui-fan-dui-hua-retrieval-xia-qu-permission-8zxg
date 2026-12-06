"""Service facade for hybrid retrieval, max-shift Softmax, empty-corpus guard, and OOD gating."""

from __future__ import annotations

from ..core import REASON_EMPTY_CORPUS, REASON_OK, REASON_OOD_REJECTED
from .clause_scorer import (
    calibrate_temperature,
    compute_ece,
    compute_normalized_free_energy,
    evaluate_retrieval_metrics,
    score_authorized_clauses,
    stable_logsumexp,
    stable_softmax,
)
from .contracts import (
    CalibrationReport,
    RetrievalEvalMetrics,
    RetrievalRequest,
    RetrievalResult,
)


class ClauseHybridRetrieverService:
    """Retrieves top-k authorized active fire clauses with free-energy OOD rejection."""

    def __init__(
        self,
        sparse_weight: float = 0.58,
        dense_weight: float = 0.42,
        clause_number_boost: float = 3.5,
    ) -> None:
        self.sparse_weight = sparse_weight
        self.dense_weight = dense_weight
        self.clause_number_boost = clause_number_boost

    def retrieve(self, request: RetrievalRequest) -> RetrievalResult:
        """Score pre-pruned active clauses, enforcing empty-set safety and OOD rejection."""
        request.validate()
        if not request.authorized_active_clauses:
            return RetrievalResult(
                query=request.rewritten_query,
                config_hash=request.config_hash,
                status_code=REASON_EMPTY_CORPUS,
                ood_rejected=False,
                free_energy=0.0,
                max_alignment=0.0,
                max_confidence=0.0,
                empty_set_count=1,
                candidates=(),
            )

        candidates, free_energy, max_alignment = score_authorized_clauses(
            query=request.rewritten_query,
            clauses=request.authorized_active_clauses,
            sparse_weight=self.sparse_weight,
            dense_weight=self.dense_weight,
            clause_number_boost=self.clause_number_boost,
            temperature=request.temperature,
            retro_locked=request.retro_locked,
            basis_date=request.basis_date,
        )

        is_ood = (
            free_energy > request.ood_energy_threshold
            and max_alignment < request.ood_min_alignment
        )
        if is_ood:
            return RetrievalResult(
                query=request.rewritten_query,
                config_hash=request.config_hash,
                status_code=REASON_OOD_REJECTED,
                ood_rejected=True,
                free_energy=free_energy,
                max_alignment=max_alignment,
                max_confidence=0.0,
                empty_set_count=0,
                candidates=(),
            )

        top_candidates = tuple(candidates[: request.top_k])
        max_conf = top_candidates[0].calibrated_prob if top_candidates else 0.0
        return RetrievalResult(
            query=request.rewritten_query,
            config_hash=request.config_hash,
            status_code=REASON_OK,
            ood_rejected=False,
            free_energy=free_energy,
            max_alignment=max_alignment,
            max_confidence=max_conf,
            empty_set_count=0,
            candidates=top_candidates,
        )

    def softmax(self, logits: list[float], temperature: float = 1.0) -> list[float]:
        """Expose numerically stable max-shift Softmax."""
        return stable_softmax(logits, temperature=temperature)

    def logsumexp(self, values: list[float]) -> float:
        """Expose numerically stable max-shift LogSumExp."""
        return stable_logsumexp(values)

    def free_energy(self, logits: list[float], temperature: float = 1.0) -> float:
        """Expose size-invariant free energy score."""
        return compute_normalized_free_energy(logits, temperature=temperature)

    def calibrate(self, logit_rows: list[list[float]], target_indices: list[int]) -> CalibrationReport:
        """Fit optimal temperature and compare pre/post ECE."""
        return calibrate_temperature(logit_rows, target_indices)

    def expected_calibration_error(self, confidences: list[float], labels: list[int], n_bins: int = 10) -> float:
        """Compute Expected Calibration Error."""
        return compute_ece(confidences, labels, n_bins=n_bins)

    def evaluate_offline(
        self,
        ranked_predictions: list[list[str]],
        relevant_sets: list[set[str]],
        k: int = 3,
    ) -> RetrievalEvalMetrics:
        """Compute offline retrieval metrics with empty positive-set safety."""
        return evaluate_retrieval_metrics(ranked_predictions, relevant_sets, k=k)
