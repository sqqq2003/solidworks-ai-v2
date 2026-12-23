# -*- coding: utf-8 -*-
"""Phase I 端到端测试：环境同源化、全页 AI 感知、批量自定义属性与整单流转、多弯展开与试折校准、焊接机架喷塑估算、MCP v0.7.0。"""

from __future__ import annotations

import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


def _create_test_workbench(tc: unittest.TestCase, tmp_dir: Path):
    import tkinter as tk
    from desktop_ui import Workbench
    import user_settings

    cfg_file = tmp_dir / 'settings.json'
    p = patch.object(user_settings, 'settings_path', return_value=cfg_file)
    p.start()
    tc.addCleanup(p.stop)

    gc.collect()
    root = tk.Tk()
    root.withdraw()
    view = Workbench(root)

    def _teardown() -> None:
        try:
            view.stop.set()
            if getattr(view, 'poll_id', None):
                root.after_cancel(view.poll_id)
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass

    tc.addCleanup(_teardown)
    return view


class DoctorAndAiContextTests(unittest.TestCase):
    def test_doctor_script_prefers_full_optional_env_when_available(self):
        cmd_text = (_ROOT / '运行环境检查.cmd').read_text(encoding='utf-8')
        self.assertIn('miniconda3\\python.exe', cmd_text)
        self.assertIn('import tkinter, openpyxl, pdfplumber', cmd_text)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_ai_drawer_context_covers_all_pages_and_proposals(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ord_dir = base / 'ORD-AI-09'
            ord_dir.mkdir()
            part1 = ord_dir / '侧板A.SLDPRT'
            part1.write_bytes(b'prt-a')
            asm1 = ord_dir / '总装.SLDASM'
            asm1.write_bytes(b'asm-main')

            view = _create_test_workbench(self, base)

            # 1) Order page context
            op = view.switch_page('order')
            op.order_var.set(str(ord_dir))
            op.load_report({
                'files': [
                    {'name': '总装.SLDASM', 'path': str(asm1), 'format': 'assembly', 'category': '总装', 'status': 'ok'},
                    {'name': '侧板A.SLDPRT', 'path': str(part1), 'format': 'part', 'category': '零件', 'status': 'review'},
                ],
                'review_count': 1,
                'format_counts': {'assembly': 1, 'part': 1},
            })
            view._refresh_ai_drawer_context()
            self.assertIn('ORD-AI-09', view.ai_context_var.get())
            self.assertIn('3D模型 2', view.ai_context_var.get())

            # 2) Resize machine & batch_part context
            rp = view.switch_page('resize', {'source': str(asm1)})
            rp.last_mate_audit = {'pair_count': 8, 'error_count': 1}
            view._refresh_ai_drawer_context()
            self.assertIn('总装.SLDASM', view.ai_context_var.get())
            self.assertIn('配合孔对 8 组', view.ai_context_var.get())

            view.switch_page('resize', {'models': [str(part1)], 'submode': 'batch_part'})
            self.assertIn('已加载 1 件', view.ai_context_var.get())

            # 3) Delivery context (includes gate summary)
            dp = view.switch_page('delivery', {'models': [str(asm1)], 'order': 'ORD-AI-09', 'revision': 'R02'})
            view._refresh_ai_drawer_context()
            self.assertIn('ORD-AI-09', view.ai_context_var.get())
            self.assertIn('总检红绿灯', view.ai_context_var.get())

            # 4) Craft context + proposal extraction
            cp = view.switch_page('craft')
            view._refresh_ai_drawer_context()
            self.assertIn('折弯规则', view.ai_context_var.get())
            self.assertIn('定尺型材', view.ai_context_var.get())

            props = view.extract_ai_form_proposals('图号前缀改为 HY-26- ，定尺型材改为 5800 mm，目标总长设为 1350 mm')
            by_field = {p['field']: p for p in props}
            self.assertEqual(by_field['drawing_prefix_var']['new_value'], 'HY-26-')
            self.assertEqual(by_field['bar_stock_var']['new_value'], '5800')
            self.assertEqual(by_field['part_target_var']['new_value'], '1350')
            view.show_ai_proposals(props)
            view.apply_pending_ai_proposals()
            self.assertEqual(cp.drawing_prefix_var.get(), 'HY-26-')
            self.assertEqual(cp.bar_stock_var.get(), '5800')


class OrderBatchHandoffAndCustomPropsTests(unittest.TestCase):
    def test_audit_custom_property_completeness_aliases(self):
        from batch_custom_properties import audit_custom_property_completeness

        audit = audit_custom_property_completeness([
            {
                'name': '护罩板',
                'properties': {
                    'PartNo': 'HY-01',
                    'Description': '上护罩',
                    'Material': 'SUS304',
                    'Finish': '拉丝',
                    'Mass': '2.40 kg',
                },
            },
            {
                'name': '立柱方管',
                'properties': {'名称': '立柱', '材质': 'Q235A'},
            },
        ])
        self.assertFalse(audit['production_approved'])
        self.assertEqual(audit['item_count'], 2)
        self.assertEqual(audit['complete_count'], 1)
        self.assertEqual(audit['incomplete_count'], 1)
        self.assertEqual(set(audit['items'][1]['missing_fields']), {'图号', '表面处理', '重量'})

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_order_whole_batch_handoffs_and_custom_props_offline_writeback(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ord_dir = base / 'ORD-BATCH-88'
            ord_dir.mkdir()
            asm_p = ord_dir / '封箱机总装.SLDASM'
            prt1 = ord_dir / '左墙板.SLDPRT'
            prt2 = ord_dir / '右墙板.SLDPRT'
            for p, content in ((asm_p, b'asm-bytes'), (prt1, b'prt1-bytes'), (prt2, b'prt2-bytes')):
                p.write_bytes(content)
            orig_hashes = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (asm_p, prt1, prt2)}

            view = _create_test_workbench(self, base)
            op = view.switch_page('order')
            op.order_var.set(str(ord_dir))
            op.load_report({
                'files': [
                    {'name': asm_p.name, 'path': str(asm_p), 'format': 'assembly', 'status': 'ok'},
                    {'name': prt1.name, 'path': str(prt1), 'format': 'part', 'status': 'ok'},
                    {'name': prt2.name, 'path': str(prt2), 'format': 'part', 'status': 'ok'},
                ],
                'review_count': 0,
                'format_counts': {'assembly': 1, 'part': 2},
            })
            self.assertEqual(str(op.handoff_all_delivery_btn.cget('state')), 'normal')
            self.assertEqual(str(op.handoff_batch_resize_btn.cget('state')), 'normal')
            self.assertEqual(str(op.batch_props_btn.cget('state')), 'normal')

            # 1) Whole-order parts -> batch resize
            n_parts = op.send_all_parts_to_batch_resize()
            self.assertEqual(n_parts, 2)
            self.assertEqual(view.active_page_key, 'resize')
            self.assertEqual(view.pages['resize'].active_mode, 'batch_part')
            self.assertEqual(len(view.pages['resize'].batch_sources), 2)

            # 2) Whole-order 3D -> delivery
            view.switch_page('order')
            n_models = op.send_all_models_to_delivery()
            self.assertEqual(n_models, 3)
            self.assertEqual(view.active_page_key, 'delivery')
            dp = view.pages['delivery']
            self.assertEqual(dp.shop_order_var.get(), 'ORD-BATCH-88')
            self.assertEqual(len(dp.target_models), 3)

            # 3) Custom properties dialog offline read + copy writeback (source untouched)
            fixture = {
                'items': [
                    {'name': '左墙板', 'path': str(prt1), 'properties': {'名称': '左墙板'}},
                    {'name': '右墙板', 'path': str(prt2), 'properties': {'名称': '右墙板'}},
                ],
                'mass_by_name': {'左墙板': 3.45, '右墙板': 3.45},
            }
            dp.target_models = [prt1, prt2]
            state = dp.open_delivery_custom_properties(offline_fixture=fixture)
            self.assertEqual(state['audit']['incomplete_count'], 2)

            from batch_custom_properties import write_batch_custom_properties

            copy_out = base / 'props_copies'
            man = write_batch_custom_properties(
                [prt1, prt2],
                copy_out,
                {'材质': 'Q235B', '表面处理': '喷塑', '名称': '墙板'},
                auto_drawing_prefix='ORD88-',
                auto_mass=True,
                offline_fixture=fixture,
            )
            self.assertEqual(man['passed_count'], 2)
            self.assertFalse(man['production_approved'])
            for p, h in orig_hashes.items():
                self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), h)


