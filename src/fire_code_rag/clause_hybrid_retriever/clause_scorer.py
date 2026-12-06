"""Hybrid BM25+dense fire clause scoring, max-shift Softmax, empty-set safety, and OOD gating."""

from __future__ import annotations

import hashlib
import math
import re
from collections import Counter
from typing import Any

from .contracts import CalibrationReport, RetrievalCandidate, RetrievalEvalMetrics

TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:\.[A-Za-z0-9]+)*|[\u4e00-\u9fff]")

DOMAIN_AXES: tuple[tuple[str, ...], ...] = (
    ("防火分区", "建筑面积", "2500", "4000", "平方米"),
    ("耐火等级", "一级", "二级", "三级", "构件"),
    ("高层", "住宅", "民用建筑", "公共建筑", "高度"),
    ("防烟楼梯间", "疏散", "安全出口", "前室", "距离"),
    ("消防电梯", "载重量", "井底", "排水", "停靠"),
    ("自动喷水", "自动灭火", "喷淋", "报警", "联动"),
    ("丙类厂房", "工业", "仓储", "泡沫", "收集池"),
    ("地下车库", "汽车库", "排烟", "防火卷帘", "轨道"),
    ("涉密", "战备", "指挥所", "七氟丙烷", "泄压口"),
    ("消火栓", "给水", "管网", "水泵", "消防控制室"),
)


CJK_STOPWORDS = frozenset(
    "的是和了在有为应不与等及各可按当对其多少第条时或于上中下内请怎么什么"
)


def tokenize_fire_text(text: str) -> list[str]:
    """Tokenize Chinese bigrams/domain unigrams plus alphanumeric clause numbers."""
    raw_tokens = TOKEN_RE.findall(text.upper())
    tokens: list[str] = []
    cjk_only: list[str] = []
    for tok in raw_tokens:
        if len(tok) == 1 and "\u4e00" <= tok <= "\u9fff":
            cjk_only.append(tok)
            if tok not in CJK_STOPWORDS:
                tokens.append(tok)
        else:
            tokens.append(tok)
    for idx in range(len(cjk_only) - 1):
        bigram = cjk_only[idx] + cjk_only[idx + 1]
        if cjk_only[idx] not in CJK_STOPWORDS or cjk_only[idx + 1] not in CJK_STOPWORDS:
            tokens.append(bigram)
    return tokens


