# -*- coding: utf-8 -*-
"""Phase A 测试：全工作台文件/文件夹拖拽、批量 DWG->DXF 副本、孔边距/折弯距 DFM 检测与多件联动批量改长。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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


class DirectGenerationFolderDropTests(unittest.TestCase):
    def test_single_folder_routes_as_order_folder_and_mixed_rejected(self):
        from ui.direct_generation import generation_inputs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            folder = base / 'order_650H'
            folder.mkdir()
            dxf = base / 'part.dxf'
            dxf.write_text('0\nEOF\n', encoding='utf-8')

            kind, paths = generation_inputs((str(folder),))
            self.assertEqual(kind, 'order_folder')
            self.assertEqual(paths, (folder.resolve(),))

            with self.assertRaises(ValueError):
                generation_inputs((str(folder), str(dxf)))


class WorkbenchMultiPageDropTests(unittest.TestCase):
    def test_folder_and_multiparts_drop_routing(self):
        from desktop_ui import Workbench

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            order_dir = base / 'order_dir'
            order_dir.mkdir()
            pack_dir = base / 'pack_dir'
            pack_dir.mkdir()
            (pack_dir / 'laser_export_manifest.json').write_text(json.dumps({
                'order': 'ORD-TEST',
                'revision': 'R01',
                'sheet_parts': [],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')
            p1 = base / '滚筒-A.SLDPRT'
            p2 = base / '方管-B.SLDPRT'
            p1.write_bytes(b'stub1')
            p2.write_bytes(b'stub2')

            view = _create_test_workbench(self, base)

            # 1) 拖入订单目录 -> 自动切到 order 页并填入路径（不自动弹窗启动 CAD）
            view.accept_generation_files((str(order_dir),))
            self.assertEqual(view.active_page_key, 'order')
            self.assertEqual(Path(view.pages['order'].order_var.get()).resolve(), order_dir.resolve())

            # 2) 在 delivery 页拖入已含交付清单的目录 -> 调用 load_existing_pack_dir
            view.switch_page('delivery')
            with patch.object(view.pages['delivery'], 'load_existing_pack_dir') as load_pack:
                view.accept_generation_files((str(pack_dir),))
                load_pack.assert_called_once()
                self.assertEqual(Path(load_pack.call_args[0][0]).resolve(), pack_dir.resolve())

            # 3) 在 resize 页拖入多份 .SLDPRT -> 自动进入多件联动批量改长子模式
            view.switch_page('resize')
            view.accept_generation_files((str(p1), str(p2)))
            resize_page = view.pages['resize']
            self.assertEqual(resize_page.active_mode, 'batch_part')
            self.assertEqual([Path(s).resolve() for s in resize_page.batch_sources], [p1.resolve(), p2.resolve()])


class BatchDwgConvertTests(unittest.TestCase):
    def test_convert_order_dwgs_libredwg_preserves_sources_and_blocks_subdir(self):
        from dwg_converter import convert_order_dwgs_to_dxf

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            order_dir = base / 'order'
            sub = order_dir / 'sub'
            sub.mkdir(parents=True)
            dwg1 = order_dir / 'a.dwg'
            dwg2 = sub / 'b.dwg'
            dwg1.write_bytes(b'AC1024-dummy-1')
            dwg2.write_bytes(b'AC1024-dummy-2')
            h1, h2 = _sha256(dwg1), _sha256(dwg2)

            with self.assertRaises(ValueError):
                convert_order_dwgs_to_dxf(order_dir, order_dir / 'nested_dxf')

            out_dir = base / 'dxf_out'

            def fake_libredwg(src, dst):
                Path(dst).write_text(f'0\nEOF\n;from:{Path(src).name}\n', encoding='utf-8')

            with patch('dwg_converter.has_libredwg', return_value=True), \
                    patch('dwg_converter.convert_dwg_with_libredwg', side_effect=fake_libredwg):
                res = convert_order_dwgs_to_dxf(order_dir, out_dir)

            self.assertEqual(res['status'], 'ok')
            self.assertEqual(res['backend'], 'libredwg')
            self.assertEqual(res['converted_count'], 2)
            self.assertEqual(res['failed_count'], 0)
            self.assertTrue(res['source_files_unchanged'])
            self.assertFalse(res['production_approved'])
            self.assertTrue((out_dir / 'a.dxf').is_file())
            self.assertTrue((out_dir / 'sub' / 'b.dxf').is_file())
            self.assertTrue((out_dir / 'dwg_batch_convert_manifest.json').is_file())
            self.assertEqual(_sha256(dwg1), h1)
            self.assertEqual(_sha256(dwg2), h2)


class SheetHoleDfmClearanceTests(unittest.TestCase):
    def test_evaluate_hole_clearances_math_and_missing_thickness_honesty(self):
        from sheet_part_resize import evaluate_sheet_hole_clearances

        contour = [[0.0, 0.0], [200.0, 0.0], [200.0, 100.0], [0.0, 100.0]]
        bends = [[[80.0, 0.0], [80.0, 100.0]]]
        # 孔1 (r=5): 圆心 (8, 50) -> 距左边界中心 8-5 = 3.0 mm (4T 时要求 >= 6.0 mm, 违例!); 距折弯线 |8-80|-5 = 67 mm
        # 孔2 (r=4): 圆心 (88, 50) -> 距折弯线 8-4 = 4.0 mm (4T+R1 时要求 >= 9.0 mm, 违例!)
        # 孔3 (r=4): 圆心 (150, 50) -> 边距 46 mm, 折弯距 66 mm (安全)
        holes = [
            {'kind': 'circle', 'cx': 8.0, 'cy': 50.0, 'r': 5.0},
            {'kind': 'circle', 'cx': 88.0, 'cy': 50.0, 'r': 4.0},
            {'kind': 'circle', 'cx': 150.0, 'cy': 50.0, 'r': 4.0},
        ]

        # 未填板厚：诚实只测距离，不得虚构极限值
        res_unknown = evaluate_sheet_hole_clearances(contour, holes, bends, thickness_mm=None, radius_mm=1.0)
        self.assertTrue(res_unknown['limits_pending_thickness'])
        self.assertIsNone(res_unknown['min_edge_limit_mm'])
        self.assertEqual(res_unknown['violation_count'], 0)
        self.assertAlmostEqual(res_unknown['tightest_edge_mm'], 3.0, places=3)
        self.assertAlmostEqual(res_unknown['tightest_bend_mm'], 4.0, places=3)

        # 指定 4mm 板厚（R1）-> 最小边距 6.0mm, 最小折弯距 9.0mm
        res_4t = evaluate_sheet_hole_clearances(contour, holes, bends, thickness_mm=4.0, radius_mm=1.0)
        self.assertFalse(res_4t['limits_pending_thickness'])
        self.assertAlmostEqual(res_4t['min_edge_limit_mm'], 6.0, places=3)
        self.assertAlmostEqual(res_4t['min_bend_limit_mm'], 9.0, places=3)
        self.assertEqual(res_4t['violation_count'], 2)
        self.assertTrue(res_4t['holes'][0]['edge_violation'])
        self.assertFalse(res_4t['holes'][0]['bend_violation'])
        self.assertTrue(res_4t['holes'][1]['bend_violation'])
        self.assertFalse(res_4t['holes'][2]['any_violation'])
        self.assertFalse(res_4t['production_approved'])

    def test_sheet_page_draws_red_dfm_overlay_tags_on_canvas(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)

            sp = view.switch_page('sheet')
            sp.source_var.set('demo.dxf')
            sp._world_bounds = (0.0, 0.0, 200.0, 100.0)
            cand = {
                'profile': 1,
                'label': 'P1',
                'part_no': 'P1',
                'text_frame': False,
                'thickness_mm': 4.0,
                'bounds_mm': (0.0, 0.0, 200.0, 100.0),
                'contour_points': [(0.0, 0.0), (200.0, 0.0), (200.0, 100.0), (0.0, 100.0), (0.0, 0.0)],
                'bend_segments': [((80.0, 0.0), (80.0, 100.0))],
                'bend_indices': [0],
                'holes': [{'kind': 'circle', 'cx': 7.0, 'cy': 50.0, 'r': 4.0}],
                'quantity': 1,
            }
            sp._candidates = [cand]
            sp._by_profile = {1: cand}
            sp.selected_profile = 1
            sp._draw_canvas()

            violation_items = sp.canvas.find_withtag('hole_dfm_violation')
            self.assertGreater(len(violation_items), 0)
            self.assertGreater(sp._last_hole_dfm['violation_count'], 0)


class BatchDeltaResizeTests(unittest.TestCase):
    def test_plan_and_execute_batch_delta_resize_plus_150(self):
        from batch_part_resize import execute_batch_delta_resize, plan_batch_delta_resize
        from desktop_ui import Workbench

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            p1 = base / '无动力滚筒-01.SLDPRT'
            p2 = base / '连接方管-02.SLDPRT'
            p3 = base / '多尺寸待定-03.SLDPRT'
            for p, content in ((p1, b'part1'), (p2, b'part2'), (p3, b'part3')):
                p.write_bytes(content)

            previews = [
                {
                    'source': str(p1),
                    'source_sha256': _sha256(p1),
                    'configuration': '默认',
                    'span_mm': [60.0, 700.0, 60.0],
                    'axis': 1,
                    'candidates': {'D1@拉伸1': 700.0},
                    'all_linear_dimensions': {'D1@拉伸1': 700.0},
                },
                {
                    'source': str(p2),
                    'source_sha256': _sha256(p2),
                    'configuration': '默认',
                    'span_mm': [40.0, 40.0, 720.0],
                    'axis': 2,
                    'candidates': {},
                    'all_linear_dimensions': {'D2@拉伸凸台': 500.0},
                },
                {
                    'source': str(p3),
                    'source_sha256': _sha256(p3),
                    'configuration': '默认',
                    'span_mm': [30.0, 30.0, 700.0],
                    'axis': 2,
                    'candidates': {'D1@A': 700.0, 'D2@B': 700.0},
                    'all_linear_dimensions': {'D1@A': 700.0, 'D2@B': 700.0},
                },
            ]

            plan = plan_batch_delta_resize(previews, delta_mm=150.0, keep_holes_centered=True)
            self.assertEqual(plan['ready_count'], 2)
            self.assertEqual(plan['blocked_count'], 1)
            self.assertFalse(plan['production_approved'])
            self.assertEqual(plan['items'][0]['target_total_mm'], 850.0)
            self.assertEqual(plan['items'][1]['dim_target_mm'], 650.0)
            self.assertEqual(plan['items'][2]['status'], 'needs_manual_dim')

            # 为第3件指定驱动尺寸后全部变为 ready
            plan_overridden = plan_batch_delta_resize(
                previews,
                delta_mm=150.0,
                dim_overrides={p3.name: 'D2@B'},
                keep_holes_centered=True,
            )
            self.assertEqual(plan_overridden['ready_count'], 3)
            self.assertEqual(plan_overridden['blocked_count'], 0)

            out_dir = base / 'batch_out'

            def fake_worker(action, prev, dim, target_mm, centered, out_sub, sw_exe):
                self.assertEqual(action, 'resize')
                sub = Path(out_sub)
                sub.mkdir(parents=True, exist_ok=False)
                cp = sub / f"{Path(prev['source']).stem}-改长.SLDPRT"
                cp.write_bytes(b'resized')
                return {'status': 'verified', 'copy': str(cp), 'checks': {'length': True}, 'deviations': []}

            manifest = execute_batch_delta_resize(plan, out_dir, sw_exe='C:/stub/SLDWORKS.exe', worker_fn=fake_worker)
            self.assertEqual(manifest['status'], 'verified')
            self.assertEqual(manifest['executed_count'], 2)
            self.assertEqual(manifest['verified_count'], 2)
            self.assertEqual(manifest['skipped_count'], 1)
            self.assertFalse(manifest['production_approved'])
            self.assertTrue((out_dir / 'batch_resize_manifest.json').is_file())

            # 验证 ModelResizePage 的多件联动子模式 UI 绑定
            view = _create_test_workbench(self, base)
            rp = view.switch_page('resize')
            rp.set_batch_sources([str(p1), str(p2)])
            rp.switch_submode('batch_part')
            rp.batch_delta_var.set('150')
            rp.apply_batch_previews(previews[:2])
            self.assertEqual(rp.batch_plan['ready_count'], 2)
            self.assertEqual(len(rp.batch_tree.get_children()), 2)
            rp.apply_batch_execution_result(manifest)
            self.assertEqual(str(rp.batch_send_draw_btn['state']), 'normal')


if __name__ == '__main__':
    unittest.main()
