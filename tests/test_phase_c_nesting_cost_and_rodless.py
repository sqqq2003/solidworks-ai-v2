# -*- coding: utf-8 -*-
"""Phase C 测试：标准板材二维排样张数与成本估算、无杆气缸选型/偏心矩/节拍防撞及交付 BOM 写入。"""

from __future__ import annotations

import json
import os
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


class SheetNestingAndCostTests(unittest.TestCase):
    def test_pack_rectangles_rotation_oversized_and_cost_totals(self):
        from factory_craft_settings import default_craft_config, save_craft_config, validate_craft_config
        from sheet_nesting_cost import estimate_sheet_nesting_and_cost, pack_rectangles_2d
        import user_settings

        # 旋转适配测试：2400x1200 在 1250x2500 (留边10 -> 可用 1230x2480) 必须通过 90 度旋转放下 1 张
        packed = pack_rectangles_2d(
            [
                {'name': '长侧板', 'w_mm': 2400.0, 'h_mm': 1200.0, 'qty': 1},
                {'name': '超宽板', 'w_mm': 1600.0, 'h_mm': 1400.0, 'qty': 1},
            ],
            sheet_w=1250.0,
            sheet_h=2500.0,
            kerf_mm=4.0,
            margin_mm=10.0,
        )
        self.assertEqual(packed['sheets_needed'], 1)
        self.assertEqual(len(packed['oversized_parts']), 1)
        self.assertEqual(packed['oversized_parts'][0]['name'], '超宽板')
        self.assertGreater(packed['utilization_pct'], 90.0)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / 'settings.json'
            with patch.object(user_settings, 'settings_path', return_value=cfg_file):
                cfg = default_craft_config()
                cfg['cost_rates']['bend_rmb_per_hit'] = 2.0
                saved = save_craft_config(cfg)
                self.assertAlmostEqual(saved['cost_rates']['bend_rmb_per_hit'], 2.0)

                # 老格式不含 cost_rates 仍兼容通过
                legacy = validate_craft_config({k: v for k, v in saved.items() if k != 'cost_rates'})
                self.assertIn('cost_rates', legacy)

        parts = [
            {
                'name': '侧板A',
                'material': '碳钢板 (Q235B)',
                'thickness_mm': 4.0,
                'flat_length_mm': 1000.0,
                'flat_width_mm': 200.0,
                'bend_count': 2,
                'hole_count': 4,
                'unit_qty': 2,
            },
            {
                'name': '支架B',
                'material': '304不锈钢',
                'thickness_mm': 2.0,
                'flat_length_mm': 400.0,
                'flat_width_mm': 150.0,
                'bend_count': 1,
                'hole_count': 2,
                'unit_qty': 2,
            },
            {
                'name': '未展开件C',
                'material': '碳钢板 (Q235B)',
                'thickness_mm': 3.0,
                'flat_length_mm': None,
                'flat_width_mm': None,
                'unit_qty': 1,
            },
        ]
        est = estimate_sheet_nesting_and_cost(parts, sets_qty=2, craft_cfg=saved)
        self.assertTrue(est['is_estimate'])
        self.assertFalse(est['production_approved'])
        self.assertEqual(len(est['groups']), 2)
        self.assertEqual(len(est['pending_dimension_parts']), 1)
        self.assertEqual(est['totals']['bend_hits'], 2 * 2 * 2 + 1 * 2 * 2)  # 12 刀
        self.assertAlmostEqual(est['totals']['bend_cost_rmb'], 24.0, places=2)
        self.assertGreater(est['totals']['total_cost_rmb'], 24.0)

    def test_excel_summary_default_4_sheets_vs_optin_5_cost_sheet(self):
        from excel_summary_export import COST_SHEET_NAME, SHEET_NAMES, export_excel_summary

        laser_manifest = {
            'schema_version': 1,
            'kind': 'assembly_laser_export',
            'sheet_parts': [
                {
                    'name': '连接板',
                    'material': '碳钢板 (Q235B)',
                    'thickness_mm': 4.0,
                    'flat_length_mm': 500.0,
                    'flat_width_mm': 200.0,
                    'bend_count': 2,
                    'unit_qty': 2,
                    'mass_kg': 3.14,
                    'dxf_relpath': '4T/4T-连接板-x2.dxf',
                }
            ],
            'non_sheet_parts': [],
        }

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            res_default = export_excel_summary(base / 'default.xlsx', laser_manifest=laser_manifest, sets_qty=2)
            self.assertEqual(res_default['sheets'], list(SHEET_NAMES))
            self.assertEqual(len(res_default['sheets']), 4)
            self.assertIn('cost_estimate', res_default)

            res_with_cost = export_excel_summary(
                base / 'with_cost.xlsx',
                laser_manifest=laser_manifest,
                sets_qty=2,
                include_cost_sheet=True,
            )
            self.assertEqual(res_with_cost['sheets'], list(SHEET_NAMES) + [COST_SHEET_NAME])
            self.assertEqual(len(res_with_cost['sheets']), 5)
            self.assertFalse(res_with_cost['production_approved'])
            if res_with_cost['format'] == 'xlsx':
                import openpyxl
                wb = openpyxl.load_workbook(res_with_cost['path'], data_only=False)
                self.assertIn(COST_SHEET_NAME, wb.sheetnames)
                self.assertEqual(len(wb.sheetnames), 5)
            else:
                self.assertEqual(len(res_with_cost['csv_files']), 5)


