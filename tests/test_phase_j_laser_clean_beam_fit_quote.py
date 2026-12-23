# -*- coding: utf-8 -*-
"""Phase J 端到端测试：DXF 激光净化、机架滚筒挠度校核、ISO 286 轴孔配合查表、整机总报价表与 MCP v0.8.0。"""

from __future__ import annotations

import gc
import hashlib
import json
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


class LaserDxfCleanerTests(unittest.TestCase):
    def test_clean_dirty_dxf_duplicates_microgap_non_cutting_and_batch(self):
        from dxf_laser_cleaner import audit_and_clean_laser_dxf, batch_clean_laser_dxf_dir

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / 'dirty_in'
            src_dir.mkdir()
            dirty_p = src_dir / 'side_plate.dxf'

            doc = ezdxf.new('R2010')
            doc.units = 4
            msp = doc.modelspace()
            # Outer rectangle 200x100 with a 0.08 mm gap at top-right corner + reversed duplicate bottom edge + tiny noise + text/dim
            msp.add_line((0, 0), (200, 0))
            msp.add_line((200, 0), (0, 0))  # reversed duplicate!
            msp.add_line((200, 0), (200, 99.92))  # 0.08 mm micro-gap to (200, 100)
            msp.add_line((200, 100), (0, 100))
            msp.add_line((0, 100), (0, 0))
            msp.add_line((50, 50), (50.01, 50))  # 0.01 mm tiny segment
            msp.add_circle((40, 50), 5.0)
            msp.add_circle((40, 50), 5.0)  # duplicate circle!
            msp.add_text('板厚 3mm', dxfattribs={'height': 5.0, 'layer': 'TEXT'})
            msp.add_line((10, 0), (10, 100), dxfattribs={'layer': 'BEND'})
            doc.saveas(str(dirty_p))

            before_sha = hashlib.sha256(dirty_p.read_bytes()).hexdigest()
            clean_p = base / 'cleaned_plate.dxf'
            res = audit_and_clean_laser_dxf(dirty_p, clean_p)

            self.assertFalse(res['production_approved'])
            self.assertTrue(res['source_unchanged'])
            self.assertEqual(hashlib.sha256(dirty_p.read_bytes()).hexdigest(), before_sha)
            self.assertFalse(res['before_audit']['verified'])
            self.assertGreaterEqual(res['removed_duplicates'], 2)
            self.assertGreaterEqual(res['removed_non_cutting'], 2)
            self.assertGreaterEqual(res['removed_tiny_segments'], 1)
            self.assertEqual(res['closed_micro_gap_count'], 1)
            self.assertTrue(res['after_audit']['verified'], res['after_audit'])
            self.assertTrue(res['clean_passed'])
            self.assertEqual(res['pierce_count'], 2)

            # Same-path overwrite protection
            with self.assertRaises(ValueError):
                audit_and_clean_laser_dxf(dirty_p, dirty_p)

            # Batch clean directory
            batch_out = base / 'clean_out'
            b_res = batch_clean_laser_dxf_dir(src_dir, batch_out)
            self.assertFalse(b_res['production_approved'])
            self.assertEqual(b_res['total_files'], 1)
            self.assertEqual(b_res['passed_count'], 1)
            self.assertTrue((batch_out / 'laser_clean_manifest.json').is_file())

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_sheet_page_laser_cleaner_dialog_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dxf_p = base / 'bracket.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            doc.modelspace().add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
            doc.saveas(str(dxf_p))

            view = _create_test_workbench(self, base)
            sp = view.switch_page('sheet')
            with patch.object(sp, 'inspect_current'):
                sp.load_file(dxf_p)
            res = sp.open_laser_dxf_cleaner_dialog()
            self.assertTrue(res['clean_passed'])


class BeamDeflectionTests(unittest.TestCase):
    def test_beam_deflection_square_tube_upgrade_round_roller_and_cantilever(self):
        from structural_beam_check import evaluate_beam_deflection

        # 1) Long slender 40x40x2 over 2400mm with 220kg fails L/500 and suggests upgrade
        res_fail = evaluate_beam_deflection('40x40x2', 2400.0, 220.0, load_case='simply_supported_uniform', material='Q235B')
        self.assertFalse(res_fail['production_approved'])
        self.assertTrue(res_fail['estimation_only'])
        self.assertEqual(res_fail['status'], 'fail')
        self.assertIsNotNone(res_fail['recommended_upgrade'])
        self.assertGreater(res_fail['max_deflection_mm'], res_fail['allowable_deflection_mm'])

        # 2) Twin 40x80x3 beams over 1200mm with 200kg passes cleanly
        res_ok = evaluate_beam_deflection('40x80x3', 1200.0, 200.0, beam_count=2, material='Q235B')
        self.assertEqual(res_ok['status'], 'ok')
        self.assertGreater(res_ok['safety_factor'], 2.0)

        # 3) Round roller tube & solid shaft & cantilever tip
        res_roller = evaluate_beam_deflection('圆管 Φ60x3.5', 900.0, 80.0, load_case='simply_supported_center')
        self.assertEqual(res_roller['section']['family'], 'round_tube')
        self.assertEqual(res_roller['status'], 'ok')

        res_cant = evaluate_beam_deflection('实心轴 Φ20', 400.0, 30.0, load_case='cantilever_tip', material='45#钢')
        self.assertEqual(res_cant['section']['family'], 'solid_round')
        self.assertGreater(res_cant['max_deflection_mm'], 0.0)


