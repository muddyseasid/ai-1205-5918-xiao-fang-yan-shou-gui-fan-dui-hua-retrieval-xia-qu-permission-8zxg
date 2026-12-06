"""Core NFKC/fullwidth offset mapping and multi-turn fire-code coreference resolution."""

from __future__ import annotations

import re
import unicodedata

from .contracts import DialogTurnContext, EntitySpan, NormalizedOffsetMap

BUILDING_CATEGORIES = (
    "一类高层公共建筑",
    "二类高层公共建筑",
    "涉密战备地下指挥所", "涉密地下指挥所",
    "地下轨道枢纽",
    "高层住宅",
    "丙类多层厂房",
    "丙类厂房",
    "地下汽车库",
    "地下车库",
    "养老设施",
    "老年人照料设施",
    "临港仓储",
    "民用建筑",
    "战备工程",
)

FIRE_RESISTANCE_PATTERNS = (
    (re.compile(r"一、二级耐火等级|一二级耐火等级"), "一、二级"),
    (re.compile(r"一级耐火等级|耐火等级一级|一级"), "一级"),
    (re.compile(r"二级耐火等级|耐火等级二级|二级"), "二级"),
    (re.compile(r"三级耐火等级|耐火等级三级|三级"), "三级"),
)

FACILITY_TERMS = (
    "自动喷水灭火系统",
    "自动灭火系统",
    "七氟丙烷气体灭火系统",
    "消防电梯",
    "防烟楼梯间",
    "火灾自动报警系统",
    "机械排烟",
    "防火分区",
    "安全出口",
    "泄压口",
    "事故废水导流收集池",
    "事故收集池",
)

ANAPHORA_MARKERS = (
    "该建筑",
    "这类厂房",
    "上述场所",
    "上述耐火等级",
    "该场所",
    "该车库",
    "同前",
    "前述建筑",
    "前述地下室",
)

CLAUSE_CODE_RE = re.compile(r"(?:GB\s*\d{5}(?:-\d{4})?\s*)?(\d+\.\d+\.\d+)")
HEIGHT_RE = re.compile(r"(?:建筑高度|高度)?(?:大于|超过)?\s*(\d+(?:\.\d+)?)\s*(?:m|米)", re.IGNORECASE)


def normalize_with_offsets(raw_text: str) -> NormalizedOffsetMap:
    """Normalize fullwidth/NFKC characters and combining marks while tracking exact UTF-8 byte spans."""
    norm_chars: list[str] = []
    char_spans: list[tuple[int, int]] = []
    byte_spans: list[tuple[int, int]] = []

    byte_cursor = 0
    for char_idx, ch in enumerate(raw_text):
        ch_byte_len = len(ch.encode("utf-8"))
        ch_byte_start = byte_cursor
        ch_byte_end = byte_cursor + ch_byte_len
        byte_cursor = ch_byte_end

        if unicodedata.category(ch) == "Mn":
            # Attach combining mark (e.g., U+0301) to the preceding normalized glyph span
            if norm_chars:
                prev_c_start, _ = char_spans[-1]
                prev_b_start, _ = byte_spans[-1]
                char_spans[-1] = (prev_c_start, char_idx + 1)
                byte_spans[-1] = (prev_b_start, ch_byte_end)
            continue

        folded = unicodedata.normalize("NFKC", ch)
        if not folded:
            continue
        for sub_ch in folded:
            norm_chars.append(sub_ch)
            char_spans.append((char_idx, char_idx + 1))
            byte_spans.append((ch_byte_start, ch_byte_end))

    return NormalizedOffsetMap(
        raw_text=raw_text,
        normalized_text="".join(norm_chars),
        char_spans=tuple(char_spans),
        byte_spans=tuple(byte_spans),
    )


def extract_turn_context(history_turns: tuple[str, ...]) -> DialogTurnContext:
    """Accumulate nearest valid building category, fire grade, height, and facility across history."""
    building_category = ""
    fire_grade = ""
    height_m: float | None = None
    has_sprinkler: bool | None = None
    facility_focus = ""
    clause_codes: list[str] = []

    for turn in history_turns:
        norm = normalize_with_offsets(turn).normalized_text
        for cat in BUILDING_CATEGORIES:
            if cat in norm:
                building_category = cat
                break
        for pattern, grade_label in FIRE_RESISTANCE_PATTERNS:
            if pattern.search(norm):
                fire_grade = grade_label
                break
        h_match = HEIGHT_RE.search(norm)
        if h_match:
            height_m = float(h_match.group(1))
        if "自动喷水" in norm or "自动灭火" in norm:
            has_sprinkler = True
        elif "未设自喷" in norm or "无自动灭火" in norm:
            has_sprinkler = False
        for fac in FACILITY_TERMS:
            if fac in norm:
                facility_focus = fac
                break
        for c_match in CLAUSE_CODE_RE.finditer(norm):
            code = c_match.group(1)
            if code not in clause_codes:
                clause_codes.append(code)

    return DialogTurnContext(
        building_category=building_category,
        fire_resistance_grade=fire_grade,
        building_height_m=height_m,
        has_sprinkler=has_sprinkler,
        facility_focus=facility_focus,
        referenced_clause_codes=tuple(clause_codes),
    )


