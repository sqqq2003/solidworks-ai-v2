# -*- coding: utf-8 -*-
"""专项回归测试：标注/中心线图层隔离、倒 T 轮廓与折弯线内拐角搭接、孔槽归属与文字板厚保留。"""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf
from ezdxf import units

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from batch_export import discover_sheet_parts
from cad_analyzer import analyze_cad_file, analyze_dxf, primitive_bounds
from profile_selection import candidate_profile_indices, contained_hole_indices
from sheet_batch_review import inspect_sheet_batch

REAL_PUSHER_DXF = Path(
    r"D:\工程\滚筒工程\滚筒\直滚筒\1.0米无动力滚筒线（台面650H）\总装\推包模组下料图_720滚筒.dxf"
)


def _add_obround_slot(
    msp,
    cx: float,
    cy: float,
    width: float,
    length: float,
    *,
    vertical: bool = True,
    layer: str = "OUTLINE",
) -> None:
    r = width / 2.0
    half_straight = (length - width) / 2.0
    if vertical:
        msp.add_arc((cx, cy + half_straight), r, 0.0, 180.0, dxfattribs={"layer": layer})
        msp.add_arc((cx, cy - half_straight), r, 180.0, 360.0, dxfattribs={"layer": layer})
        msp.add_line((cx - r, cy - half_straight), (cx - r, cy + half_straight), dxfattribs={"layer": layer})
        msp.add_line((cx + r, cy - half_straight), (cx + r, cy + half_straight), dxfattribs={"layer": layer})
    else:
        msp.add_arc((cx + half_straight, cy), r, 270.0, 90.0, dxfattribs={"layer": layer})
        msp.add_arc((cx - half_straight, cy), r, 90.0, 270.0, dxfattribs={"layer": layer})
        msp.add_line((cx - half_straight, cy + r), (cx + half_straight, cy + r), dxfattribs={"layer": layer})
        msp.add_line((cx - half_straight, cy - r), (cx + half_straight, cy - r), dxfattribs={"layer": layer})