class IsoFitToleranceTests(unittest.TestCase):
    def test_iso_286_fit_exact_deviations_and_application_presets(self):
        from iso_fit_tolerance import evaluate_iso_fit, recommend_fit_for_application

        # Φ25 H7 (+21/0) / g6 (-7/-20) -> clearance +7..+41 um
        clr = evaluate_iso_fit(25.0, 'H7', 'g6')
        self.assertFalse(clr['production_approved'])
        self.assertEqual(clr['fit_type'], 'clearance')
        self.assertEqual(clr['hole']['upper_um'], 21.0)
        self.assertEqual(clr['hole']['lower_um'], 0.0)
        self.assertEqual(clr['shaft']['upper_um'], -7.0)
        self.assertEqual(clr['shaft']['lower_um'], -20.0)
        self.assertEqual(clr['min_clearance_um'], 7.0)
        self.assertEqual(clr['max_clearance_um'], 41.0)
        self.assertIn('H7', clr['drawing_callout'])

        # Φ25 H7/k6 (+15/+2) -> transition (-15 .. +19)
        trn = evaluate_iso_fit(25.0, 'H7', 'k6')
        self.assertEqual(trn['fit_type'], 'transition')

        # Φ25 H7 (+21/0) / p6 (+35/+22) -> interference (-35 .. -1)
        inf = evaluate_iso_fit(25.0, 'H7', 'p6')
        self.assertEqual(inf['fit_type'], 'interference')

        # Application preset for bearing inner ring
        rec = recommend_fit_for_application('bearing_inner_shaft', 30.0)
        self.assertEqual(rec['fit_code'], 'H7/k6')
        self.assertIn('bearing', rec['application'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_resize_page_beam_and_fit_dialogs_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            view = _create_test_workbench(self, Path(tmp))
            rp = view.switch_page('resize')
            rp.switch_submode('machine')
            b_res = rp.open_beam_deflection_dialog()
            self.assertIn('max_deflection_mm', b_res)
            f_res = rp.open_iso_fit_dialog()
            self.assertEqual(f_res['fit_code'], 'H7/g6')


class MachineQuoteAndMcpV080Tests(unittest.TestCase):
    def test_machine_quote_rollup_excel_sheet_and_mcp_v080(self):
        from excel_summary_export import (
            BAR_CUTTING_SHEET_NAME,
            COST_SHEET_NAME,
            QUOTE_SHEET_NAME,
            SHEET_NAMES,
            export_excel_summary,
        )
        from machine_quote_rollup import rollup_machine_quote
        from sw_mcp_server import MCPServer, TOOL_SPECS

        five_m = {
            'order': 'ORD-Q88',
            'revision': 'R01',
            'sheets': [],
            'bom': [
                {'no': 1, 'name': '伺服电机', 'spec': '750W', 'qty': 1, 'remark': '外购件'},
                {'no': 2, 'name': '同步带轮', 'spec': 'HTD5M-24T', 'qty': 2, 'remark': '外购件'},
            ],
        }
        laser_m = {
            'kind': 'assembly_laser_export',
            'sheet_parts': [
                {'name': '机架封板', 'thickness_mm': 2.0, 'flat_length_mm': 600.0, 'flat_width_mm': 300.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '2T-封板.dxf'},
            ],
            'weldment_cut_lists': [
                {'profile_spec': '40x40x3方管', 'length_mm': 1500.0, 'unit_qty': 4, 'item_name': '主纵梁'},
            ],
        }

        q = rollup_machine_quote(
            five_sheets_manifest=five_m,
            laser_manifest=laser_m,
            sets_qty=2,
            purchased_unit_prices={'伺服电机': 1250.0},
            assembly_hours=10.0,
            assembly_rate_rmb_per_h=80.0,
        )
        self.assertFalse(q['production_approved'])
        self.assertTrue(q['estimation_only'])
        self.assertEqual(q['sets_qty'], 2)
        self.assertEqual(q['purchased_parts']['priced_count'], 1)
        self.assertEqual(q['purchased_parts']['unpriced_count'], 1)
        self.assertEqual(q['unpriced_purchased_items'][0]['name'], '同步带轮')
        self.assertAlmostEqual(q['totals']['purchased_cost_rmb'], 2500.0, places=2)
        self.assertAlmostEqual(q['totals']['assembly_cost_rmb'], 1600.0, places=2)
        self.assertFalse(q['quote_complete'])
        self.assertGreater(q['totals']['total_incl_tax_rmb'], q['totals']['direct_cost_rmb'])

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # Default remains strictly 4 sheets
            r_def = export_excel_summary(base / 'def.xlsx', five_sheets_manifest=five_m, laser_manifest=laser_m, sets_qty=2)
            self.assertEqual(r_def['sheets'], list(SHEET_NAMES))

            # Full 7-sheet workbook with quote sheet
            r_all = export_excel_summary(
                base / 'all.xlsx',
                five_sheets_manifest=five_m,
                laser_manifest=laser_m,
                sets_qty=2,
                include_cost_sheet=True,
                include_bar_cutting_sheet=True,
                include_quote_sheet=True,
                quote_options={'purchased_unit_prices': {'伺服电机': 1250.0, '同步带轮': 85.0}},
            )
            self.assertEqual(
                r_all['sheets'],
                list(SHEET_NAMES) + [COST_SHEET_NAME, BAR_CUTTING_SHEET_NAME, QUOTE_SHEET_NAME],
            )
            self.assertTrue(r_all['machine_quote']['quote_complete'])
            self.assertFalse(r_all['production_approved'])
            if r_all['format'] == 'xlsx':
                import openpyxl
                wb = openpyxl.load_workbook(r_all['path'], data_only=False)
                try:
                    self.assertIn(QUOTE_SHEET_NAME, wb.sheetnames)
                finally:
                    wb.close()
            else:
                self.assertTrue(any('07-整机成本汇总报价.csv' in f['path'] for f in r_all['csv_files']))

            # MCP v0.8.0 (38 tools) + sandbox path enforcement
            dxf_ok = base / 'ok.dxf'
            d_doc = ezdxf.new('R2010')
            d_doc.units = 4
            d_doc.modelspace().add_lwpolyline([(0, 0), (50, 0), (50, 50), (0, 50)], close=True)
            d_doc.saveas(str(dxf_ok))

            srv = MCPServer(allowed_roots=[base])
            init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertIn(init_r['result']['serverInfo']['version'], {'0.8.0', '0.9.0', '0.10.0', '0.11.0', '0.12.0'})
            list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            names = {t['name'] for t in list_r['result']['tools']}
            self.assertGreaterEqual(len(TOOL_SPECS), 38)
            self.assertTrue({'clean_laser_dxf', 'check_beam_deflection', 'evaluate_iso_fit', 'rollup_machine_quote'}.issubset(names))

            for t_name, t_args in (
                ('clean_laser_dxf', {'dxf_path': str(dxf_ok), 'dry_run': True}),
                ('check_beam_deflection', {'section_spec': '40x80x3', 'span_mm': 1200.0, 'load_kg': 120.0}),
                ('evaluate_iso_fit', {'nominal_mm': 25.0, 'hole_zone': 'H7', 'shaft_zone': 'g6'}),
                ('rollup_machine_quote', {'five_sheets_manifest': five_m, 'laser_manifest': laser_m, 'sets_qty': 1}),
            ):
                resp = srv.handle_message({'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call', 'params': {'name': t_name, 'arguments': t_args}})
                self.assertFalse(resp['result']['isError'], resp)
                payload = json.loads(resp['result']['content'][0]['text'])
                self.assertFalse(payload['production_approved'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_delivery_page_quote_dialog_smoke(self):
        five_m = {
            'order': 'ORD-Q88',
            'revision': 'R01',
            'sheets': [],
            'bom': [{'no': 1, 'name': '伺服电机', 'spec': '750W', 'qty': 1, 'remark': '外购件'}],
        }
        laser_m = {
            'kind': 'assembly_laser_export',
            'sheet_parts': [{'name': '机架封板', 'thickness_mm': 2.0, 'flat_length_mm': 600.0, 'flat_width_mm': 300.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '2T-封板.dxf'}],
            'weldment_cut_lists': [{'profile_spec': '40x40x3方管', 'length_mm': 1500.0, 'unit_qty': 4, 'item_name': '主纵梁'}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            view = _create_test_workbench(self, Path(tmp))
            dp = view.switch_page('delivery')
            dp._draw_manifest = dict(five_m)
            dp._laser_manifest = dict(laser_m)
            dp._editable_bom = list(five_m['bom'])
            q_ui = dp.open_machine_quote_dialog(purchased_unit_prices={'伺服电机': 1200.0})
            self.assertIn('totals', q_ui)


if __name__ == '__main__':
    unittest.main()
