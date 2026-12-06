"""Independent unit tests for fire_dialog_rewriter (including )."""

from __future__ import annotations

import unittest

from fire_code_rag.fire_dialog_rewriter import (
    DialogRewriteRequest,
    FireDialogRewriterService,
)


class TestFireDialogRewriter(unittest.TestCase):
    """Contract and UTF-8 byte-offset tests for multi-turn dialog rewriting."""

    def setUp(self) -> None:
        self.service = FireDialogRewriterService()

    def test_multi_turn_building_category_and_grade_resolution(self) -> None:
        req = DialogRewriteRequest(
            session_id="sess-01",
            utterance="请核查该建筑地上防火分区最大允许建筑面积。",
            history_turns=("西湖区某58米一级耐火等级一类高层公共建筑，地上已设自动喷水灭火系统。",),
        )
        res = self.service.rewrite(req)
        self.assertTrue(res.coreference_applied)
        self.assertEqual(res.context.building_category, "一类高层公共建筑")
        self.assertEqual(res.context.fire_resistance_grade, "一级")
        self.assertEqual(res.context.building_height_m, 58.0)
        self.assertTrue(res.context.has_sprinkler)
        self.assertIn("一类高层公共建筑", res.rewritten_query)
        self.assertIn("一级耐火等级", res.rewritten_query)

    def test_fullwidth_emoji_combining_utf8_byte_offset_exactness(self) -> None:
        """Verify fullwidth ASCII, 4-byte emoji, and combining mark map back to exact raw UTF-8 bytes."""
        raw = "请按ＧＢ５５０３７　４．１．４核查🔥该建筑，注意e\u0301标志。"
        req = DialogRewriteRequest(
            session_id="guard_45-sess",
            utterance=raw,
            history_turns=("核验二级耐火等级高层住宅（建筑高度６２ｍ）。",),
        )
        res = self.service.rewrite(req)
        raw_bytes = raw.encode("utf-8")

        self.assertGreaterEqual(len(res.entity_spans), 2)
        for span in res.entity_spans:
            sliced = raw_bytes[span.orig_byte_start : span.orig_byte_end].decode("utf-8")
            self.assertEqual(sliced, span.raw_substring)
            self.assertEqual(raw[span.orig_char_start : span.orig_char_end], span.raw_substring)

        clause_span = next(s for s in res.entity_spans if s.entity_type == "CLAUSE_CODE")
        self.assertEqual(clause_span.normalized_value, "4.1.4")
        self.assertEqual(clause_span.raw_substring, "ＧＢ５５０３７　４．１．４")

        anaphora_span = next(s for s in res.entity_spans if s.entity_type == "ANAPHORA")
        self.assertEqual(anaphora_span.raw_substring, "该建筑")
        self.assertEqual(anaphora_span.resolved_to, "高层住宅")

        offset_map = self.service.inspect_offsets(raw)
        e_idx = offset_map.normalized_text.index("e")
        _, _, b_s, b_e, recovered = offset_map.slice_raw_by_norm_span(e_idx, e_idx + 1)
        self.assertEqual(recovered, "e\u0301")
        self.assertEqual(raw_bytes[b_s:b_e].decode("utf-8"), "e\u0301")

    def test_incremental_session_turns_inherit_latest_attributes(self) -> None:
        turns = [
            "北仑港区二级耐火等级丙类多层厂房。",
            "这类厂房安全出口距离怎么要求？",
        ]
        results = self.service.rewrite_session_turns("sess-inc", turns)
        self.assertEqual(len(results), 2)
        self.assertFalse(results[0].coreference_applied)
        self.assertTrue(results[1].coreference_applied)
        self.assertIn("丙类多层厂房", results[1].rewritten_query)

    def test_anaphora_grade_resolution(self) -> None:
        req = DialogRewriteRequest(
            session_id="sess-grade",
            utterance="上述耐火等级下消防电梯载重量标准是什么？",
            history_turns=("某一级耐火等级一类高层公共建筑。",),
        )
        res = self.service.rewrite(req)
        self.assertIn("一级耐火等级", res.rewritten_query)
        self.assertNotIn("上述耐火等级", res.rewritten_query)

    def test_empty_utterance_rejected(self) -> None:
        req = DialogRewriteRequest(session_id="s1", utterance="   ")
        with self.assertRaises(ValueError):
            self.service.rewrite(req)

    def test_empty_session_id_rejected(self) -> None:
        req = DialogRewriteRequest(session_id="", utterance="核查防火分区")
        with self.assertRaises(ValueError):
            self.service.rewrite(req)


if __name__ == "__main__":
    unittest.main()