class SheetBlankAndCalibrationTests(unittest.TestCase):
    def test_multibend_blank_never_guesses_k_and_calibrates_shop_trial(self):
        from sheet_blank_calculator import (
            calculate_multibend_flat_length,
            calibrate_bend_from_measured_flat,
        )

        cfg = {
            'schema_version': 1,
            'bend_rules': [
                {
                    'id': 'r_2mm_90',
                    'material': '碳钢',
                    'process': 'R1-90',
                    'thickness_mm': 2.0,
                    'radius_mm': 1.0,
                    'angle_degrees': 90.0,
                    'deduction_mm': 3.3,
                    'direction': 'both',
                    'position': 'centerline',
                    'per_bend': True,
                    'confirmed': True,
                    'source': '本厂表',
                }
            ],
            'materials': [{'name': 'Q235B', 'density_g_cm3': 7.85, 'default': True}],
            'export_prefs': {},
            'cost_rates': {},
        }

        # 1) U-channel 30 + 120 + 30 with 2 bends of 2mm/R1/90° -> 180 - 2*3.3 = 173.4 mm
        res_ok = calculate_multibend_flat_length(2.0, '30, 120, 30', craft_config=cfg)
        self.assertEqual(res_ok['status'], 'ready')
        self.assertAlmostEqual(res_ok['flat_length_mm'], 173.4, places=3)
        self.assertFalse(res_ok['production_approved'])

        # 2) Uncovered 135° bend MUST return pending_confirmation and NEVER invent a K factor
        res_miss = calculate_multibend_flat_length(
            2.0,
            [40.0, 100.0],
            default_angle_degrees=135.0,
            craft_config=cfg,
        )
        self.assertEqual(res_miss['status'], 'pending_confirmation')
        self.assertIsNone(res_miss['flat_length_mm'])
        self.assertEqual(len(res_miss['missing_bends']), 1)

        # 3) Calibrate from shop-floor measured U-channel blank (50+100+50 = 200 -> measured 190.0 over 2 bends -> BD=5.0 for 3mm)
        cal = calibrate_bend_from_measured_flat(3.0, 1.0, 90.0, [50.0, 100.0, 50.0], 190.0)
        self.assertAlmostEqual(cal['per_bend_deduction_mm'], 5.0, places=3)
        self.assertTrue(cal['physical_plausible'])
        self.assertFalse(cal['suggested_rule']['confirmed'])
        self.assertFalse(cal['production_approved'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_craft_page_blank_calc_and_apply_calibrated_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _create_test_workbench(self, Path(tmp))
            cp = view.switch_page('craft')
            cp.calc_t_var.set('2')
            cp.calc_r_var.set('1')
            cp.calc_angle_var.set('90')
            cp.calc_legs_var.set('30, 120, 30')
            res = cp.run_blank_calc_from_ui()
            self.assertIsNotNone(res)
            self.assertAlmostEqual(res['flat_length_mm'], 173.4, places=2)

            cp.calc_t_var.set('2.5')
            cp.calc_legs_var.set('40, 100, 40')
            cp.calc_measured_flat_var.set('171.6')
            cal = cp.run_bend_calibration_from_ui()
            self.assertIsNotNone(cal)
            self.assertAlmostEqual(cal['per_bend_deduction_mm'], 4.2, places=2)
            self.assertTrue(cp.apply_calibrated_rule_to_editor())
            self.assertEqual(cp.rule_bd_var.get(), '4.2')
            self.assertFalse(cp.rule_confirmed_var.get())


class WeldmentFrameAndMcpV070Tests(unittest.TestCase):
    def test_weldment_estimator_dispatch_html_and_mcp_v070(self):
        from outsourcing_dispatch_sheet import generate_outsourcing_dispatch_html
        from sw_mcp_server import MCPServer, TOOL_SPECS
        from weldment_frame_estimator import estimate_weldment_frame, parse_structural_section

        s_rect = parse_structural_section('方管 40×40×3 (45°切角)')
        self.assertIsNotNone(s_rect)
        self.assertEqual(s_rect['kind'], 'rect_tube')
        self.assertTrue(s_rect['miter'])
        self.assertAlmostEqual(s_rect['area_mm2'], 40 * 40 - 34 * 34, places=3)

        s_pipe = parse_structural_section('圆管 Φ48x3')
        self.assertEqual(s_pipe['kind'], 'round_tube')

        s_ang = parse_structural_section('角钢 L50x50x5')
        self.assertEqual(s_ang['kind'], 'angle_steel')

        est = estimate_weldment_frame(
            [
                {'section': '方管 40x40x3', 'length_mm': 1500.0, 'total_pcs': 4},
                {'section': '矩形管 60x40x3', 'length_mm': 1000.0, 'total_pcs': 4},
                {'section': '未知异型铝轨', 'length_mm': 800.0, 'total_pcs': 2},
            ],
            sets_qty=1,
        )
        self.assertFalse(est['production_approved'])
        self.assertTrue(est['estimation_only'])
        self.assertEqual(est['totals']['total_pieces'], 8)
        self.assertEqual(len(est['unrecognized_items']), 1)
        self.assertGreater(est['totals']['outer_surface_area_m2'], 1.5)
        self.assertGreater(est['totals']['total_weight_kg'], 30.0)
        self.assertGreater(est['totals']['weld_wire_kg'], 0.05)

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / 'pkg_weld'
            pkg.mkdir()
            (pkg / 'laser_export_manifest.json').write_text(
                json.dumps({
                    'kind': 'assembly_laser_export',
                    'sheet_parts': [],
                    'weldment_cut_lists': [
                        {'profile_spec': '40x40x3方管', 'length_mm': 1200.0, 'unit_qty': 6, 'item_name': '立柱'},
                    ],
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            (pkg / 'five_sheets_manifest.json').write_text(
                json.dumps({
                    'order': 'ORD-WF',
                    'revision': 'R01',
                    'sheets': [],
                    'bom': [{'no': 1, 'name': '立柱方管', 'spec': '40x40x3 L=1200', 'qty': 6, 'remark': '加工件'}],
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            html_res = generate_outsourcing_dispatch_html(pkg, order='ORD-WF', revision='R01', sets_qty=2)
            html_txt = Path(html_res['html_path']).read_text(encoding='utf-8')
            self.assertIn('3C. 机架焊接焊材工时与外表面喷塑估算', html_txt)
            self.assertGreater(html_res['weldment_totals']['outer_surface_area_m2'], 0)

        # MCP v0.7.0 (34 tools)
        srv = MCPServer()
        init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        self.assertIn(init_r['result']['serverInfo']['version'], {'0.7.0', '0.8.0', '0.9.0', '0.10.0', '0.11.0', '0.12.0'})
        list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        names = {t['name'] for t in list_r['result']['tools']}
        self.assertGreaterEqual(len(TOOL_SPECS), 34)
        new_tools = {
            'audit_custom_properties',
            'calculate_sheet_blank_length',
            'calibrate_bend_deduction',
            'estimate_weldment_frame',
        }
        self.assertTrue(new_tools.issubset(names))

        for t_name, t_args in (
            ('audit_custom_properties', {'items_or_report': [{'name': '底座', 'properties': {'材质': 'Q235B'}}]}),
            ('calculate_sheet_blank_length', {'thickness_mm': 2.0, 'legs_mm': [30, 100, 30], 'explicit_deduction_mm': 3.3}),
            ('calibrate_bend_deduction', {'thickness_mm': 2.0, 'legs_mm': [30, 100, 30], 'measured_flat_mm': 153.4}),
            ('estimate_weldment_frame', {'tube_rows': [{'section': '40x40x3方管', 'length_mm': 1000.0, 'total_pcs': 4}]}),
        ):
            resp = srv.handle_message({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': {'name': t_name, 'arguments': t_args}})
            self.assertFalse(resp['result']['isError'], resp)
            payload = json.loads(resp['result']['content'][0]['text'])
            self.assertFalse(payload['production_approved'])


if __name__ == '__main__':
    unittest.main()
