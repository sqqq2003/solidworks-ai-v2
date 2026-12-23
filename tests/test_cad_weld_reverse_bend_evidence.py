# -*- coding: utf-8 -*-
"""阶段 2 CAD/DXF 识别专项合成测试：焊接线与反刀折弯文字依据优先、显式保留歧义（纯离线，不改动客户原图）。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from batch_line_scope import analyze_special_note_spatial_scope, audit_profile_line_text_evidence
from cad_analyzer import analyze_dxf
from drawing_notes import line_instruction_intent
from drawing_understanding import inspect_drawing, summary
from line_role_review import audit_line_role_review_text_evidence, make_line_role_review


class CadWeldAndReverseBendEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _new_doc(self):
        doc = ezdxf.new()
        doc.units = 4
        return doc, doc.modelspace()

    def test_1_mtext_formatting_decoded_and_negation_conflicts_stay_ambiguous(self):
        self.assertEqual(line_instruction_intent(r"{\H0.7x;反刀\P折弯}"), "reverse_bend")
        self.assertEqual(line_instruction_intent(r"\A1;焊接\P定位线"), "non_bend_mark")
        self.assertEqual(line_instruction_intent(r"201\U+710A\U+63A5\U+7EBF"), "non_bend_mark")
        self.assertEqual(line_instruction_intent("此处满焊"), "weld_instruction")
        for ambiguous in ("不是反折", "不用反刀", "不要焊接", "禁止焊接", "正刀/反刀", "折弯或焊接", "反刀并满焊"):
            with self.subTest(text=ambiguous):
                self.assertEqual(line_instruction_intent(ambiguous), "ambiguous_mark_note")

    def test_2_leader_linked_weld_mark_carries_exact_text_evidence_only_for_target_line(self):
        doc, msp = self._new_doc()
        doc.layers.new("BEND", dxfattribs={"color": 1})
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
        l_weld = msp.add_line((30, 0), (30, 60), dxfattribs={"layer": "BEND"})
        l_bend = msp.add_line((70, 0), (70, 60), dxfattribs={"layer": "BEND"})
        note = msp.add_mtext("焊接定位线，不用折弯", dxfattribs={"insert": (130, 70), "char_height": 3})
        leader = msp.add_leader([(30, 30), (90, 55), (130, 70)])
        leader.dxf.annotation_handle = note.dxf.handle

        path = self.root / "weld_mark_leader.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        s = summary(ev)

        rows_by_handle = {r["source_handle"]: r for r in ev["entities"]}
        id_weld = rows_by_handle[l_weld.dxf.handle]["id"]
        id_bend = rows_by_handle[l_bend.dxf.handle]["id"]

        audit = ev["text_evidence_audit"]
        self.assertEqual(len(audit["welding_line_candidates"]), 1)
        wc = audit["welding_line_candidates"][0]
        self.assertEqual(wc["entity_id"], id_weld)
        self.assertTrue(wc["has_text_evidence"])
        self.assertEqual(wc["source_texts"], ["焊接定位线，不用折弯"])
        self.assertIn("role_conflict", wc["pending"])
        self.assertIn("non_bend_callout_evidence_requires_review", wc["pending"])

        roles = {r["entity_id"]: r for r in ev["region_analysis"]["roles"]}
        self.assertEqual(roles[id_weld]["text_evidence_status"], "leader_linked_text")
        self.assertEqual(roles[id_bend]["text_evidence_status"], "style_only_no_text_evidence")
        self.assertNotIn("non_bend_callout_evidence_requires_review", roles[id_bend]["pending"])
        self.assertEqual(s["text_evidence_summary"]["welding_line_candidate_count"], 1)

    def test_3_weld_instruction_leader_linked_and_preserved_as_pending_conflict(self):
        doc, msp = self._new_doc()
        doc.layers.new("BEND", dxfattribs={"color": 5})
        msp.add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
        l1 = msp.add_line((40, 0), (40, 40), dxfattribs={"layer": "BEND"})
        note = msp.add_mtext("此处点焊 3 处", dxfattribs={"insert": (100, 50), "char_height": 3})
        leader = msp.add_leader([(40, 20), (85, 45), (100, 50)])
        leader.dxf.annotation_handle = note.dxf.handle

        path = self.root / "weld_instruction.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        l1_id = next(r["id"] for r in ev["entities"] if r["source_handle"] == l1.dxf.handle)
        wc = ev["text_evidence_audit"]["welding_line_candidates"][0]
        self.assertEqual(wc["entity_id"], l1_id)
        self.assertEqual(wc["roles"], ["weld_instruction_target"])
        self.assertIn("weld_callout_evidence_requires_review", wc["pending"])
        self.assertIn("role_conflict", wc["pending"])
        bend_feat = next(f for f in ev["proposed_plan"]["features"] if l1_id in f["sources"])
        self.assertIn("weld_callout_evidence_requires_review", bend_feat["pending_reasons"])

    def test_4_reverse_bend_leader_links_text_evidence_and_requires_direction_ref(self):
        doc, msp = self._new_doc()
        doc.layers.new("BEND", dxfattribs={"color": 1})
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
        l_rev = msp.add_line((35, 0), (35, 50), dxfattribs={"layer": "BEND"})
        note = msp.add_mtext("反刀折弯 90°", dxfattribs={"insert": (120, 60), "char_height": 3})
        leader = msp.add_leader([(35, 25), (90, 50), (120, 60)])
        leader.dxf.annotation_handle = note.dxf.handle

        path = self.root / "reverse_bend.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        l_rev_id = next(r["id"] for r in ev["entities"] if r["source_handle"] == l_rev.dxf.handle)
        revs = ev["text_evidence_audit"]["reverse_bend_candidates"]
        self.assertEqual(len(revs), 1)
        self.assertEqual(revs[0]["entity_id"], l_rev_id)
        self.assertEqual(revs[0]["source_texts"], ["反刀折弯 90°"])
        self.assertTrue(revs[0]["has_text_evidence"])
        self.assertIn("reverse_bend_direction_reference_required", revs[0]["pending"])
        self.assertFalse(ev["text_evidence_audit"]["confirmed"])

    def test_5_competing_weld_and_reverse_callouts_on_same_line_keep_conflict_explicit(self):
        doc, msp = self._new_doc()
        line = msp.add_line((0, 0), (0, 50))
        n1 = msp.add_mtext("焊接线", dxfattribs={"insert": (30, 40), "char_height": 3})
        ld1 = msp.add_leader([(0, 20), (20, 35), (30, 40)])
        ld1.dxf.annotation_handle = n1.dxf.handle
        n2 = msp.add_mtext("反刀折弯", dxfattribs={"insert": (30, 10), "char_height": 3})
        ld2 = msp.add_leader([(0, 30), (20, 15), (30, 10)])
        ld2.dxf.annotation_handle = n2.dxf.handle

        path = self.root / "dual_callout_conflict.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        line_id = next(r["id"] for r in ev["entities"] if r["source_handle"] == line.dxf.handle)
        role_row = next(r for r in ev["region_analysis"]["roles"] if r["entity_id"] == line_id)
        self.assertIn("conflicting_text_callouts", role_row["pending"])
        self.assertIn("role_conflict", role_row["pending"])
        conflicts = [a for a in ev["text_evidence_audit"]["explicit_ambiguities"] if a["kind"] == "entity_role_or_callout_conflict"]
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(set(conflicts[0]["source_texts"]), {"焊接线", "反刀折弯"})

    def test_6_intersection_leader_marks_neither_but_retains_explicit_ambiguity_on_entities(self):
        doc, msp = self._new_doc()
        la = msp.add_line((0, 0), (20, 0))
        lb = msp.add_line((10, -10), (10, 10))
        note = msp.add_mtext("反刀折弯", dxfattribs={"insert": (40, 30), "char_height": 3})
        leader = msp.add_leader([(10, 0), (25, 20), (40, 30)])
        leader.dxf.annotation_handle = note.dxf.handle

        path = self.root / "intersection_ambiguity.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        roles = {r["entity_id"]: r for r in ev["region_analysis"]["roles"]}
        id_a = next(r["id"] for r in ev["entities"] if r["source_handle"] == la.dxf.handle)
        id_b = next(r["id"] for r in ev["entities"] if r["source_handle"] == lb.dxf.handle)

        # 交点歧义不提升 leader_annotation，但两线均挂出明确歧义原因与原文字
        for eid in (id_a, id_b):
            self.assertFalse(any(c["basis"] == "leader_annotation" for c in roles[eid]["candidates"]))
            self.assertEqual(roles[eid]["text_evidence_status"], "ambiguous_callout_hit")
            self.assertIn("ambiguous_callout_intersection", roles[eid]["pending"])
            self.assertEqual(roles[eid]["ambiguous_callout_hits"][0]["source_texts"], ["反刀折弯"])
        for f in ev["proposed_plan"]["features"]:
            self.assertIn("ambiguous_callout_requires_review", f["pending_reasons"])

    def test_7_red_or_weld_layer_without_text_evidence_flagged_as_style_only(self):
        doc, msp = self._new_doc()
        doc.layers.new("WELD", dxfattribs={"color": 7})
        msp.add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
        l_red = msp.add_line((25, 0), (25, 40), dxfattribs={"color": 1})
        l_weld_layer = msp.add_line((55, 0), (55, 40), dxfattribs={"layer": "WELD"})

        path = self.root / "style_only_no_text.dxf"
        doc.saveas(path)
        ev = inspect_drawing(path)
        audit = ev["text_evidence_audit"]
        self.assertEqual(audit["welding_line_candidates"], [])
        self.assertEqual(audit["reverse_bend_candidates"], [])
        style_ids = {row["entity_id"] for row in audit["style_only_without_text_evidence"]}
        id_red = next(r["id"] for r in ev["entities"] if r["source_handle"] == l_red.dxf.handle)
        id_wl = next(r["id"] for r in ev["entities"] if r["source_handle"] == l_weld_layer.dxf.handle)
        self.assertEqual(style_ids, {id_red, id_wl})
        self.assertTrue(audit["has_unresolved_ambiguity"])
        self.assertEqual(summary(ev)["text_evidence_summary"]["style_only_without_text_evidence_count"], 2)

    def test_8_unlinked_note_near_multi_line_part_flags_competing_lines_ambiguity(self):
        doc, msp = self._new_doc()
        doc.layers.new("BEND", dxfattribs={"color": 1})
        msp.add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
        msp.add_line((40, 0), (40, 60), dxfattribs={"layer": "BEND"})
        msp.add_line((80, 0), (80, 60), dxfattribs={"layer": "BEND"})
        msp.add_text("反刀折弯", dxfattribs={"insert": (60, 75), "height": 4})

        path = self.root / "multiline_unlinked.dxf"
        doc.saveas(path)
        analysis = analyze_dxf(path)
        ev = inspect_drawing(path)
        scope = analyze_special_note_spatial_scope(analysis)
        prof = scope["profiles"][0]
        self.assertTrue(prof["has_local_special_note"])
        self.assertEqual(len(prof["line_ambiguities"]), 1)
        self.assertEqual(prof["line_ambiguities"][0]["reason"], "multi_line_target_ambiguous")
        self.assertEqual(len(prof["line_ambiguities"][0]["competing_bend_indices"]), 2)

        line_audit = audit_profile_line_text_evidence(analysis, 0, callout_analysis=ev["callout_analysis"])
        self.assertTrue(line_audit["has_unresolved_ambiguity"])
        self.assertTrue(any(a.get("kind") == "callout_unresolved" for a in line_audit["explicit_ambiguities"]))

    def test_9_audit_line_role_review_checks_text_evidence_and_part_isolation(self):
        doc, msp = self._new_doc()
        doc.layers.new("BEND", dxfattribs={"color": 1})
        # 零件 1（左侧）：仅有红线与普通折弯轮廓，全图无任何焊接或反刀文字
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
        msp.add_line((30, 0), (30, 50), dxfattribs={"color": 1})
        msp.add_line((70, 0), (70, 50), dxfattribs={"layer": "BEND"})
        path_no_text = self.root / "review_no_text.dxf"
        doc.saveas(path_no_text)

        analysis_no_text = analyze_dxf(path_no_text)
        review_claimed = make_line_role_review(
            analysis_no_text, 0, {0: "mark", 1: "reverse_bend"}, confirmed=True, confirmed_by="质检甲"
        )
        audit_missing = audit_line_role_review_text_evidence(analysis_no_text, 0, review_claimed)
        self.assertTrue(audit_missing["has_missing_text_evidence"])
        self.assertEqual(
            {item["reason"] for item in audit_missing["missing_evidence_items"]},
            {"mark_role_missing_text_evidence", "reverse_bend_missing_text_evidence"},
        )

        # 混合在同一句的注记显式标为 ambiguous_mark_note
        self.assertEqual(line_instruction_intent("L1 焊接线不折，L2 反刀折弯"), "ambiguous_mark_note")

        # 两条分立的独立文字注记 + 远离右侧的无注记零件：验证各自独立文字依据成立且分件隔离
        msp.add_text("L1 焊接线，不用折弯", dxfattribs={"insert": (25, 65), "height": 3})
        msp.add_text("L2 反刀折弯", dxfattribs={"insert": (75, 65), "height": 3})
        msp.add_lwpolyline([(500, 0), (600, 0), (600, 50), (500, 50)], close=True)
        msp.add_line((550, 0), (550, 50), dxfattribs={"layer": "BEND"})
        path_with_text = self.root / "review_with_text.dxf"
        doc.saveas(path_with_text)
        analysis_with_text = analyze_dxf(path_with_text)
        ev_with_text = inspect_drawing(path_with_text)

        from cad_analyzer import primitive_bounds
        from line_role_review import candidate_indices

        left_idx = next(i for i, p in enumerate(analysis_with_text.profiles) if primitive_bounds(p)[2] < 200.0)
        right_idx = next(i for i, p in enumerate(analysis_with_text.profiles) if primitive_bounds(p)[0] >= 400.0)
        scope_split = analyze_special_note_spatial_scope(analysis_with_text)
        self.assertTrue(scope_split["profiles"][left_idx]["has_local_special_note"])
        self.assertFalse(scope_split["profiles"][right_idx]["has_local_special_note"])

        cands = candidate_indices(analysis_with_text, left_idx)
        review_ok = make_line_role_review(
            analysis_with_text, left_idx, {cands[0]: "mark", cands[1]: "reverse_bend"}, confirmed=True, confirmed_by="质检甲"
        )
        audit_ok = audit_line_role_review_text_evidence(
            analysis_with_text, left_idx, review_ok, callout_analysis=ev_with_text["callout_analysis"]
        )
        self.assertTrue(audit_ok["has_mark_text_evidence"])
        self.assertTrue(audit_ok["has_reverse_bend_text_evidence"])
        self.assertFalse(audit_ok["has_missing_text_evidence"])
        # 因为两段文字都没有用引线箭头绑定具体直线，显式保留歧义，不得擅自认为已确定对应关系
        self.assertTrue(audit_ok["explicit_ambiguities"])


if __name__ == "__main__":
    unittest.main()
