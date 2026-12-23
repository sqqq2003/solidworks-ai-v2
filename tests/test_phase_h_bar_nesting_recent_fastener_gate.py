# -*- coding: utf-8 -*-
"""Phase H (第二阶段) 测试：6m型材锯切排料、最近书签、紧固件防漏买汇总、放行红绿灯与 MCP v0.6.0。"""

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


class LinearBarNestingTests(unittest.TestCase):
    def test_1d_ffd_packing_oversized_excel_and_dispatch_html(self):
        from excel_summary_export import BAR_CUTTING_SHEET_NAME, COST_SHEET_NAME, SHEET_NAMES, export_excel_summary
        from linear_bar_nesting import plan_1d_bar_cutting
        from outsourcing_dispatch_sheet import generate_outsourcing_dispatch_html

        plan = plan_1d_bar_cutting(
            [
                {'section': '40x40x3方管', 'length_mm': 2200.0, 'total_pcs': 4},
                {'section': '40x40x3方管 (45°/45°切角)', 'length_mm': 1100.0, 'total_pcs': 4},
                {'section': '60x40x3方管', 'length_mm': 6200.0, 'total_pcs': 1},
            ],
            stock_length_mm=6000.0,
            kerf_mm=3.0,
            trim_loss_mm=20.0,
            min_reusable_remnant_mm=300.0,
        )
        self.assertTrue(plan['is_estimate'])
        self.assertFalse(plan['production_approved'])
        self.assertEqual(len(plan['oversized_items']), 1)
        self.assertEqual(len(plan['groups']), 1)
        grp = plan['groups'][0]
        self.assertEqual(grp['piece_count'], 8)
        # 2200+2200+1100 = 5500 (+6 kerf) fits in bar 1 -> 2 bars total for 4*2200 + 4*1100?
        # Wait: 4x2200 + 4x1100 = 13200 mm -> minimum 3 bars of 5980 mm!
        self.assertEqual(grp['bars_needed'], 3)
        self.assertGreater(grp['utilization_pct'], 70.0)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            five_m = {
                'kind': 'company_five_sheets',
                'order': 'ORD-BAR',
                'revision': 'R01',
                'sheets': [],
                'bom': [{'no': 1, 'name': '方管纵梁', 'spec': '40x40x3 L=2200', 'qty': 2, 'remark': '加工件'}],
            }
            laser_m = {
                'kind': 'assembly_laser_export',
                'sheet_parts': [
                    {'name': '侧板', 'thickness_mm': 4.0, 'flat_length_mm': 600.0, 'flat_width_mm': 120.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '4T-侧板.dxf'},
                ],
                'weldment_cut_lists': [
                    {'profile_spec': '40x40x3方管', 'length_mm': 2200.0, 'angle1_deg': 90.0, 'angle2_deg': 90.0, 'unit_qty': 2, 'item_name': '纵梁', 'parent_part': '机架'},
                    {'profile_spec': '40x40x3方管', 'length_mm': 750.0, 'angle1_deg': 45.0, 'angle2_deg': 45.0, 'unit_qty': 4, 'item_name': '横撑', 'parent_part': '机架'},
                ],
            }
            res_def = export_excel_summary(base / 'def.xlsx', five_sheets_manifest=five_m, laser_manifest=laser_m, sets_qty=2)
            self.assertEqual(res_def['sheets'], list(SHEET_NAMES))

            res_full = export_excel_summary(
                base / 'full.xlsx',
                five_sheets_manifest=five_m,
                laser_manifest=laser_m,
                sets_qty=2,
                include_cost_sheet=True,
                include_bar_cutting_sheet=True,
            )
            self.assertEqual(res_full['sheets'], list(SHEET_NAMES) + [COST_SHEET_NAME, BAR_CUTTING_SHEET_NAME])
            self.assertFalse(res_full['production_approved'])
            if res_full['format'] == 'xlsx':
                import openpyxl
                wb = openpyxl.load_workbook(res_full['path'], data_only=False)
                try:
                    self.assertIn(BAR_CUTTING_SHEET_NAME, wb.sheetnames)
                finally:
                    wb.close()
            else:
                self.assertTrue(any('06-型材锯切排料单.csv' in f['path'] for f in res_full['csv_files']))

            pkg = base / 'dispatch_pkg'
            pkg.mkdir()
            (pkg / 'laser_export_manifest.json').write_text(json.dumps(laser_m, ensure_ascii=False), encoding='utf-8')
            (pkg / 'five_sheets_manifest.json').write_text(json.dumps(five_m, ensure_ascii=False), encoding='utf-8')
            html_res = generate_outsourcing_dispatch_html(pkg, order='ORD-BAR', revision='R01', sets_qty=2)
            html_txt = Path(html_res['html_path']).read_text(encoding='utf-8')
            self.assertIn('3B. 型材定尺锯切排料方案', html_txt)


class RecentWorkspacesSwitcherTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_recent_bookmarks_persist_filter_and_navigate(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ord_dir = base / 'ORD-RECENT'
            ord_dir.mkdir()
            dxf_f = base / 'side_plate.dxf'
            dxf_f.write_text('0\nEOF\n', encoding='utf-8')
            stale_dir = base / 'DELETED-ORD'
            stale_dir.mkdir()

            view = _create_test_workbench(self, base)
            op = view.switch_page('order')
            op.accept_handoff({'folder': str(ord_dir)})
            sp = view.switch_page('sheet')
            with patch.object(sp, 'inspect_current'):
                sp.load_file(dxf_f)
            view.ctx.record_recent_item('order', stale_dir)
            stale_dir.rmdir()

            items = view.ctx.list_recent_items()
            paths = [it['path'] for it in items]
            self.assertIn(str(ord_dir.resolve()), paths)
            self.assertIn(str(dxf_f.resolve()), paths)
            self.assertNotIn(str(stale_dir), paths)

            view._populate_recent_menu()
            self.assertGreaterEqual(view.recent_menu.index('end'), 1)

            view.open_recent_item({'kind': 'order', 'path': str(ord_dir.resolve())})
            self.assertEqual(view.active_page_key, 'order')


class FastenerBomRollupTests(unittest.TestCase):
    def test_rollup_from_mated_hole_audit_and_tap_mode(self):
        from assembly_mate_clearance_audit import audit_mated_hole_pairs
        from fastener_bom_rollup import STANDARD_BOLT_LENGTHS_MM, rollup_fastener_kit

        parts_holes = [
            {
                'part_name': '护板',
                'holes': [
                    {'id': 'H1', 'x': 10.0, 'y': 10.0, 'diameter_mm': 9.0, 'kind': 'through'},
                    {'id': 'H2', 'x': 100.0, 'y': 10.0, 'diameter_mm': 9.0, 'kind': 'through'},
                ],
            },
            {
                'part_name': '底梁',
                'holes': [
                    {'id': 'T1', 'x': 10.0, 'y': 10.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                    {'id': 'T2', 'x': 100.0, 'y': 10.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
                ],
            },
        ]
        audit = audit_mated_hole_pairs(parts_holes)
        self.assertEqual(audit['pairs'][0]['thread'], 'M8')
        self.assertEqual(audit['pairs'][0]['fastener_kind'], 'tap')

        kit = rollup_fastener_kit(audit, clamp_thickness_mm=10.0, spare_ratio=0.10, sets_qty=2)
        self.assertFalse(kit['production_approved'])
        names = [r['name'] for r in kit['bom_rows']]
        self.assertTrue(any(n.startswith('内六角圆柱头螺钉 M8×') for n in names))
        self.assertTrue(any(n == '平垫圈 M8' for n in names))
        self.assertTrue(any(n == '标准弹簧垫圈 M8' for n in names))
        # tap 攻丝副不应配六角螺母，且 2 处 × 2 台 = 4 颗净需 -> +10% ceil = 5 颗
        self.assertFalse(any(n.startswith('六角螺母') for n in names))
        bolt_row = next(r for r in kit['bom_rows'] if r['name'].startswith('内六角圆柱头螺钉'))
        self.assertEqual(bolt_row['net_qty'], 4)
        self.assertEqual(bolt_row['qty'], 5)
        len_val = int(bolt_row['name'].split('×')[1])
        self.assertIn(len_val, STANDARD_BOLT_LENGTHS_MM)

        # 通孔配螺母列表汇总应生成六角螺母与双倍平垫
        thru_kit = rollup_fastener_kit([{'thread': 'M10', 'qty': 5, 'clamp_thickness_mm': 12.0, 'nut_mode': 'through_nut'}], spare_ratio=0.0, sets_qty=1)
        self.assertTrue(any(r['name'] == '六角螺母 M10' and r['qty'] == 5 for r in thru_kit['bom_rows']))
        self.assertTrue(any(r['name'] == '平垫圈 M10' and r['qty'] == 10 for r in thru_kit['bom_rows']))


class PreReleaseGateAndMcpV060Tests(unittest.TestCase):
    def test_gate_states_ui_dialog_and_mcp_v060(self):
        from release_gate_dashboard import evaluate_pre_release_gate
        from sw_mcp_server import MCPServer, TOOL_SPECS

        # 1) 状态流转：未检 -> 阻断 -> 绿灯+黄灯 -> 全部绿灯
        g_att = evaluate_pre_release_gate()
        self.assertEqual(g_att['overall_status'], 'attention')
        self.assertEqual(g_att['counts']['unchecked'], 6)
        self.assertFalse(g_att['production_approved'])

        g_blk = evaluate_pre_release_gate(
            order_report={'files': [{'format': 'assembly', 'reference_audit': {'missing_count': 2}}], 'review_count': 2},
            signoff_verification={'intact': False},
        )
        self.assertEqual(g_blk['overall_status'], 'blocked')
        self.assertGreaterEqual(g_blk['counts']['red'], 2)

        g_ok = evaluate_pre_release_gate(
            order_report={'files': [{'format': 'part'}], 'review_count': 0},
            interference_report={'interference_count': 0, 'error_count': 0},
            dfm_report={'error_count': 0, 'warning_count': 0},
            visual_review={'passed_deterministic': True},
            delivery_manifest={'passed_deterministic': True},
            bom_dirty=False,
            signoff_verification={'intact': True, 'reviewer_name': '王工', 'verified_file_count': 5},
        )
        self.assertEqual(g_ok['overall_status'], 'ready_for_human_signoff')
        self.assertEqual(g_ok['counts']['green'], 6)
        self.assertFalse(g_ok['production_approved'])

        # 2) UI 红绿灯面板烟雾测试
        if os.environ.get('DISPLAY') or os.name == 'nt':
            with tempfile.TemporaryDirectory() as tmp:
                view = _create_test_workbench(self, Path(tmp))
                dp = view.switch_page('delivery')
                dlg = dp.open_pre_release_gate_dialog()
                self.addCleanup(lambda d=dlg: d.destroy() if d.winfo_exists() else None)
                view.root.update()
                self.assertEqual(len(dlg._gate_report['gates']), 6)

        # 3) MCP v0.6.0 (30 tools)
        srv = MCPServer()
        init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
        self.assertIn(init_r['result']['serverInfo']['version'], {'0.6.0', '0.7.0', '0.8.0', '0.9.0', '0.10.0', '0.11.0', '0.12.0'})
        list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
        names = {t['name'] for t in list_r['result']['tools']}
        self.assertGreaterEqual(len(TOOL_SPECS), 30)
        self.assertTrue({'plan_linear_bar_cutting', 'rollup_fastener_bom', 'evaluate_pre_release_gate'}.issubset(names))

        for tool_name, args in (
            ('plan_linear_bar_cutting', {'tube_rows': [{'section': '40x40x3方管', 'length_mm': 1500.0, 'total_pcs': 6}]}),
            ('rollup_fastener_bom', {'items_or_audit': [{'thread': 'M8', 'qty': 4}], 'clamp_thickness_mm': 10.0}),
            ('evaluate_pre_release_gate', {'bom_dirty': True}),
        ):
            call_r = srv.handle_message({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': tool_name, 'arguments': args}})
            self.assertFalse(call_r['result']['isError'], call_r)
            payload = json.loads(call_r['result']['content'][0]['text'])
            self.assertFalse(payload['production_approved'])


if __name__ == '__main__':
    unittest.main()
