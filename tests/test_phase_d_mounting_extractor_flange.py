# -*- coding: utf-8 -*-
"""Phase D 测试：标准件配孔库与无残留换型、总装抽孔直通对接孔核对、折弯最小折边与V槽干涉 DFM。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import tempfile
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


def _create_test_workbench(test_case: unittest.TestCase, tmp_base: Path):
    import gc
    import tkinter as tk
    import user_settings
    from desktop_ui import Workbench

    cfg_file = tmp_base / 'settings.json'
    patcher = patch.object(user_settings, 'settings_path', return_value=cfg_file)
    patcher.start()
    test_case.addCleanup(patcher.stop)

    gc.collect()
    root = tk.Tk()
    root.withdraw()
    view = Workbench(root)
    root.update()

    def _cleanup():
        try:
            delivery = getattr(view, 'pages', {}).get('delivery')
            if delivery is not None:
                delivery._preview_photo = None
                delivery._preview_modal_photo = None
            view.close()
        except Exception:
            try:
                root.destroy()
            except Exception:
                pass
        gc.collect()

    test_case.addCleanup(_cleanup)
    return view


class StandardMountingAutoHoleTests(unittest.TestCase):
    def test_preview_swap_removes_old_holes_and_dxf_writes_clean_copy(self):
        from standard_component_mounting import (
            apply_mounting_holes_to_bracket_dxf,
            preview_component_mounting,
        )

        # 1) 预览 Ø25 安装在 800x160 支架中心
        pv25 = preview_component_mounting(
            'CY3B/MY1B-25',
            stroke_mm=500.0,
            origin_xy=(400.0, 80.0),
            target_plate_size_mm=(800.0, 160.0),
            component_tag='PUSHER_MAIN',
        )
        self.assertTrue(pv25['plate_fit_ok'])
        self.assertEqual(len(pv25['holes_to_add']), 4)
        self.assertFalse(pv25['cad_written'])
        self.assertFalse(pv25['production_approved'])

        # 2) 放大换型成 Ø32（并模拟原有支架已有一组其他孔位 KEEP_ME）：旧 PUSHER_MAIN 孔必须全部清除且零残留
        existing = list(pv25['resulting_holes']) + [
            {'hole_id': 'FIX:1', 'component_tag': 'KEEP_ME', 'x_mm': 50.0, 'y_mm': 50.0, 'diameter_mm': 9.0}
        ]
        pv32 = preview_component_mounting(
            'CY3B/MY1B-32',
            stroke_mm=500.0,
            origin_xy=(400.0, 80.0),
            target_plate_size_mm=(800.0, 160.0),
            existing_holes=existing,
            component_tag='PUSHER_MAIN',
            previous_component_tag='PUSHER_MAIN',
        )
        self.assertEqual(len(pv32['holes_to_remove']), 4)
        self.assertEqual(len(pv32['resulting_holes']), 5)  # 1 个保留孔 + 4 个新 Ø6.6 孔
        self.assertTrue(all(
            h['diameter_mm'] == 6.6 for h in pv32['resulting_holes'] if h['component_tag'] == 'PUSHER_MAIN'
        ))

        # 3) 超出小支架触发适装报错
        bad_fit = preview_component_mounting(
            'CY3B/MY1B-50',
            stroke_mm=500.0,
            origin_xy=(400.0, 50.0),
            target_plate_size_mm=(800.0, 90.0),
        )
        self.assertFalse(bad_fit['plate_fit_ok'])
        self.assertGreater(len(bad_fit['plate_fit_issues']), 0)

        # 4) 在隔离 DXF 副本先写 Ø25，再基于该副本换型成 Ø32，核对原 DXF SHA256 不变且无旧孔残留
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dxf = base / 'bracket_orig.dxf'
            doc = ezdxf.new()
            doc.units = 4
            doc.modelspace().add_lwpolyline([(0, 0), (800, 0), (800, 160), (0, 160)], close=True)
            doc.saveas(src_dxf)
            src_sha = _sha256(src_dxf)

            copy_25 = base / 'bracket_25.dxf'
            res_25 = apply_mounting_holes_to_bracket_dxf(src_dxf, copy_25, pv25)
            self.assertTrue(res_25['source_unchanged'])
            self.assertEqual(res_25['added_hole_count'], 4)
            self.assertEqual(_sha256(src_dxf), src_sha)

            copy_32 = base / 'bracket_32.dxf'
            res_32 = apply_mounting_holes_to_bracket_dxf(
                copy_25,
                copy_32,
                pv32,
                replace_previous_tag='PUSHER_MAIN',
            )
            self.assertEqual(res_32['removed_old_entities'], 4)
            self.assertEqual(res_32['added_hole_count'], 4)
            doc_32 = ezdxf.readfile(str(copy_32))
            circles_32 = list(doc_32.modelspace().query('CIRCLE'))
            self.assertEqual(len(circles_32), 4)
            self.assertTrue(all(abs(c.dxf.radius * 2.0 - 6.6) < 1e-4 for c in circles_32))


class AssemblyHoleExtractorTests(unittest.TestCase):
    def test_extract_offline_snapshot_feeds_hole_audit_and_clearance_candidates(self):
        from assembly_hole_extractor import extract_assembly_holes_and_clearances

        fixture = {
            'assembly_path': 'C:/mock/roller_650H.SLDASM',
            'assembly_sha256': 'b' * 64,
            'components': [
                {
                    'name': '左侧板-1',
                    'span_mm': [1200.0, 160.0, 4.0],
                    'holes': [
                        {'id': 'L1', 'x': 100.0, 'y': 50.0, 'diameter_mm': 9.0, 'kind': 'through'},
                        {'id': 'L2', 'x': 300.0, 'y': 50.0, 'diameter_mm': 7.4, 'kind': 'through'},
                    ],
                },
                {
                    'name': '横梁座-1',
                    'span_mm': [646.0, 40.0, 60.0],
                    'holes': [
                        {'id': 'B1', 'x': 100.05, 'y': 50.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                        # 对接过孔 Ø7.4 对 M8 底孔 -> 应报 hole_undersized_clearance!
                        {'id': 'B2', 'x': 301.2, 'y': 50.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                    ],
                },
                {
                    'name': '无动力滚筒-1',
                    'span_mm': [644.0, 50.0, 50.0],
                    'holes': [],
                },
            ],
        }

        rep = extract_assembly_holes_and_clearances(offline_fixture=fixture)
        self.assertFalse(rep['production_approved'])
        self.assertEqual(rep['component_count'], 3)
        self.assertEqual(rep['parts_with_holes_count'], 2)
        audit = rep['hole_audit']
        self.assertFalse(audit['passed'])
        codes = {iss['issue_code'] for iss in audit['issues']}
        self.assertIn('hole_center_offset', codes)
        self.assertIn('hole_undersized_clearance', codes)
        self.assertEqual(len(rep['clearance_candidates']), 1)


class BendFlangeDfmTests(unittest.TestCase):
    def test_short_flange_and_narrow_channel_detection(self):
        from sheet_part_resize import evaluate_sheet_bend_flanges

        contour = [[0.0, 0.0], [200.0, 0.0], [200.0, 100.0], [0.0, 100.0]]
        # 折弯1 在 x=10 (右侧短边=10mm! 对4T默认V24 要求 >=16.8mm), 折弯2 在 x=28 (平行距 18mm < 26.4mm 窄槽警示!)
        bends = [
            [[10.0, 0.0], [10.0, 100.0]],
            [[28.0, 0.0], [28.0, 100.0]],
        ]

        pending = evaluate_sheet_bend_flanges(contour, bends, thickness_mm=None)
        self.assertTrue(pending['limits_pending_thickness'])
        self.assertEqual(pending['violation_count'], 0)
        self.assertAlmostEqual(pending['tightest_flange_mm'], 10.0, places=3)

        dfm = evaluate_sheet_bend_flanges(contour, bends, thickness_mm=4.0)
        self.assertFalse(dfm['limits_pending_thickness'])
        self.assertEqual(len(dfm['short_flange_bends']), 1)
        self.assertEqual(dfm['short_flange_bends'][0]['index'], 1)
        self.assertEqual(len(dfm['narrow_channel_pairs']), 1)
        self.assertEqual(dfm['violation_count'], 2)
        self.assertFalse(dfm['production_approved'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_sheet_page_bend_violation_tag_and_resize_mounting_dialog_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)

            sp = view.switch_page('sheet')
            sp.source_var.set('flange_demo.dxf')
            sp._world_bounds = (0.0, 0.0, 200.0, 100.0)
            cand = {
                'profile': 1,
                'label': 'F1',
                'part_no': 'F1',
                'text_frame': False,
                'thickness_mm': 4.0,
                'bounds_mm': (0.0, 0.0, 200.0, 100.0),
                'contour_points': [(0.0, 0.0), (200.0, 0.0), (200.0, 100.0), (0.0, 100.0), (0.0, 0.0)],
                'bend_segments': [((9.0, 0.0), (9.0, 100.0))],
                'bend_indices': [0],
                'holes': [],
                'quantity': 1,
            }
            sp._candidates = [cand]
            sp._by_profile = {1: cand}
            sp.selected_profile = 1
            sp._draw_canvas()
            self.assertGreater(len(sp.canvas.find_withtag('bend_dfm_violation')), 0)

            rp = view.switch_page('resize')
            rp.switch_submode('machine')
            rp.open_standard_mounting_dialog(preset_component='CY3B/MY1B-32', preset_stroke_mm=500.0)
            view.root.update()


if __name__ == '__main__':
    unittest.main()
