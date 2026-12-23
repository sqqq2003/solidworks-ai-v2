# -*- coding: utf-8 -*-
"""Phase F 测试：输送线动力与滚筒挠度校核、UI 对话框烟雾测试、以及 v0.5.0 全量 MCP 工具链回归。"""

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


class ConveyorDriveSelectionTests(unittest.TestCase):
    def test_missing_required_inputs_returns_pending_input_without_guessing(self):
        from conveyor_drive_selection import evaluate_conveyor_drive

        res = evaluate_conveyor_drive({'conveyor_type': 'roller'})
        self.assertEqual(res['status'], 'pending_input')
        self.assertIsNone(res['recommended'])
        self.assertEqual(res['bom_rows'], [])
        self.assertFalse(res['production_approved'])
        self.assertGreaterEqual(len(res['missing_fields']), 4)

    def test_horizontal_roller_and_inclined_deflection_overload_and_bom(self):
        from conveyor_drive_selection import (
            STANDARD_GEARMOTOR_POWER_KW,
            build_conveyor_drive_bom_rows,
            evaluate_conveyor_drive,
        )

        # 1) 水平滚筒线：参数完整且滚筒刚度足够
        ok_res = evaluate_conveyor_drive({
            'conveyor_type': 'roller',
            'total_load_kg': 180.0,
            'line_speed_m_min': 18.0,
            'roller_diameter_mm': 50.0,
            'friction_coeff': 0.08,
            'incline_deg': 0.0,
            'roller_length_mm': 500.0,
            'roller_od_mm': 50.0,
            'roller_wall_mm': 2.5,
            'max_single_box_kg': 30.0,
            'qty': 2,
        })
        self.assertFalse(ok_res['production_approved'])
        self.assertIn(ok_res['recommended']['motor_power_kw'], STANDARD_GEARMOTOR_POWER_KW)
        self.assertAlmostEqual(ok_res['calculations']['tangential_pull_n'], 180.0 * 9.81 * 0.08, delta=0.5)
        self.assertTrue(ok_res['deflection_check']['passed'])
        self.assertEqual(len(ok_res['bom_rows']), 3)
        self.assertTrue(all(row['qty'] == 2 for row in ok_res['bom_rows']))

        # 2) 爬坡皮带/滚筒 + 细薄长滚筒：牵引力增大且滚筒挠度超限告警
        warn_res = evaluate_conveyor_drive({
            'conveyor_type': 'belt',
            'total_load_kg': 220.0,
            'line_speed_m_min': 16.0,
            'roller_diameter_mm': 60.0,
            'friction_coeff': 0.15,
            'incline_deg': 12.0,
            'roller_length_mm': 1200.0,
            'roller_od_mm': 50.0,
            'roller_wall_mm': 1.2,
            'max_single_box_kg': 80.0,
        })
        self.assertEqual(warn_res['status'], 'warning')
        self.assertGreater(warn_res['calculations']['tangential_pull_n'], ok_res['calculations']['tangential_pull_n'])
        self.assertFalse(warn_res['deflection_check']['passed'])
        self.assertTrue(any('挠度' in w for w in warn_res['warnings']))

        # 3) 变频器附加 BOM 行 + 非法边界参数拦截
        bom_with_vfd = build_conveyor_drive_bom_rows(
            {
                'inputs': {'conveyor_type': 'roller'},
                'recommended': {
                    'motor_power_kw': 0.55,
                    'gear_ratio': 15.0,
                    'motor_rpm': 1400.0,
                    'driver_sprocket_teeth': 17,
                    'driven_sprocket_teeth': 20,
                    'actual_speed_m_min': 15.2,
                    'inverter_recommended': True,
                },
            },
            qty=1,
        )
        self.assertTrue(any('变频器' in row['name'] for row in bom_with_vfd))

        with self.assertRaises(ValueError):
            evaluate_conveyor_drive({
                'total_load_kg': 100.0,
                'line_speed_m_min': 15.0,
                'roller_diameter_mm': 50.0,
                'friction_coeff': 0.1,
                'incline_deg': 60.0,
            })
        with self.assertRaises(ValueError):
            evaluate_conveyor_drive({
                'total_load_kg': 100.0,
                'line_speed_m_min': 15.0,
                'roller_diameter_mm': 50.0,
                'friction_coeff': 0.1,
                'drive_efficiency': 0.1,
            })

    def test_conveyor_drive_dialog_ui_smoke(self):
        import tkinter as tk

        with tempfile.TemporaryDirectory() as tmp:
            view = _create_test_workbench(self, Path(tmp))
            rp = view.switch_page('resize')
            rp.switch_submode('machine')
            view.root.update()
            self.assertTrue(hasattr(rp, 'drive_sel_btn'))

            rp.open_conveyor_drive_dialog()
            view.root.update()

            dialogs = [w for w in rp.frame.winfo_children() if isinstance(w, tk.Toplevel)]
            self.assertTrue(dialogs)
            dlg = dialogs[-1]
            self.addCleanup(lambda d=dlg: d.destroy() if d.winfo_exists() else None)
            self.assertIn('输送线动力选型', dlg.title())

            texts = [w.get('1.0', 'end') for w in dlg.winfo_children() if isinstance(w, tk.Text)]
            self.assertTrue(texts)
            self.assertIn('选型状态：', texts[0].get('1.0', 'end') if hasattr(texts[0], 'get') else texts[0])
            self.assertIn('滚筒挠度校核：', texts[0])