def extract_entity_spans(offset_map: NormalizedOffsetMap, context: DialogTurnContext) -> tuple[EntitySpan, ...]:
    """Locate clause codes, building types, fire grades, and anaphora with raw byte offsets."""
    norm = offset_map.normalized_text
    spans: list[EntitySpan] = []
    seen_ranges: set[tuple[int, int]] = set()

    def _add_span(etype: str, val: str, start: int, end: int, resolved_to: str = "") -> None:
        if (start, end) in seen_ranges:
            return
        seen_ranges.add((start, end))
        oc_s, oc_e, ob_s, ob_e, recovered = offset_map.slice_raw_by_norm_span(start, end)
        spans.append(
            EntitySpan(
                entity_type=etype,
                normalized_value=val,
                raw_substring=recovered,
                norm_start=start,
                norm_end=end,
                orig_char_start=oc_s,
                orig_char_end=oc_e,
                orig_byte_start=ob_s,
                orig_byte_end=ob_e,
                resolved_to=resolved_to,
            )
        )

    for match in CLAUSE_CODE_RE.finditer(norm):
        _add_span("CLAUSE_CODE", match.group(1), match.start(), match.end())

    for cat in BUILDING_CATEGORIES:
        idx = norm.find(cat)
        if idx >= 0:
            _add_span("BUILDING_CATEGORY", cat, idx, idx + len(cat))
            break

    for pattern, grade_label in FIRE_RESISTANCE_PATTERNS:
        m = pattern.search(norm)
        if m:
            _add_span("FIRE_RESISTANCE_GRADE", grade_label, m.start(), m.end())
            break

    for marker in ANAPHORA_MARKERS:
        idx = norm.find(marker)
        if idx >= 0:
            target = context.building_category or context.facility_focus or ""
            if "耐火等级" in marker and context.fire_resistance_grade:
                target = f"{context.fire_resistance_grade}耐火等级"
            _add_span("ANAPHORA", marker, idx, idx + len(marker), resolved_to=target)

    spans.sort(key=lambda item: item.orig_byte_start)
    return tuple(spans)


def rewrite_with_coreference(
    utterance: str,
    history_turns: tuple[str, ...],
) -> tuple[NormalizedOffsetMap, DialogTurnContext, tuple[EntitySpan, ...], str, bool]:
    """Normalize text, resolve multi-turn coreferences, and synthesize standalone retrieval query."""
    offset_map = normalize_with_offsets(utterance)
    prior_ctx = extract_turn_context(history_turns)
    merged_ctx = extract_turn_context(history_turns + (utterance,))
    spans = extract_entity_spans(offset_map, prior_ctx)

    rewritten = offset_map.normalized_text
    coref_applied = False

    # Replace anaphoric tokens with resolved domain entities
    for span in spans:
        if span.entity_type == "ANAPHORA" and span.resolved_to:
            rewritten = rewritten.replace(span.normalized_value, span.resolved_to)
            coref_applied = True

    prefix_parts: list[str] = []
    if prior_ctx.building_category and prior_ctx.building_category not in rewritten:
        prefix_parts.append(prior_ctx.building_category)
        coref_applied = True
    if prior_ctx.fire_resistance_grade and prior_ctx.fire_resistance_grade not in rewritten:
        prefix_parts.append(f"{prior_ctx.fire_resistance_grade}耐火等级")
        coref_applied = True
    if prior_ctx.building_height_m is not None and f"{int(prior_ctx.building_height_m)}" not in rewritten:
        prefix_parts.append(f"建筑高度{prior_ctx.building_height_m:g}m")
        coref_applied = True
    if prior_ctx.has_sprinkler is True and "自动" not in rewritten:
        prefix_parts.append("设置自动喷水灭火系统")
        coref_applied = True

    if prefix_parts:
        rewritten = f"[{' '.join(prefix_parts)}] {rewritten}"

    return offset_map, merged_ctx, spans, rewritten, coref_applied
