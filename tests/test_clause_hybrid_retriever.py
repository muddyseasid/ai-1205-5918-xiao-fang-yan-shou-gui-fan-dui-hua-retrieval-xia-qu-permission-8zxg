"""Independent unit tests for clause_hybrid_retriever."""

from __future__ import annotations

import json
import math
import unittest
from decimal import Decimal, getcontext
from pathlib import Path

from fire_code_rag.clause_hybrid_retriever import (
    ClauseHybridRetrieverService,
    RetrievalRequest,
)


SAMPLE_DIR = Path(__file__).resolve().parents[1] / "sample_data"


class TestClauseHybridRetriever(unittest.TestCase):
    """Hybrid scoring, max-shift Softmax, empty-set safety, and free-energy OOD tests."""

    def setUp(self) -> None:
        with (SAMPLE_DIR / "fire_code_clauses.json").open("r", encoding="utf-8") as handle:
            all_rows = json.load(handle)
        self.active_clauses = tuple(c for c in all_rows if c["status"] == "ACTIVE")
        self.service = ClauseHybridRetrieverService()

    def test_extreme_logits_softmax_parity_against_decimal_oracle(self) -> None:
        """Verify +/-500 logits produce finite Softmax probabilities matching 50-digit Decimal oracle < 1e-6."""
        logits = [-500.0, -120.0, 0.0, 498.5, 500.0]
        probs = self.service.softmax(logits, temperature=1.0)
        self.assertEqual(len(probs), len(logits))
        self.assertTrue(all(math.isfinite(p) and 0.0 <= p <= 1.0 for p in probs))
        self.assertAlmostEqual(sum(probs), 1.0, places=9)

        getcontext().prec = 50
        max_l = max(logits)
        dec_exps = [Decimal(str(x - max_l)).exp() for x in logits]
        dec_sum = sum(dec_exps)
        dec_probs = [float(d / dec_sum) for d in dec_exps]
        max_err = max(abs(p - ref) for p, ref in zip(probs, dec_probs))
        self.assertLess(max_err, 1e-6)

    def test_empty_authorized_corpus_and_empty_positive_eval_safe(self) -> None:
        """Verify empty authorized corpus and empty positive evaluation sets never divide by zero."""
        res = self.service.retrieve(
            RetrievalRequest(
                rewritten_query="查询涉密地下指挥所七氟丙烷泄压口",
                authorized_active_clauses=(),
                config_hash="hash-empty",
            )
        )
        self.assertEqual(res.status_code, "EMPTY_AUTHORIZED_CORPUS")
        self.assertEqual(res.empty_set_count, 1)
        self.assertEqual(res.max_confidence, 0.0)
        self.assertEqual(len(res.candidates), 0)

        metrics = self.service.evaluate_offline(
            ranked_predictions=[["GB55037-2022-4.1.4"], ["GB55037-2022-7.1.4"]],
            relevant_sets=[set(), set()],
            k=3,
        )
        self.assertEqual(metrics.status_code, "ALL_EMPTY_POSITIVE_SETS")
        self.assertEqual(metrics.empty_positive_queries, 2)
        self.assertEqual(metrics.precision_at_k, 0.0)

    def test_ood_free_energy_rejection_and_temperature_calibration_ece(self) -> None:
        """Verify out-of-domain query triggers free-energy OOD rejection and calibration lowers ECE."""
        ood_res = self.service.retrieve(
            RetrievalRequest(
                rewritten_query="今天沪深300指数涨跌幅和红烧肉冰糖炒糖色火候是多少",
                authorized_active_clauses=self.active_clauses,
                config_hash="hash-ood",
            )
        )
        self.assertTrue(ood_res.ood_rejected)
        self.assertEqual(ood_res.status_code, "OOD_OUT_OF_DOMAIN")
        self.assertGreater(ood_res.free_energy, 0.55)
        self.assertEqual(len(ood_res.candidates), 0)

        # Overconfident logits where temperature scaling reduces ECE
        logit_rows = [
            [8.0, 0.5, 0.1],
            [0.2, 7.5, 0.4],
            [3.2, 3.0, 0.1],
            [0.4, 3.5, 3.1],
        ]
        targets = [0, 0, 1, 2]
        report = self.service.calibrate(logit_rows, targets)
        self.assertGreater(report.optimal_temperature, 1.0)
        self.assertLessEqual(report.calibrated_ece, report.raw_ece)

    def test_in_domain_clause_code_boost_ranks_exact_article_first(self) -> None:
        res = self.service.retrieve(
            RetrievalRequest(
                rewritten_query="[一类高层公共建筑 一级耐火等级] 请核查 4.1.4 地上防火分区最大允许建筑面积",
                authorized_active_clauses=self.active_clauses,
                config_hash="hash-ok",
            )
        )
        self.assertFalse(res.ood_rejected)
        self.assertEqual(res.status_code, "OK")
        self.assertEqual(res.candidates[0].clause_id, "GB55037-2022-4.1.4")

    def test_smoke_system_and_elevator_retrieval_distinction(self) -> None:
        res = self.service.retrieve(
            RetrievalRequest(
                rewritten_query="建筑高度大于33m住宅建筑消防电梯载重量和井底排水设施",
                authorized_active_clauses=self.active_clauses,
            )
        )
        self.assertFalse(res.ood_rejected)
        self.assertEqual(res.candidates[0].clause_id, "GB55037-2022-2.2.8")

    def test_offline_evaluation_mixed_empty_and_valid_queries(self) -> None:
        metrics = self.service.evaluate_offline(
            ranked_predictions=[
                ["GB55037-2022-4.1.4", "GB55037-2022-7.1.4"],
                ["GB55037-2022-2.2.8"],
            ],
            relevant_sets=[
                {"GB55037-2022-4.1.4"},
                set(),
            ],
            k=2,
        )
        self.assertEqual(metrics.status_code, "OK")
        self.assertEqual(metrics.empty_positive_queries, 1)
        self.assertAlmostEqual(metrics.mrr, 1.0)


if __name__ == "__main__":
    unittest.main()