class PhaseFMCPServerV050Tests(unittest.TestCase):
    def test_server_version_27_tools_offline_calls_and_sandbox_boundary(self):
        from sw_mcp_server import MCPServer, TOOL_SPECS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allowed = base / 'workspace'
            allowed.mkdir()
            outside = base / 'outside'
            outside.mkdir()

            srv = MCPServer(allowed_roots=[allowed])

            init_resp = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertIn(init_resp['result']['serverInfo']['version'], {'0.5.0', '0.6.0', '0.7.0', '0.8.0', '0.9.0', '0.10.0', '0.11.0', '0.12.0'})

            list_resp = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            names = {t['name'] for t in list_resp['result']['tools']}
            self.assertGreaterEqual(len(TOOL_SPECS), 27)
            self.assertEqual(len(names), len(TOOL_SPECS))
            expected_new = {
                'convert_order_dwgs',
                'clone_order_master',
                'search_similar_parts',
                'estimate_sheet_nesting_cost',
                'evaluate_rodless_pusher',
                'evaluate_conveyor_drive',
                'audit_mated_hole_pairs',
                'analyze_clearance_stackup',
                'preview_component_mounting',
                'extract_assembly_holes',
                'build_delta_rework_package',
                'generate_outsourcing_dispatch_html',
            }
            self.assertTrue(expected_new.issubset(names))

            def _call(tool_name: str, args: dict):
                resp = srv.handle_message({
                    'jsonrpc': '2.0',
                    'id': 10,
                    'method': 'tools/call',
                    'params': {'name': tool_name, 'arguments': args},
                })
                res = resp['result']
                payload = json.loads(res['content'][0]['text'])
                return res['isError'], payload

            # 1) 动力选型 & 无杆气缸选型 & 排样成本估算
            err, drv = _call('evaluate_conveyor_drive', {
                'conveyor_type': 'roller',
                'total_load_kg': 160.0,
                'line_speed_m_min': 16.0,
                'roller_diameter_mm': 50.0,
                'friction_coeff': 0.08,
                'roller_length_mm': 550.0,
                'roller_wall_mm': 2.5,
                'max_single_box_kg': 25.0,
            })
            self.assertFalse(err, drv)
            self.assertFalse(drv['production_approved'])
            self.assertIn('motor_power_kw', drv['recommended'])

            err, rod = _call('evaluate_rodless_pusher', {
                'load_mass_kg': 15.0,
                'stroke_mm': 500.0,
                'air_pressure_mpa': 0.5,
                'friction_coeff': 0.15,
                'ppm': 12.0,
            })
            self.assertFalse(err, rod)
            self.assertFalse(rod['production_approved'])
            self.assertIsNotNone(rod['recommended'])

            err, nest = _call('estimate_sheet_nesting_cost', {
                'sheet_parts': [
                    {'name': 'SIDE_L', 'thickness_mm': 3.0, 'flat_length_mm': 600.0, 'flat_width_mm': 200.0, 'unit_qty': 2, 'bend_count': 2},
                ],
                'sets_qty': 2,
            })
            self.assertFalse(err, nest)
            self.assertGreaterEqual(nest['totals']['sheets_needed'], 1)

            # 2) 对接孔核对 & 1D 公差链 & 标准件安装预览 & 离线总装抽孔
            err, mates = _call('audit_mated_hole_pairs', {
                'parts_holes': [
                    {'part_name': 'A板', 'holes': [{'x': 10.0, 'y': 20.0, 'diameter_mm': 6.6, 'kind': 'through'}]},
                    {'part_name': 'B座', 'holes': [{'x': 10.0, 'y': 20.0, 'diameter_mm': 5.0, 'kind': 'tap', 'thread': 'M6'}]},
                ],
            })
            self.assertFalse(err, mates)
            self.assertEqual(mates['pair_count'], 1)

            err, stack = _call('analyze_clearance_stackup', {
                'chain_name': '滚筒轴向间隙',
                'contributors': [
                    {'name': '内宽', 'nominal_mm': 505.0, 'sign': 1, 'upper_dev_mm': 0.5, 'lower_dev_mm': -0.5},
                    {'name': '滚筒宽', 'nominal_mm': 500.0, 'sign': -1, 'upper_dev_mm': 0.5, 'lower_dev_mm': -0.5},
                ],
                'min_clearance_mm': 1.0,
            })
            self.assertFalse(err, stack)
            self.assertEqual(stack['status'], 'ok')

            err, pv = _call('preview_component_mounting', {
                'component_id': 'CY3B/MY1B-25',
                'stroke_mm': 400.0,
                'origin_xy': [350.0, 80.0],
                'target_plate_size_mm': [700.0, 160.0],
                'component_tag': 'PUSHER',
            })
            self.assertFalse(err, pv)
            self.assertTrue(pv['plate_fit_ok'])
            self.assertEqual(len(pv['holes_to_add']), 4)

            err, ext = _call('extract_assembly_holes', {
                'offline_fixture': {
                    'components': [
                        {'name': '左护板', 'holes': [{'x': 20.0, 'y': 30.0, 'diameter_mm': 9.0, 'kind': 'through'}]},
                        {'name': '机架侧梁', 'holes': [{'x': 20.0, 'y': 30.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'}]},
                    ],
                },
            })
            self.assertFalse(err, ext)
            self.assertEqual(ext['parts_with_holes_count'], 2)

            # 3) 补下料包 & 外协发包 HTML & export_excel_summary(include_cost_sheet=True)
            r01 = allowed / 'R01'
            r02 = allowed / 'R02'
            for d in (r01 / '4T', r02 / '4T'):
                d.mkdir(parents=True)
            old_dxf = r01 / '4T' / '4T-支架.dxf'
            new_dxf = r02 / '4T' / '4T-支架.dxf'
            old_dxf.write_text('0\nEOF\n;v1\n', encoding='utf-8')
            new_dxf.write_text('0\nEOF\n;v2\n', encoding='utf-8')
            (r01 / 'laser_export_manifest.json').write_text(json.dumps({
                'schema_version': 1, 'kind': 'assembly_laser_export', 'revision': 'R01',
                'sheet_parts': [{'name': '支架', 'thickness_mm': 4.0, 'flat_length_mm': 200.0, 'flat_width_mm': 80.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_relpath': '4T/4T-支架.dxf', 'dxf_sha256': _sha256(old_dxf)}],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')
            laser_r02 = r02 / 'laser_export_manifest.json'
            laser_r02.write_text(json.dumps({
                'schema_version': 1, 'kind': 'assembly_laser_export', 'revision': 'R02', 'order': 'ORD-MCP',
                'sheet_parts': [{'name': '支架', 'thickness_mm': 4.0, 'flat_length_mm': 240.0, 'flat_width_mm': 80.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_relpath': '4T/4T-支架.dxf', 'dxf_sha256': _sha256(new_dxf)}],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')

            rework_out = allowed / 'R02_rework'
            err, rew = _call('build_delta_rework_package', {
                'old_source': str(r01),
                'new_source': str(r02),
                'destination': str(rework_out),
                'order': 'ORD-MCP',
                'new_revision': 'R02',
            })
            self.assertFalse(err, rew)
            self.assertEqual(rew['copied_dxf_count'], 1)

            err, html_res = _call('generate_outsourcing_dispatch_html', {
                'source_dir': str(r02),
                'order': 'ORD-MCP',
                'revision': 'R02',
                'sets_qty': 2,
            })
            self.assertFalse(err, html_res)
            self.assertTrue(Path(html_res['html_path']).is_file())

            xlsx_out = allowed / 'summary_with_cost.xlsx'
            err, xls_res = _call('export_excel_summary', {
                'output_path': str(xlsx_out),
                'laser_manifest': str(laser_r02),
                'order': 'ORD-MCP',
                'revision': 'R02',
                'sets_qty': 2,
                'include_cost_sheet': True,
            })
            self.assertFalse(err, xls_res)
            self.assertIn('板材排样与成本估算', xls_res['sheets'])
            self.assertIsNotNone(xls_res.get('cost_estimate'))
            if xls_res.get('format') == 'csv_fallback':
                self.assertTrue(any('05-板材排样与成本估算.csv' in f['path'] for f in xls_res.get('csv_files', ())))
            else:
                import openpyxl  # noqa: PLC0415
                wb = openpyxl.load_workbook(xlsx_out, read_only=True)
                try:
                    self.assertIn('板材排样与成本估算', wb.sheetnames)
                finally:
                    wb.close()

            # 4) 沙箱工作区越界拦截
            for tool_name, bad_args in (
                ('convert_order_dwgs', {'order_dir': str(outside), 'out_dir': str(allowed / 'dwg_out')}),
                ('clone_order_master', {'master_dir': str(outside), 'destination_dir': str(allowed / 'clone_out')}),
                ('search_similar_parts', {'query': '侧板', 'library_dir': str(outside)}),
                ('build_delta_rework_package', {'old_source': str(outside), 'new_source': str(r02), 'destination': str(allowed / 'bad_rw')}),
                ('generate_outsourcing_dispatch_html', {'source_dir': str(outside)}),
            ):
                err_out, msg_out = _call(tool_name, bad_args)
                self.assertTrue(err_out, tool_name)
                self.assertIn('超出 MCP 允许工作区范围', msg_out['error'])


if __name__ == '__main__':
    unittest.main()