def dense_fire_embedding(text: str, dim: int = 32) -> list[float]:
    """Build deterministic L2-normalized semantic vector from domain axes and hashed n-grams."""
    vec = [0.0] * dim
    upper_text = text.upper()
    for axis_idx, terms in enumerate(DOMAIN_AXES):
        hits = sum(1.0 for term in terms if term.upper() in upper_text)
        if hits > 0.0:
            vec[axis_idx] += hits * 1.5

    tokens = tokenize_fire_text(text)
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest()
        bucket = 10 + (int.from_bytes(digest, "big") % (dim - 10))
        sign = 1.0 if (digest[0] & 1) == 0 else -1.0
        vec[bucket] += sign * 0.35

    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity safely returning 0.0 on zero-norm vectors."""
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    na = math.sqrt(sum(a * a for a in vec_a))
    nb = math.sqrt(sum(b * b for b in vec_b))
    if na <= 1e-12 or nb <= 1e-12:
        return 0.0
    return dot / (na * nb)


def stable_logsumexp(values: list[float]) -> float:
    """Compute log(sum(exp(x))) via max-shift to prevent overflow/underflow."""
    if not values:
        return 0.0
    m = max(values)
    shifted_sum = sum(math.exp(x - m) for x in values)
    return m + math.log(shifted_sum)


def stable_softmax(logits: list[float], temperature: float = 1.0) -> list[float]:
    """Compute numerically stable temperature-scaled Softmax for arbitrary +/-500 logits."""
    if not logits:
        return []
    if temperature <= 0.0:
        raise ValueError("temperature must be positive")
    scaled = [x / temperature for x in logits]
    m = max(scaled)
    exps = [math.exp(x - m) for x in scaled]
    denom = sum(exps)
    if denom <= 0.0:
        uniform = 1.0 / len(logits)
        return [uniform for _ in logits]
    return [e / denom for e in exps]


def compute_normalized_free_energy(logits: list[float], temperature: float = 1.0) -> float:
    """Compute size-invariant Helmholtz free energy E(x) = -T * (LSE(z/T) - ln(N))."""
    if not logits:
        return 0.0
    scaled = [x / temperature for x in logits]
    lse = stable_logsumexp(scaled)
    return -temperature * (lse - math.log(len(logits)))


def compute_ece(confidences: list[float], labels: list[int], n_bins: int = 10) -> float:
    """Compute Expected Calibration Error across confidence buckets with zero-count guard."""
    if not confidences or len(confidences) != len(labels):
        return 0.0
    total = len(confidences)
    ece = 0.0
    for bin_idx in range(n_bins):
        low = bin_idx / n_bins
        high = (bin_idx + 1) / n_bins
        indices = [
            i for i, conf in enumerate(confidences)
            if (low <= conf <= high if bin_idx == n_bins - 1 else low <= conf < high)
        ]
        if not indices:
            continue
        avg_conf = sum(confidences[i] for i in indices) / len(indices)
        avg_acc = sum(labels[i] for i in indices) / len(indices)
        ece += (len(indices) / total) * abs(avg_acc - avg_conf)
    return ece


def calibrate_temperature(
    logit_rows: list[list[float]],
    target_indices: list[int],
) -> CalibrationReport:
    """Grid-search temperature minimizing NLL/ECE on validation logits."""
    if not logit_rows or len(logit_rows) != len(target_indices):
        return CalibrationReport(raw_ece=0.0, calibrated_ece=0.0, optimal_temperature=1.0, sample_count=0)

    raw_confs: list[float] = []
    raw_hits: list[int] = []
    for logits, target in zip(logit_rows, target_indices):
        probs = stable_softmax(logits, temperature=1.0)
        pred = max(range(len(probs)), key=lambda idx: probs[idx])
        raw_confs.append(probs[pred])
        raw_hits.append(1 if pred == target else 0)
    raw_ece = compute_ece(raw_confs, raw_hits)

    best_temp = 1.0
    best_nll = float("inf")
    for step in range(5, 50):
        temp = step * 0.1
        nll = 0.0
        for logits, target in zip(logit_rows, target_indices):
            probs = stable_softmax(logits, temperature=temp)
            nll -= math.log(max(probs[target], 1e-12))
        if nll < best_nll:
            best_nll = nll
            best_temp = temp

    cal_confs: list[float] = []
    cal_hits: list[int] = []
    for logits, target in zip(logit_rows, target_indices):
        probs = stable_softmax(logits, temperature=best_temp)
        pred = max(range(len(probs)), key=lambda idx: probs[idx])
        cal_confs.append(probs[pred])
        cal_hits.append(1 if pred == target else 0)
    cal_ece = compute_ece(cal_confs, cal_hits)

    return CalibrationReport(
        raw_ece=raw_ece,
        calibrated_ece=cal_ece,
        optimal_temperature=round(best_temp, 2),
        sample_count=len(logit_rows),
    )


def score_authorized_clauses(
    query: str,
    clauses: tuple[dict[str, Any], ...],
    sparse_weight: float = 0.58,
    dense_weight: float = 0.42,
    clause_number_boost: float = 3.5,
    bm25_k1: float = 1.4,
    bm25_b: float = 0.72,
    temperature: float = 1.35,
    retro_locked: bool = False,
    basis_date: str = "",
) -> tuple[list[RetrievalCandidate], float, float]:
    """Score pre-pruned active clauses using BM25 + dense cosine + exact clause number bonus."""
    if not clauses:
        return [], 0.0, 0.0

    q_tokens = tokenize_fire_text(query)
    q_counts = Counter(q_tokens)
    q_dense = dense_fire_embedding(query)

    doc_tokens_list: list[list[str]] = []
    doc_freq: Counter[str] = Counter()
    for clause in clauses:
        doc_str = " ".join(
            [
                clause.get("clause_code", ""),
                clause.get("standard_code", ""),
                clause.get("standard_title", ""),
                " ".join(clause.get("building_categories", [])),
                " ".join(clause.get("fire_resistance_grades", [])),
                " ".join(clause.get("keywords", [])),
                clause.get("raw_text", ""),
            ]
        )
        toks = tokenize_fire_text(doc_str)
        doc_tokens_list.append(toks)
        for unique_tok in set(toks):
            doc_freq[unique_tok] += 1

    n_docs = len(clauses)
    avg_dl = sum(len(t) for t in doc_tokens_list) / max(n_docs, 1)

    scored_rows: list[tuple[dict[str, Any], float, float, float, float, tuple[str, ...]]] = []
    query_upper = query.upper()
    max_alignment = 0.0

    for clause, d_toks in zip(clauses, doc_tokens_list):
        d_counts = Counter(d_toks)
        dl = max(len(d_toks), 1)
        bm25_val = 0.0
        matched: list[str] = []

        for q_tok, q_tf in q_counts.items():
            tf = d_counts.get(q_tok, 0)
            if tf <= 0:
                continue
            matched.append(q_tok)
            df = doc_freq[q_tok]
            idf = math.log(1.0 + (n_docs - df + 0.5) / (df + 0.5))
            denom = tf + bm25_k1 * (1.0 - bm25_b + bm25_b * (dl / max(avg_dl, 1.0)))
            bm25_val += idf * ((tf * (bm25_k1 + 1.0)) / max(denom, 1e-9)) * min(q_tf, 2)

        d_str = " ".join(
            [
                " ".join(clause.get("building_categories", [])),
                " ".join(clause.get("keywords", [])),
                clause.get("raw_text", ""),
            ]
        )
        dense_cos = max(0.0, cosine_similarity(q_dense, dense_fire_embedding(d_str)))
        code_bonus = clause_number_boost if clause["clause_code"].upper() in query_upper else 0.0

        # Alignment measure combines sparse overlap presence and dense semantic cosine
        sparse_norm = min(1.0, bm25_val / 6.0)
        alignment = 0.55 * sparse_norm + 0.45 * dense_cos + (0.3 if code_bonus > 0.0 else 0.0)
        if alignment > max_alignment:
            max_alignment = alignment

        # Center logit around baseline 1.65 so OOD queries yield negative logits
        raw_logit = (sparse_weight * bm25_val) + (dense_weight * dense_cos * 5.0) + code_bonus - 1.65
        scored_rows.append((clause, bm25_val, dense_cos, code_bonus, raw_logit, tuple(sorted(set(matched)))))

    logits = [row[4] for row in scored_rows]
    probs = stable_softmax(logits, temperature=temperature)
    free_energy = compute_normalized_free_energy(logits, temperature=temperature)

    candidates: list[RetrievalCandidate] = []
    for (clause, sparse_val, dense_val, bonus_val, raw_logit, matched_terms), prob in zip(scored_rows, probs):
        status = clause.get("status", "ACTIVE")
        note = ""
        if retro_locked and status == "SUPERSEDED":
            note = (
                f"复盘沿用原验收日期 {basis_date or clause.get('eff_from', '')} 生效的原版本"
                f"（{clause.get('standard_code', '')} {clause.get('version_tag', '')}）"
            )
        candidates.append(
            RetrievalCandidate(
                clause_id=clause["clause_id"],
                clause_code=clause["clause_code"],
                standard_code=clause["standard_code"],
                version_tag=clause["version_tag"],
                raw_text=clause["raw_text"],
                sparse_score=sparse_val,
                dense_score=dense_val,
                exact_code_bonus=bonus_val,
                raw_logit=raw_logit,
                calibrated_prob=prob,
                matched_terms=matched_terms,
                status=status,
                superseded_by_id=clause.get("superseded_by_id"),
                applicable_version_note=note,
            )
        )

    candidates.sort(key=lambda item: (item.raw_logit, item.calibrated_prob), reverse=True)
    return candidates, free_energy, max_alignment


def evaluate_retrieval_metrics(
    ranked_predictions: list[list[str]],
    relevant_sets: list[set[str]],
    k: int = 3,
) -> RetrievalEvalMetrics:
    """Evaluate retrieval metrics safely handling empty positive sets without 0/0 crashes."""
    if not ranked_predictions or len(ranked_predictions) != len(relevant_sets):
        return RetrievalEvalMetrics(
            precision_at_k=0.0,
            recall_at_k=0.0,
            mrr=0.0,
            pr_auc=0.0,
            total_queries=0,
            empty_positive_queries=0,
            status_code="EMPTY_EVAL_SET",
        )

    p_sum = 0.0
    r_sum = 0.0
    mrr_sum = 0.0
    ap_sum = 0.0
    empty_pos = 0
    non_empty = 0

    for preds, rel in zip(ranked_predictions, relevant_sets):
        if not rel:
            empty_pos += 1
            continue
        non_empty += 1
        top_preds = preds[:k]
        hits = sum(1 for cid in top_preds if cid in rel)
        p_sum += hits / max(len(top_preds), 1)
        r_sum += hits / len(rel)

        rr = 0.0
        for rank_idx, cid in enumerate(preds, start=1):
            if cid in rel:
                rr = 1.0 / rank_idx
                break
        mrr_sum += rr

        rel_hits = 0
        prec_accum = 0.0
        for rank_idx, cid in enumerate(preds, start=1):
            if cid in rel:
                rel_hits += 1
                prec_accum += rel_hits / rank_idx
        ap_sum += prec_accum / len(rel)

    if non_empty == 0:
        return RetrievalEvalMetrics(
            precision_at_k=0.0,
            recall_at_k=0.0,
            mrr=0.0,
            pr_auc=0.0,
            total_queries=len(ranked_predictions),
            empty_positive_queries=empty_pos,
            status_code="ALL_EMPTY_POSITIVE_SETS",
        )

    return RetrievalEvalMetrics(
        precision_at_k=p_sum / non_empty,
        recall_at_k=r_sum / non_empty,
        mrr=mrr_sum / non_empty,
        pr_auc=ap_sum / non_empty,
        total_queries=len(ranked_predictions),
        empty_positive_queries=empty_pos,
        status_code="OK",
    )