class RodlessCylinderSelectionTests(unittest.TestCase):
    def test_missing_input_honesty_eccentric_cushion_cycle_conflict_and_bom(self):
        from rodless_cylinder_selection import evaluate_rodless_pusher

        # 缺失必填项 -> pending_input
        pending = evaluate_rodless_pusher({'load_mass_kg': 20.0, 'stroke_mm': 500.0})
        self.assertEqual(pending['status'], 'pending_input')
        self.assertGreater(len(pending['missing_fields']), 0)
        self.assertIsNone(pending['recommended'])
        self.assertFalse(pending['production_approved'])

        # 1) 极端高惯量悬臂未加外导轨 -> 真实报错 no_match（不硬凑错误缸径）
        no_match = evaluate_rodless_pusher({
            'load_mass_kg': 45.0,
            'friction_coeff': 0.35,
            'stroke_mm': 600.0,
            'air_pressure_mpa': 0.5,
            'load_offset_mm': (150.0, 40.0, 90.0),
            'push_time_s': 0.5,
            'return_time_s': 0.5,
            'target_cycle_s': 1.2,
        })
        self.assertEqual(no_match['status'], 'no_match')
        self.assertIsNone(no_match['recommended'])
        self.assertTrue(no_match['sequence_conflict'])

        # 2) 中重负载偏心 + 快节拍 -> 选出加大缸径、触发外置液压缓冲，并报警节拍冲突
        res = evaluate_rodless_pusher({
            'load_mass_kg': 22.0,
            'friction_coeff': 0.30,
            'stroke_mm': 550.0,
            'air_pressure_mpa': 0.5,
            'load_offset_mm': (60.0, 15.0, 40.0),
            'push_time_s': 0.65,
            'return_time_s': 0.65,
            'target_cycle_s': 1.5,
            'safety_factor': 1.5,
            'qty': 2,
        })
        self.assertFalse(res['production_approved'])
        self.assertIsNotNone(res['recommended'])
        self.assertGreaterEqual(res['recommended']['bore_mm'], 32)
        self.assertTrue(res['recommended']['needs_external_shock_absorber'])
        self.assertTrue(res['sequence_conflict'])
        self.assertGreater(res['overlap_s'], 0.0)
        self.assertGreater(len(res['sequence_timeline']), 4)

        bom_names = [row['name'] for row in res['bom_rows']]
        self.assertTrue(any('无杆气缸' in n for n in bom_names))
        self.assertIn('外置液压缓冲器', bom_names)
        self.assertEqual(res['bom_rows'][0]['qty'], 2)

        # 3) 轻载低速平推 -> 内置气缓冲足够且节拍宽松 (status == 'ok')
        ok_res = evaluate_rodless_pusher({
            'load_mass_kg': 2.0,
            'friction_coeff': 0.25,
            'stroke_mm': 300.0,
            'push_time_s': 1.0,
            'return_time_s': 1.0,
            'air_pressure_mpa': 0.5,
            'target_cycle_s': 4.0,
        })
        self.assertEqual(ok_res['status'], 'ok')
        self.assertFalse(ok_res['sequence_conflict'])
        self.assertFalse(ok_res['recommended']['needs_external_shock_absorber'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_delivery_page_append_bom_rows_and_craft_cost_ui_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)

            dp = view.switch_page('delivery')
            dp._editable_bom = [{'no': 1, 'name': '机架', 'spec': 'Q235B', 'qty': 1, 'remark': '加工件'}]
            added = dp.append_bom_rows([
                {'name': '无杆气缸 (CY3B/MY1B-32)', 'spec': 'Ø32 × 行程 500mm', 'qty': 1, 'remark': '外购件'},
                {'name': '磁性开关', 'spec': 'DC24V', 'qty': 2, 'remark': '外购件'},
            ])
            self.assertEqual(added, 2)
            self.assertEqual(len(dp._editable_bom), 3)
            self.assertEqual(len(dp.bom_tree.get_children()), 3)
            self.assertTrue(dp.undo_bom_edit())
            self.assertEqual(len(dp._editable_bom), 1)

            cp = view.switch_page('craft')
            cp.bend_price_var.set('2.8')
            saved = cp.save_current_config()
            self.assertAlmostEqual(saved['cost_rates']['bend_rmb_per_hit'], 2.8)

            rp = view.switch_page('resize')
            rp.switch_submode('machine')
            rp.open_clearance_stackup_dialog()
            rp.open_rodless_selection_dialog()
            view.root.update()

            op = view.switch_page('order')
            op.apply_dwg_convert_result({
                'status': 'ok',
                'out_dir': str(base / 'dxf_converted'),
                'converted_count': 2,
                'failed_count': 0,
                'backend': 'libredwg',
            })
            self.assertEqual(op.converted_var.get(), str(base / 'dxf_converted'))


if __name__ == '__main__':
    unittest.main()
