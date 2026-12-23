# -*- coding: utf-8 -*-
"""Phase B 测试：跨零件对接孔/1D公差链、旧母版安全克隆重链、本地历史零件库增量相似检索。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_plate_dxf(
    path: Path,
    width: float,
    height: float,
    holes: list[tuple[float, float, float]],
    *,
    bend_x: float | None = None,
) -> Path:
    doc = ezdxf.new()
    doc.units = 4
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (width, 0), (width, height), (0, height)], close=True)
    for cx, cy, dia in holes:
        msp.add_circle((cx, cy), radius=dia / 2.0)
    if bend_x is not None:
        msp.add_line((bend_x, 0), (bend_x, height), dxfattribs={'linetype': 'DASHED'})
    doc.saveas(path)
    return path


class MatedHolesAndStackupTests(unittest.TestCase):
    def test_audit_mated_hole_pairs_detects_offset_undersized_and_slot_ok(self):
        from assembly_mate_clearance_audit import audit_mated_hole_pairs

        parts = [
            {
                'part_name': '左侧板',
                'holes': [
                    {'id': 'H1', 'x': 50.0, 'y': 20.0, 'diameter_mm': 9.0, 'kind': 'through'},
                    {'id': 'H2', 'x': 150.0, 'y': 20.0, 'diameter_mm': 7.5, 'kind': 'through'},
                    {'id': 'H3', 'x': 250.0, 'y': 20.0, 'diameter_mm': 9.0, 'kind': 'slot', 'slot_length_mm': 16.0, 'slot_axis': 'x'},
                    {'id': 'H4_iso', 'x': 350.0, 'y': 20.0, 'diameter_mm': 11.0, 'kind': 'through'},
                ],
            },
            {
                'part_name': '横梁安装座',
                'holes': [
                    # H1 偏心 1.2mm -> hole_center_offset
                    {'id': 'T1', 'x': 51.2, 'y': 20.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                    # H2 同轴 OK，但 M8 对接过孔只有 Ø7.5 (< 8.2) -> hole_undersized_clearance
                    {'id': 'T2', 'x': 150.05, 'y': 20.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                    # H3 长圆槽沿 X 允许滑移 ±3.5mm，X 偏 2.0mm 在腰孔允许范围内，通过！
                    {'id': 'T3', 'x': 252.0, 'y': 20.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                ],
            },
        ]

        rep = audit_mated_hole_pairs(parts, max_offset_mm=0.3)
        self.assertFalse(rep['passed'])
        self.assertFalse(rep['production_approved'])
        self.assertEqual(rep['pair_count'], 3)
        self.assertEqual(rep['unmatched_count'], 1)
        codes = {iss['issue_code'] for iss in rep['issues']}
        self.assertIn('hole_center_offset', codes)
        self.assertIn('hole_undersized_clearance', codes)
        # H3-T3 对配对状态必须正常通过
        h3_pair = next(p for p in rep['pairs'] if p['hole_a'] == 'H3')
        self.assertEqual(h3_pair['status'], 'ok')

    def test_clearance_stackup_honest_missing_tol_and_worst_case_rss(self):
        from assembly_mate_clearance_audit import analyze_clearance_stackup

        # 缺失公差时必须标 pending_tolerance，不得编造公差
        missing = analyze_clearance_stackup(
            '侧板与滚筒间隙',
            [
                {'name': '机架内距', 'nominal_mm': 650.0, 'sign': 1, 'tol_plus_mm': 0.5, 'tol_minus_mm': 0.5},
                {'name': '滚筒总长', 'nominal_mm': 648.0, 'sign': -1, 'tol_plus_mm': None, 'tol_minus_mm': None},
            ],
        )
        self.assertEqual(missing['status'], 'pending_tolerance')
        self.assertEqual(missing['missing_tolerance_items'], ['滚筒总长'])
        self.assertIsNone(missing['worst_case_min_mm'])
        self.assertFalse(missing['production_approved'])

        # 完整公差：名义 2.0，极值 [0.8, 3.2]，RSS [1.15, 2.85]，最小 > 0.5 -> ok
        ok_res = analyze_clearance_stackup(
            '侧板与滚筒间隙',
            [
                {'name': '机架内距', 'nominal_mm': 650.0, 'sign': 1, 'tol_plus_mm': 0.6, 'tol_minus_mm': 0.6},
                {'name': '滚筒总长', 'nominal_mm': 647.0, 'sign': -1, 'tol_plus_mm': 0.5, 'tol_minus_mm': 0.5},
                {'name': '尼龙垫片', 'nominal_mm': 1.0, 'sign': -1, 'tol_plus_mm': 0.1, 'tol_minus_mm': 0.1},
            ],
            min_clearance_mm=0.5,
            max_clearance_mm=4.0,
        )
        self.assertEqual(ok_res['status'], 'ok')
        self.assertAlmostEqual(ok_res['nominal_clearance_mm'], 2.0, places=3)
        self.assertAlmostEqual(ok_res['worst_case_min_mm'], 0.8, places=3)
        self.assertAlmostEqual(ok_res['worst_case_max_mm'], 3.2, places=3)
        self.assertGreater(ok_res['rss_min_mm'], ok_res['worst_case_min_mm'])
        self.assertEqual(ok_res['top_contributors'][0]['name'], '机架内距')

        # 滚筒公称再加 0.8 -> 极值最小 0.0 < 0.5 -> interference_risk
        risk_res = analyze_clearance_stackup(
            '干涉试算',
            [
                {'name': '机架内距', 'nominal_mm': 650.0, 'sign': 1, 'tol_plus_mm': 0.6, 'tol_minus_mm': 0.6},
                {'name': '滚筒总长', 'nominal_mm': 648.8, 'sign': -1, 'tol_plus_mm': 0.6, 'tol_minus_mm': 0.6},
            ],
            min_clearance_mm=0.5,
        )
        self.assertEqual(risk_res['status'], 'interference_risk')


class MasterOrderCloneTests(unittest.TestCase):
    def test_clone_dry_run_prefix_rename_guards_and_relink(self):
        from order_master_clone import clone_order_from_master

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            master = base / 'master_650H'
            sub = master / 'sub_parts'
            sub.mkdir(parents=True)
            asm = master / '650H主装配.SLDASM'
            p1 = sub / '侧板.SLDPRT'
            asm.write_bytes(b'asm-content')
            p1.write_bytes(b'prt-content')
            h_asm, h_p1 = _sha256(asm), _sha256(p1)

            # 禁止目标在母版目录内部
            with self.assertRaises(ValueError):
                clone_order_from_master(master, master / 'inside_clone')

            # Dry-run 不落盘
            dest = base / 'new_order_88'
            dry = clone_order_from_master(master, dest, order_prefix='ORD88', dry_run=True)
            self.assertEqual(dry['status'], 'dry_run')
            self.assertEqual(dry['file_count'], 2)
            self.assertFalse(dest.exists())

            # 实际克隆 + 模拟 SW 引用重链
            def fake_relink(cloned_asms, m2d, m_root, d_root):
                self.assertEqual(len(cloned_asms), 1)
                self.assertEqual(Path(cloned_asms[0]).name, 'ORD88-650H主装配.SLDASM')
                self.assertIn(str(p1.resolve()).casefold(), m2d)
                return {
                    'replaced': [{'assembly': str(cloned_asms[0]), 'old_path': str(p1), 'new_path': str(m2d[str(p1.resolve()).casefold()]), 'success': True}],
                    'unresolved': [],
                }

            res = clone_order_from_master(master, dest, order_prefix='ORD88', relink_fn=fake_relink)
            self.assertEqual(res['status'], 'ready')
            self.assertEqual(res['relink_status'], 'relinked')
            self.assertTrue(res['master_files_unchanged'])
            self.assertFalse(res['production_approved'])
            self.assertTrue((dest / 'ORD88-650H主装配.SLDASM').is_file())
            self.assertTrue((dest / 'sub_parts' / 'ORD88-侧板.SLDPRT').is_file())
            self.assertTrue((dest / 'order_clone_manifest.json').is_file())
            self.assertEqual(_sha256(asm), h_asm)
            self.assertEqual(_sha256(p1), h_p1)

            # 无 SW 且无 relink_fn -> 诚实标 pending_solidworks_relink
            dest2 = base / 'new_order_offline'
            res2 = clone_order_from_master(master, dest2, order_prefix='ORD99')
            self.assertEqual(res2['relink_status'], 'pending_solidworks_relink')
            self.assertEqual(res2['status'], 'pending_relink')


class PartSimilarityIndexTests(unittest.TestCase):
    def test_incremental_index_and_identical_mirror_pitch_classification(self):
        from part_similarity_index import build_or_update_part_index, search_similar_parts

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib = base / 'history_lib'
            lib.mkdir()

            # 基准件（不对称双孔用于测试镜像手）: 200x100, 孔@(30, 25) Ø10 和 (45, 75) Ø8
            query_dxf = base / 'query_plate.dxf'
            _make_plate_dxf(query_dxf, 200.0, 100.0, [(30.0, 25.0, 10.0), (45.0, 75.0, 8.0)])

            # 1) 同件异名
            _make_plate_dxf(lib / 'old_same.dxf', 200.0, 100.0, [(30.0, 25.0, 10.0), (45.0, 75.0, 8.0)])
            # 2) 左右镜像件 (x -> 200 - x => 170, 155)
            _make_plate_dxf(lib / 'old_mirror_hand.dxf', 200.0, 100.0, [(170.0, 25.0, 10.0), (155.0, 75.0, 8.0)])
            # 3) 同外形孔距不同 (45 -> 95)
            _make_plate_dxf(lib / 'old_pitch_diff.dxf', 200.0, 100.0, [(30.0, 25.0, 10.0), (95.0, 75.0, 8.0)])
            # 4) 不相干超大件 (不应排在前面或超出容差)
            _make_plate_dxf(lib / 'unrelated_big.dxf', 600.0, 300.0, [(50.0, 50.0, 12.0)])

            idx1 = build_or_update_part_index(lib)
            self.assertEqual(idx1['file_count'], 4)
            self.assertEqual(idx1['updated_count'], 4)
            self.assertEqual(idx1['reused_count'], 0)

            res = search_similar_parts(query_dxf, lib)
            self.assertEqual(res['reused_count'], 4)
            self.assertEqual(res['updated_count'], 0)
            self.assertFalse(res['production_approved'])

            by_rel = {m['rel_path']: m for m in res['matches']}
            self.assertNotIn('unrelated_big.dxf', by_rel)
            self.assertEqual(by_rel['old_same.dxf']['match_type'], 'identical_alias')
            self.assertEqual(by_rel['old_mirror_hand.dxf']['match_type'], 'mirror_hand')
            self.assertEqual(by_rel['old_pitch_diff.dxf']['match_type'], 'pitch_variant')
            self.assertEqual(res['matches'][0]['rel_path'], 'old_same.dxf')

            # 修改其中一个文件后验证增量重建仅重解析 1 个文件
            time.sleep(0.02)
            _make_plate_dxf(lib / 'old_pitch_diff.dxf', 200.0, 100.0, [(30.0, 25.0, 10.0), (110.0, 75.0, 8.0)])
            idx2 = build_or_update_part_index(lib)
            self.assertEqual(idx2['reused_count'], 3)
            self.assertEqual(idx2['updated_count'], 1)


if __name__ == '__main__':
    unittest.main()