def _build_synthetic_part3_dxf(path: Path) -> Path:
    """构造纯内存合成 DXF，精确复现倒 T 零件 PART 3 及其 DIM_TEXT/CENTER/BEND 干扰。"""
    doc = ezdxf.new("R2010")
    doc.units = units.MM
    doc.layers.new("OUTLINE", dxfattribs={"color": 7, "linetype": "Continuous"})
    doc.layers.new("BEND", dxfattribs={"color": 2, "linetype": "DASHED"})
    doc.layers.new("CENTER", dxfattribs={"color": 1, "linetype": "CENTER"})
    doc.layers.new("DIM_TEXT", dxfattribs={"color": 4, "linetype": "Continuous"})
    msp = doc.modelspace()

    # 倒 T 形外轮廓（8 条独立 OUTLINE LINE，80×220，bounds 740..820, 20..240）
    t_pts = [
        (740.0, 20.0),
        (820.0, 20.0),
        (820.0, 60.0),
        (802.5, 60.0),
        (802.5, 240.0),
        (757.5, 240.0),
        (757.5, 60.0),
        (740.0, 60.0),
    ]
    for a, b in zip(t_pts, t_pts[1:] + t_pts[:1]):
        msp.add_line(a, b, dxfattribs={"layer": "OUTLINE"})

    # 2 个圆孔 + 2 个竖向腰圆槽
    msp.add_circle((760.0, 40.0), 4.5, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((800.0, 40.0), 4.5, dxfattribs={"layer": "OUTLINE"})
    _add_obround_slot(msp, 780.0, 170.0, 9.0, 22.0, vertical=True, layer="OUTLINE")
    _add_obround_slot(msp, 780.0, 215.0, 9.0, 22.0, vertical=True, layer="OUTLINE")

    # 折弯线端点恰好搭在两个内拐角 (757.5, 60) 和 (802.5, 60) 上
    msp.add_line((757.5, 60.0), (802.5, 60.0), dxfattribs={"layer": "BEND"})

    # CENTER 中心线、孔十字与参考圆（不得进入轮廓或假孔）
    msp.add_line((780.0, 10.0), (780.0, 250.0), dxfattribs={"layer": "CENTER"})
    msp.add_line((752.0, 40.0), (768.0, 40.0), dxfattribs={"layer": "CENTER"})
    msp.add_line((760.0, 32.0), (760.0, 48.0), dxfattribs={"layer": "CENTER"})
    msp.add_circle((780.0, 100.0), 10.0, dxfattribs={"layer": "CENTER"})

    # DIM_TEXT 尺寸界线/尺寸线/斜杠（直接搭在倒 T 外轮廓顶点，旧逻辑会围出 45×16、80×20、24×40 三个假框）
    dim_lines = [
        # 顶宽 45×16 假框源
        ((757.5, 240.0), (757.5, 260.0)),
        ((802.5, 240.0), (802.5, 260.0)),
        ((757.5, 256.0), (802.5, 256.0)),
        ((755.0, 253.5), (760.0, 258.5)),
        ((800.0, 253.5), (805.0, 258.5)),
        # 底宽 80×20 假框源
        ((740.0, 20.0), (740.0, -4.0)),
        ((820.0, 20.0), (820.0, -4.0)),
        ((740.0, 0.0), (820.0, 0.0)),
        # 左侧 24×40 假框源
        ((740.0, 20.0), (712.0, 20.0)),
        ((740.0, 60.0), (712.0, 60.0)),
        ((716.0, 20.0), (716.0, 60.0)),
        # 右侧总高 220 尺寸线
        ((820.0, 20.0), (846.0, 20.0)),
        ((820.0, 240.0), (846.0, 240.0)),
        ((842.0, 20.0), (842.0, 240.0)),
    ]
    for a, b in dim_lines:
        msp.add_line(a, b, dxfattribs={"layer": "DIM_TEXT"})

    # DIM_TEXT 上的文字必须继续被提取用于板厚与零件号识别
    msp.add_text("80.0", dxfattribs={"layer": "DIM_TEXT", "height": 7.5, "insert": (780.0, 4.5)})
    msp.add_text("45.0", dxfattribs={"layer": "DIM_TEXT", "height": 7.5, "insert": (780.0, 260.5)})
    msp.add_text("220.0", dxfattribs={"layer": "DIM_TEXT", "height": 7.5, "insert": (848.0, 127.0)})
    msp.add_text(
        "PART 3: PUSHER ARM (t=8mm Q235B, QTY=2)",
        dxfattribs={"layer": "DIM_TEXT", "height": 7.5, "insert": (780.0, -22.0)},
    )
    doc.saveas(path)
    return path


class Part3OutlineAndDimLayerTests(unittest.TestCase):
    def test_synthetic_inverted_t_ignores_dim_and_center_geometry_but_keeps_dim_text_notes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = _build_synthetic_part3_dxf(Path(tmp) / "synthetic_part3.dxf")
            analysis = analyze_dxf(path)

            # 外轮廓候选唯一：仅倒 T 本身，无假尺寸框、无散落孔槽、无 CENTER 参考圆
            candidates = candidate_profile_indices(analysis.profiles)
            self.assertEqual(len(candidates), 1)
            outer_idx = candidates[0]
            outer = analysis.profiles[outer_idx]
            bounds = primitive_bounds(outer)
            self.assertAlmostEqual(bounds[0], 740.0, places=4)
            self.assertAlmostEqual(bounds[1], 20.0, places=4)
            self.assertAlmostEqual(bounds[2], 820.0, places=4)
            self.assertAlmostEqual(bounds[3], 240.0, places=4)
            self.assertEqual(len(outer.curve_segments), 8)

            # 内部孔槽 = 2 圆孔 + 2 腰圆槽（CENTER 参考圆不计入）
            holes = contained_hole_indices(analysis.profiles, outer_idx)
            self.assertEqual(len(holes), 4)
            hole_kinds = sorted(analysis.profiles[i].kind for i in holes)
            self.assertEqual(hole_kinds, ["CIRCLE", "CIRCLE", "LINE_LOOP", "LINE_LOOP"])

            # 折弯线精确归属到倒 T（不干扰成环）
            self.assertEqual(len(analysis.bend_lines), 1)
            report = inspect_sheet_batch(path)
            self.assertEqual(len(report["candidates"]), 1)
            row = report["candidates"][0]
            self.assertFalse(row["text_frame"])
            self.assertEqual(row["size_hint"], "80×220")
            self.assertAlmostEqual(row["area_mm2"], 11300.0, places=2)
            self.assertEqual(row["thickness_mm"], 8.0)
            self.assertIn("PART 3", row["thickness_source"])
            self.assertEqual(row["candidate_bend_count"], 1)
            self.assertEqual(len(row["holes"]), 4)
            self.assertEqual(sum(1 for h in row["holes"] if h["kind"] == "circle"), 2)
            self.assertEqual(sum(1 for h in row["holes"] if h["kind"] == "obround"), 2)

            # 开放 CENTER 线仍保留在 primitives 中（供车件轴线识别使用），但不进入 profiles
            self.assertTrue(any(p.layer == "CENTER" and not p.closed for p in analysis.primitives))
            self.assertFalse(any(p.layer == "CENTER" for p in analysis.profiles))

    def test_dim_and_center_lines_never_grow_spikes_or_tumors_on_part_edges(self) -> None:
        """复现 PART 1 针刺 (-10..0) 与 PART 2 左侧尺寸瘤 (348..370) 污染。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "edge_pollution.dxf"
            doc = ezdxf.new("R2010")
            doc.units = units.MM
            doc.layers.new("OUTLINE", dxfattribs={"color": 7})
            doc.layers.new("CENTER", dxfattribs={"color": 1, "linetype": "CENTER"})
            doc.layers.new("DIM_TEXT", dxfattribs={"color": 4})
            msp = doc.modelspace()

            # 零件 A：0..260 x 0..240，左边缘被 CENTER(-10..270,190) 和 DIM_TEXT(0..-28,190) 同时搭接
            pts_a = [(0, 0), (260, 0), (260, 240), (0, 240)]
            for p0, p1 in zip(pts_a, pts_a[1:] + pts_a[:1]):
                msp.add_line(p0, p1, dxfattribs={"layer": "OUTLINE"})
            msp.add_line((-10, 190), (270, 190), dxfattribs={"layer": "CENTER"})
            msp.add_line((0, 190), (-28, 190), dxfattribs={"layer": "DIM_TEXT"})
            msp.add_circle((40, 152), 12.5, dxfattribs={"layer": "CENTER"})

            # 零件 B：370..630 x 45..195，左边缘被 DIM_TEXT 围出 22×100 尺寸框
            pts_b = [(370, 45), (630, 45), (630, 195), (370, 195)]
            for p0, p1 in zip(pts_b, pts_b[1:] + pts_b[:1]):
                msp.add_line(p0, p1, dxfattribs={"layer": "OUTLINE"})
            msp.add_line((370, 70), (344, 70), dxfattribs={"layer": "DIM_TEXT"})
            msp.add_line((370, 170), (344, 170), dxfattribs={"layer": "DIM_TEXT"})
            msp.add_line((348, 70), (348, 170), dxfattribs={"layer": "DIM_TEXT"})

            doc.saveas(path)
            analysis = analyze_dxf(path)
            cands = candidate_profile_indices(analysis.profiles)
            self.assertEqual(len(cands), 2)
            bounds_sorted = sorted(primitive_bounds(analysis.profiles[i]) for i in cands)
            self.assertEqual(
                [tuple(round(v, 3) for v in b) for b in bounds_sorted],
                [(0.0, 0.0, 260.0, 240.0), (370.0, 45.0, 630.0, 195.0)],
            )
            # 零件 A 不得把 CENTER 参考圆当内孔
            idx_a = min(cands, key=lambda i: primitive_bounds(analysis.profiles[i])[0])
            self.assertEqual(contained_hole_indices(analysis.profiles, idx_a), ())

    def test_per_layer_contour_clustering_protects_outline_and_keeps_mixed_layer_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1) 未在关键字表中的自定义辅助层搭在 OUTLINE 顶点上，同图层成环仍先保住完整 OUTLINE
            p1 = Path(tmp) / "custom_aux.dxf"
            doc1 = ezdxf.new("R2010")
            doc1.units = units.MM
            msp1 = doc1.modelspace()
            rect = [(0, 0), (100, 0), (100, 60), (0, 60)]
            for a, b in zip(rect, rect[1:] + rect[:1]):
                msp1.add_line(a, b, dxfattribs={"layer": "OUTLINE"})
            # 未知图层 MY_AUX 在顶边搭出一个 100×15 假框（只靠顶边才闭合，自身仅 3 条边不闭合）
            msp1.add_line((0, 60), (0, 75), dxfattribs={"layer": "MY_AUX"})
            msp1.add_line((100, 60), (100, 75), dxfattribs={"layer": "MY_AUX"})
            msp1.add_line((0, 75), (100, 75), dxfattribs={"layer": "MY_AUX"})
            doc1.saveas(p1)

            a1 = analyze_dxf(p1)
            c1 = candidate_profile_indices(a1.profiles)
            self.assertEqual(len(c1), 1)
            self.assertEqual(
                tuple(round(v, 3) for v in primitive_bounds(a1.profiles[c1[0]])),
                (0.0, 0.0, 100.0, 60.0),
            )

            # 2) 跨图层混合绘制的单个矩形（3 条边在 0 层 + 1 条边在 OUTLINE 层），兜底跨层成环仍可闭合
            p2 = Path(tmp) / "mixed_layers.dxf"
            doc2 = ezdxf.new("R2010")
            doc2.units = units.MM
            msp2 = doc2.modelspace()
            msp2.add_line((0, 0), (120, 0), dxfattribs={"layer": "0"})
            msp2.add_line((120, 0), (120, 50), dxfattribs={"layer": "0"})
            msp2.add_line((120, 50), (0, 50), dxfattribs={"layer": "0"})
            msp2.add_line((0, 50), (0, 0), dxfattribs={"layer": "OUTLINE"})
            doc2.saveas(p2)

            a2 = analyze_dxf(p2)
            c2 = candidate_profile_indices(a2.profiles)
            self.assertEqual(len(c2), 1)
            self.assertEqual(
                tuple(round(v, 3) for v in primitive_bounds(a2.profiles[c2[0]])),
                (0.0, 0.0, 120.0, 50.0),
            )

    def test_chinese_annotation_layer_filtered_when_outline_exists_and_preserved_as_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1) 有 OUTLINE 层时，「标注」层线段被排除
            p1 = Path(tmp) / "outline_plus_cn_dim.dxf"
            doc1 = ezdxf.new("R2010")
            doc1.units = units.MM
            msp1 = doc1.modelspace()
            msp1.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True, dxfattribs={"layer": "OUTLINE"})
            msp1.add_lwpolyline([(0, 50), (100, 50), (100, 70), (0, 70)], close=True, dxfattribs={"layer": "标注"})
            doc1.saveas(p1)
            a1 = analyze_dxf(p1)
            self.assertEqual(len(candidate_profile_indices(a1.profiles)), 1)

            # 2) SolidWorks 兜底把全部轮廓放进「标注」层时，仍正常识别零件与文字框
            p2 = Path(tmp) / "only_cn_annotation_layer.dxf"
            doc2 = ezdxf.new("R2010")
            doc2.units = units.MM
            msp2 = doc2.modelspace()
            msp2.add_lwpolyline([(0, 0), (200, 0), (200, 80), (0, 80)], close=True, dxfattribs={"layer": "标注"})
            msp2.add_lwpolyline([(250, 0), (350, 0), (350, 40), (250, 40)], close=True, dxfattribs={"layer": "标注"})
            msp2.add_text("技术说明", dxfattribs={"layer": "标注", "height": 5, "insert": (260, 15)})
            doc2.saveas(p2)
            jobs = discover_sheet_parts(analyze_dxf(p2))
            self.assertEqual(len(jobs), 2)
            self.assertEqual(sum(1 for j in jobs if not j.text_frame), 1)
            self.assertEqual(sum(1 for j in jobs if j.text_frame), 1)

    def test_post_split_duplicate_segments_never_form_degenerate_zero_area_loops(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "collinear_overlap.dxf"
            doc = ezdxf.new("R2010")
            doc.units = units.MM
            msp = doc.modelspace()
            # 两条部分重叠的共线边（互不包含），旧逻辑在 T 型拆分后会产生重复子段并闭合成零面积环
            msp.add_line((0, 0), (40, 0))
            msp.add_line((20, 0), (60, 0))
            msp.add_lwpolyline([(100, 0), (200, 0), (200, 80), (100, 80)], close=True)
            doc.saveas(path)

            analysis = analyze_dxf(path)
            self.assertEqual(len(analysis.profiles), 1)
            self.assertEqual(
                tuple(round(v, 3) for v in primitive_bounds(analysis.profiles[0])),
                (100.0, 0.0, 200.0, 80.0),
            )

    @unittest.skipUnless(REAL_PUSHER_DXF.is_file(), "本机实测推包模组 DXF 不存在，跳过实机断言")
    def test_real_pusher_module_dxf_extracts_exact_four_parts_including_part3_inverted_t(self) -> None:
        analysis = analyze_cad_file(REAL_PUSHER_DXF)
        report = inspect_sheet_batch(REAL_PUSHER_DXF)
        cands = report["candidates"]

        self.assertEqual(len(cands), 4, f"应仅识别 4 个真实零件，实际得到 {len(cands)}: {[c['size_hint'] for c in cands]}")
        self.assertTrue(all(not c["text_frame"] for c in cands))
        self.assertFalse(any(p.layer in ("DIM_TEXT", "CENTER", "Defpoints") for p in analysis.profiles))

        by_part = {}
        for row in cands:
            src = row["thickness_source"]
            for tag in ("PART 1", "PART 2", "PART 3", "PART 4"):
                if tag in src:
                    by_part[tag] = row
        self.assertEqual(set(by_part.keys()), {"PART 1", "PART 2", "PART 3", "PART 4"})

        # PART 1: SIDE BRACKET (t=8mm), 260×240, 1 bend, 14 holes (10 circles + 4 slots)
        p1 = by_part["PART 1"]
        self.assertEqual([round(v, 2) for v in p1["bounds_mm"]], [0.0, 0.0, 260.0, 240.0])
        self.assertEqual(p1["thickness_mm"], 8.0)
        self.assertEqual(p1["candidate_bend_count"], 1)
        self.assertEqual(len(p1["holes"]), 14)

        # PART 2: CARRIAGE PLATE (t=10mm), 260×150, 0 bends, 16 holes (12 circles + 4 slots)
        p2 = by_part["PART 2"]
        self.assertEqual([round(v, 2) for v in p2["bounds_mm"]], [370.0, 45.0, 630.0, 195.0])
        self.assertEqual(p2["thickness_mm"], 10.0)
        self.assertEqual(p2["candidate_bend_count"], 0)
        self.assertEqual(len(p2["holes"]), 16)

        # PART 3: PUSHER ARM (t=8mm), 完整倒 T 80×220 (bounds 740, 20, 820, 240), 1 bend, 2 circles + 2 obround slots
        p3 = by_part["PART 3"]
        self.assertEqual([round(v, 2) for v in p3["bounds_mm"]], [740.0, 20.0, 820.0, 240.0])
        self.assertEqual(p3["size_hint"], "80×220")
        self.assertAlmostEqual(p3["area_mm2"], 11300.0, places=1)
        self.assertEqual(p3["thickness_mm"], 8.0)
        self.assertIn("PART 3", p3["thickness_source"])
        self.assertEqual(p3["candidate_bend_count"], 1)
        bend_pts = sorted(tuple(round(c, 2) for c in pt) for pt in p3["bend_segments"][0])
        self.assertEqual(bend_pts, [(757.5, 60.0), (802.5, 60.0)])
        self.assertEqual(len(p3["holes"]), 4)
        self.assertEqual(sum(1 for h in p3["holes"] if h["kind"] == "circle"), 2)
        self.assertEqual(sum(1 for h in p3["holes"] if h["kind"] == "obround"), 2)

        # PART 4: PUSHER FACE PLATE (t=3mm), 400×210, 2 bends, 4 slots
        p4 = by_part["PART 4"]
        self.assertEqual([round(v, 2) for v in p4["bounds_mm"]], [140.0, -330.0, 540.0, -120.0])
        self.assertEqual(p4["thickness_mm"], 3.0)
        self.assertEqual(p4["candidate_bend_count"], 2)
        self.assertEqual(len(p4["holes"]), 4)


if __name__ == "__main__":
    unittest.main()
