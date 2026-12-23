# -*- coding: utf-8 -*-
"""Batch 9 离线/CLI/MCP/UI 验证：DFM 可制造性预检、3D 干涉间隙预检、改版差异引擎、多实体/焊件与非 90° 折弯支持。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Batch9DfmInterferenceDiffAndMultibodyTests(unittest.TestCase):
    def test_sheetmetal_dfm_preflight_rules_and_shop_r1_respect(self) -> None:
        from multibody_and_bend_support import write_contour_dxf
        from sheetmetal_dfm_preflight import inspect_dxf_dfm

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)

            # 1) Clean 4T part matching confirmed shop R1/90° rule -> zero errors, zero warnings
            clean_cut = tp / 'clean_cut.dxf'
            clean_ref = tp / 'clean_ref.dxf'
            write_contour_dxf(
                clean_cut,
                contour_kind='rect',
                flat_length_mm=300.0,
                flat_width_mm=160.0,
                holes=[{'cx': 60.0, 'cy': 40.0, 'diameter_mm': 10.0}],
                corner_fillet_mm=5.0,
                include_bend_lines=False,
            )
            write_contour_dxf(
                clean_ref,
                contour_kind='rect',
                flat_length_mm=300.0,
                flat_width_mm=160.0,
                holes=[{'cx': 60.0, 'cy': 40.0, 'diameter_mm': 10.0}],
                bend_lines=[{'start': (0.0, 80.0), 'end': (300.0, 80.0)}],
                corner_fillet_mm=5.0,
                include_bend_lines=True,
            )
            clean_rep = inspect_dxf_dfm(
                clean_cut,
                thickness_mm=4.0,
                radius_mm=1.0,
                bend_reference_dxf=clean_ref,
                bend_angles_deg=[90.0],
            )
            self.assertFalse(clean_rep['production_approved'])
            self.assertTrue(clean_rep['passed_preflight'], clean_rep)
            self.assertEqual(clean_rep['error_count'], 0)
            self.assertEqual(clean_rep['warning_count'], 0)

            # 2) Defective 4T part catching small hole, edge proximity, bend proximity, short flange, oversize & non-90°
            bad_cut = tp / 'bad_cut.dxf'
            bad_ref = tp / 'bad_ref.dxf'
            write_contour_dxf(
                bad_cut,
                contour_kind='rect',
                flat_length_mm=3200.0,
                flat_width_mm=1600.0,
                holes=[
                    {'cx': 200.0, 'cy': 200.0, 'diameter_mm': 2.0},   # < 0.8*4 = 3.2 -> error
                    {'cx': 6.0, 'cy': 200.0, 'diameter_mm': 8.0},     # wall=2mm < 4mm -> error
                    {'cx': 200.0, 'cy': 5.0, 'diameter_mm': 8.0},     # wall_to_bend(y=12) = 3mm < 9mm -> error
                ],
                include_bend_lines=False,
            )
            write_contour_dxf(
                bad_ref,
                contour_kind='rect',
                flat_length_mm=3200.0,
                flat_width_mm=1600.0,
                bend_lines=[{'start': (0.0, 12.0), 'end': (3200.0, 12.0)}],
                include_bend_lines=True,
            )
            bad_rep = inspect_dxf_dfm(
                bad_cut,
                thickness_mm=4.0,
                radius_mm=1.0,
                bend_reference_dxf=bad_ref,
                bend_angles_deg=[45.0, 90.0],
            )
            self.assertFalse(bad_rep['passed_preflight'])
            codes = {f['code'] for f in bad_rep['findings']}
            self.assertTrue(
                {
                    'hole_diameter_too_small',
                    'hole_too_close_to_edge',
                    'hole_too_close_to_bend',
                    'flange_too_short_for_v_die',
                    'blank_exceeds_laser_bed',
                    'unconfirmed_non_90_bend_rule',
                }.issubset(codes),
                codes,
            )

            # 3) Open contour DXF -> cutting_topology_defect
            import ezdxf
            open_p = tp / 'open.dxf'
            doc = ezdxf.new('R2007')
            doc.units = 4
            doc.modelspace().add_line((0, 0), (100, 0))
            doc.modelspace().add_line((100, 0), (100, 50))
            doc.saveas(str(open_p))
            open_rep = inspect_dxf_dfm(open_p, thickness_mm=3.0, radius_mm=1.0)
            self.assertFalse(open_rep['passed_preflight'])
            self.assertIn('cutting_topology_defect', {f['code'] for f in open_rep['findings']})

    def test_assembly_interference_clearance_and_baseline_diff(self) -> None:
        from assembly_interference_preflight import evaluate_interference_records

        clean = evaluate_interference_records(
            [{'components': ['A.step-1', 'B.step-1'], 'volume_mm3': 0.005}],
            clearance_records=[{'components': ['B.step-1', 'C.step-1'], 'min_distance_mm': 2.5}],
        )
        self.assertFalse(clean['production_approved'])
        self.assertTrue(clean['passed_preflight'])
        self.assertEqual(clean['error_count'], 0)

        bad = evaluate_interference_records(
            [
                {'components': ['SidePlate-1', 'CrossBeam-1'], 'volume_mm3': 18.4},
                {'components': ['Pin-1', 'HolePlate-1'], 'volume_m3': 2.5e-10},  # 0.25 mm3 -> warning
            ],
            clearance_records=[
                {'components': ['Motor-1', 'Guard-1'], 'min_distance_mm': -0.75},
                {'components': ['Sensor-1', 'Roller-1'], 'min_distance_mm': 0.2},
            ],
        )
        self.assertFalse(bad['passed_preflight'])
        self.assertFalse(bad['production_approved'])
        self.assertEqual(bad['error_count'], 2)
        self.assertGreaterEqual(bad['warning_count'], 2)
        codes = {f['code'] for f in bad['findings']}
        self.assertEqual(
            codes,
            {'hard_interference', 'minor_interference_or_fit', 'negative_clearance_overlap', 'clearance_below_minimum'},
        )

        drift = evaluate_interference_records(
            [{'components': ['A-1', 'B-1'], 'volume_mm3': 0.5}],
            expected_baseline=[{'components': ['A-1', 'B-1'], 'volume_mm3': 0.1}],
            families=['A', 'B'],
        )
        self.assertFalse(drift['passed_preflight'])
        self.assertIn('interference_baseline_drift', {f['code'] for f in drift['findings']})

        for malformed in (
            [{'components': ['OnlyOne-1'], 'volume_mm3': 1.0}],
            [{'components': ['A-1', 'B-1'], 'volume_mm3': float('nan')}],
            [{'components': ['A-1', 'B-1'], 'volume_mm3': 1.0, 'volume_m3': 1e-9}],
            [{'components': ['A-1', 'B-1'], 'volume_mm3': True}],
        ):
            with self.subTest(malformed=malformed):
                with self.assertRaises(ValueError):
                    evaluate_interference_records(malformed)

    def test_delivery_revision_diff_json_and_markdown(self) -> None:
        from delivery_revision_diff import compare_delivery_revisions

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            old_dir = tp / 'rev_r01'
            new_dir = tp / 'rev_r02'
            diff_dir = tp / 'diff_out'
            for d, ver_flag, fl, thk, qty_r, sha in (
                (old_dir, 'R01', 1000.0, 4.0, 10, '1' * 64),
                (new_dir, 'R02', 1200.0, 4.0, 12, '2' * 64),
            ):
                (d / '01_整机激光下料').mkdir(parents=True)
                (d / '02_公司五张套图').mkdir(parents=True)
                (d / '01_整机激光下料' / 'laser_export_manifest.json').write_text(json.dumps({
                    'schema_version': 1,
                    'kind': 'assembly_laser_export',
                    'order': 'ORD-DIFF',
                    'revision': ver_flag,
                    'sheet_parts': [{
                        'name': '两侧挡板',
                        'thickness_mm': thk,
                        'flat_length_mm': fl,
                        'flat_width_mm': 220.0,
                        'bend_count': 2,
                        'bend_angles_deg': [90.0, 90.0],
                        'unit_qty': 2,
                        'dxf_sha256': sha,
                    }],
                    'weldment_cut_list': [{
                        'parent_part': '机架',
                        'item_name': '主纵梁',
                        'profile_spec': '40x60方管',
                        'length_mm': fl,
                        'angle1_deg': 90.0 if ver_flag == 'R01' else 45.0,
                        'angle2_deg': 90.0 if ver_flag == 'R01' else 45.0,
                        'unit_qty': 2,
                    }],
                }, ensure_ascii=False), encoding='utf-8')
                (d / '02_公司五张套图' / 'five_sheets_manifest.json').write_text(json.dumps({
                    'schema_version': 1,
                    'kind': 'company_five_sheets',
                    'order': 'ORD-DIFF',
                    'revision': ver_flag,
                    'bom': [
                        {'no': 1, 'name': '无动力滚筒', 'spec': '%%C50-794mm', 'qty': qty_r, 'remark': '外购件'},
                        {'no': 2, 'name': '两侧挡板', 'spec': f'L{int(fl)}', 'qty': 2, 'remark': '加工件'},
                    ],
                    'sheets': [{'name': '钣金图', 'sha256': sha, 'path': str(d / '02_公司五张套图' / '钣金图.dxf')}],
                }, ensure_ascii=False), encoding='utf-8')

            rep = compare_delivery_revisions(old_dir, new_dir, write_dir=diff_dir)
            self.assertFalse(rep['production_approved'])
            self.assertFalse(rep['engineering_defects_auto_closed'])
            self.assertTrue(rep['has_changes'])
            self.assertEqual(rep['counts']['sheet_changes'], 1)
            self.assertEqual(rep['counts']['weldment_changes'], 1)
            self.assertEqual(rep['counts']['five_sheet_changes'], 1)
            self.assertEqual(rep['sheet_changes'][0]['fields']['flat_size_mm']['delta_length_mm'], 200.0)
            self.assertTrue((diff_dir / 'revision_diff_report.json').is_file())
            md_path = diff_dir / '改版变更清单.md'
            self.assertTrue(md_path.is_file())
            self.assertIn('ΔL=+200mm', md_path.read_text(encoding='utf-8'))

    def test_multibody_weldment_non90_irregular_contour_and_scan_isolation(self) -> None:
        from assembly_laser_export import export_assembly_laser_dxfs
        from multibody_and_bend_support import evaluate_part_bends
        from sheet_cad_delivery import audit_cutting_dxf
        from ui.pages.drawing_delivery_page import scan_workshop_source
        from workshop_manifest import collect_workshop_manifest

        # Direct non-90° bend contract: never invent default K-factor
        bend_res = evaluate_part_bends(4.0, 1.0, [90.0, 45.0])
        self.assertTrue(bend_res['has_non_90_bends'])
        self.assertFalse(bend_res['all_bends_confirmed'])
        self.assertEqual(bend_res['pending_bends'], 1)
        self.assertIsNotNone(bend_res['bends'][0]['deduction_mm'])
        self.assertIsNone(bend_res['bends'][1]['deduction_mm'])
        self.assertFalse(bend_res['production_approved'])

        fixture = {
            'configuration': '默认',
            'assembly_path': 'C:/mock/多实体与焊件总装.SLDASM',
            'assembly_sha256': 'b' * 64,
            'parts': [
                {
                    'name': '复合支架',
                    'is_sheet_metal': True,
                    'unit_qty': 1,
                    'bodies': [
                        {
                            'body_name': '上盖板',
                            'is_sheet_metal': True,
                            'thickness_mm': 4.0,
                            'radius_mm': 1.0,
                            'flat_length_mm': 400.0,
                            'flat_width_mm': 200.0,
                            'contour_kind': 'l_notch',
                            'bend_angles_deg': [45.0, 90.0],
                            'bend_lines': [{'start': (0.0, 90.0), 'end': (400.0, 90.0)}],
                            'holes': [{'cx': 80.0, 'cy': 40.0, 'diameter_mm': 10.0}],
                        },
                        {
                            'body_name': '下底板',
                            'is_sheet_metal': True,
                            'thickness_mm': 3.0,
                            'radius_mm': 1.0,
                            'flat_length_mm': 260.0,
                            'flat_width_mm': 140.0,
                            'contour_kind': 'rect',
                            'corner_fillet_mm': 8.0,
                            'bend_count': 1,
                            'holes': [{'cx': 60.0, 'cy': 70.0, 'diameter_mm': 8.0}],
                        },
                    ],
                    'weldment_cut_list': [
                        {
                            'item_name': '斜撑方管',
                            'profile_spec': '40x60x2.5方管',
                            'length_mm': 850.0,
                            'angle1_deg': 45.0,
                            'angle2_deg': 45.0,
                            'quantity': 2,
                        },
                    ],
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'multi_out'
            manifest = export_assembly_laser_dxfs(
                None,
                out_dir,
                sets_qty=2,
                order='ORD-B9',
                revision='R01',
                render_preview=False,
                offline_fixture=fixture,
            )
            self.assertFalse(manifest['production_approved'])
            self.assertEqual(len(manifest['sheet_parts']), 2)
            self.assertEqual(len(manifest['weldment_cut_list']), 1)

            dxf_upper = out_dir / '4T' / '4T-复合支架__上盖板-x1.dxf'
            dxf_lower = out_dir / '3T' / '3T-复合支架__下底板-x1.dxf'
            self.assertTrue(dxf_upper.is_file())
            self.assertTrue(dxf_lower.is_file())
            self.assertTrue((out_dir / 'dfm_preflight_report.json').is_file())
            self.assertIsNotNone(manifest['dfm_preflight'])

            # Rounded corner ARC+LINE cutting DXF must pass closure topology cleanly
            lower_audit = audit_cutting_dxf(dxf_lower)
            self.assertEqual(lower_audit['issues'], ['native_flat_size_not_supplied'])

            # Net blank area reflects L-notch + hole cutout (< 400*200=80000)
            upper_row = next(r for r in manifest['sheet_parts'] if r['body_name'] == '上盖板')
            self.assertLess(upper_row['net_area_mm2'], 80000.0)
            self.assertEqual(upper_row['bend_angles_deg'], [45.0, 90.0])

            # Excel (or CSV fallback on minimal Python) merges weldment cut list with 45°/45° miter angle note
            xl_info = manifest.get('excel_summary') or {}
            if xl_info.get('format') == 'xlsx':
                import openpyxl
                wb = openpyxl.load_workbook(str(out_dir / '采购与下料汇总.xlsx'), data_only=False)
                self.assertEqual(wb.sheetnames, ['总BOM明细', '钣金激光下料', '型材方管下料', '外购标准件采购'])
                self.assertIn('45°/45°切角', str(wb['型材方管下料']['B2'].value))
            else:
                tube_csv = next(Path(it['path']) for it in xl_info.get('csv_files') or () if '型材方管下料' in str(it.get('path')))
                self.assertIn('45°/45°切角', tube_csv.read_text(encoding='utf-8-sig'))

            # scan_workshop_source MUST ignore dfm_preflight_report.json and job_checkpoint.json
            scanned = scan_workshop_source(out_dir)
            self.assertEqual(len(scanned['reports']), 1)
            self.assertTrue(scanned['reports'][0].endswith('laser_export_manifest.json'))

            with self.assertRaises(ValueError):
                collect_workshop_manifest(
                    str(out_dir),
                    order='ORD-B9',
                    revision='R01',
                    reports=[str(out_dir / 'dfm_preflight_report.json')],
                )

    def test_end_to_end_cli_mcp_stage4_and_ui(self) -> None:
        import os
        from unittest.mock import patch
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline
        from multibody_and_bend_support import write_contour_dxf
        from sw_mcp_server import MCPServer
        UI = str(ROOT / 'ui')
        if UI not in sys.path:
            sys.path.append(UI)
        import desktop as desktop_ui
        import user_settings
        import tkinter as tk

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            # Prepare minimal DXF & interference fixture for CLI + MCP
            dxf_p = tp / 'sample.dxf'
            write_contour_dxf(dxf_p, flat_length_mm=300.0, flat_width_mm=150.0, holes=[{'cx': 50.0, 'cy': 50.0, 'diameter_mm': 12.0}])
            intf_fx = tp / 'intf_fx.json'
            intf_fx.write_text(json.dumps({
                'interferences': [{'components': ['Frame-1', 'Bracket-1'], 'volume_mm3': 8.2}],
                'clearances': [{'components': ['Roller-1', 'Guide-1'], 'min_distance_mm': 1.2}],
            }), encoding='utf-8')
            old_m = tp / 'old_laser.json'
            new_m = tp / 'new_laser.json'
            old_m.write_text(json.dumps({'schema_version': 1, 'kind': 'assembly_laser_export', 'revision': 'R01', 'sheet_parts': [{'name': '侧板', 'thickness_mm': 4.0, 'flat_length_mm': 500.0, 'flat_width_mm': 100.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_sha256': 'a' * 64}]}), encoding='utf-8')
            new_m.write_text(json.dumps({'schema_version': 1, 'kind': 'assembly_laser_export', 'revision': 'R02', 'sheet_parts': [{'name': '侧板', 'thickness_mm': 4.0, 'flat_length_mm': 520.0, 'flat_width_mm': 100.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_sha256': 'b' * 64}]}), encoding='utf-8')

            # CLI verification (with stdin=DEVNULL for Windows Python 3.14 safety)
            p_dfm = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'dfm-preflight', '--dxf', str(dxf_p), '--thickness', '4'],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertIn(p_dfm.returncode, (0, 3), p_dfm.stderr)
            self.assertTrue(json.loads(p_dfm.stdout)['passed_preflight'])

            p_intf = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'interference-preflight', '--offline-fixture', str(intf_fx)],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(p_intf.returncode, 1, p_intf.stdout)
            self.assertFalse(json.loads(p_intf.stdout)['passed_preflight'])

            p_diff = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'revision-diff', '--old', str(old_m), '--new', str(new_m), '--out', str(tp / 'cli_diff')],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(p_diff.returncode, 3, p_diff.stderr)
            self.assertEqual(json.loads(p_diff.stdout)['counts']['sheet_changes'], 1)
            self.assertTrue((tp / 'cli_diff' / '改版变更清单.md').is_file())

            # MCP verification
            srv = MCPServer()
            tlist = {t['name'] for t in srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['result']['tools']}
            self.assertTrue({'dfm_preflight', 'interference_preflight', 'revision_diff'}.issubset(tlist))
            mcp_diff = json.loads(srv.handle_message({
                'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                'params': {'name': 'revision_diff', 'arguments': {'old_source': str(old_m), 'new_source': str(new_m)}},
            })['result']['content'][0]['text'])
            self.assertEqual(mcp_diff['counts']['sheet_changes'], 1)
            self.assertFalse(mcp_diff['production_approved'])

            # Full pipeline Stage 4 DFM verification when Chutu template exists
            tpl = detect_default_template_dir()
            if tpl is not None:
                fx_p = tp / 'pipe_fx.json'
                fx_p.write_text(json.dumps({
                    'configuration': '默认',
                    'assembly_path': str(tp / 'asm.SLDASM'),
                    'parts': [{
                        'name': '侧板', 'is_sheet_metal': True, 'thickness_mm': 4.0, 'radius_mm': 1.0,
                        'flat_length_mm': 800.0, 'flat_width_mm': 140.0, 'bend_count': 1, 'unit_qty': 2,
                    }],
                }), encoding='utf-8')
                pipe_dir = tp / 'full_pipe'
                pipe_res = run_full_delivery_pipeline(
                    pipe_dir,
                    template_dir=tpl,
                    machine_name='B9DFM测试线',
                    order='ORD-P9',
                    revision='R01',
                    offline=True,
                    offline_laser_fixture=fx_p,
                    render_preview=False,
                )
                dfm_stage = pipe_res['stages']['visual_review']['dfm_preflight']
                self.assertTrue(dfm_stage['passed_preflight'])
                self.assertTrue((pipe_dir / '04_视觉与几何自检' / 'dfm_preflight_report.json').is_file())

            # Headless UI verification for DrawingDeliveryPage Tab 2 buttons & methods
            with (
                patch.dict(os.environ, {'LOCALAPPDATA': str(tp), 'SW_AI_THEME': 'light'}),
                patch.object(user_settings, 'settings_path', lambda: tp / 'settings.json'),
                patch.object(desktop_ui, '_THEME_PREFS', tp / 'theme'),
                patch.object(desktop_ui, 'remember_theme', lambda _t: None),
            ):
                root = tk.Tk()
                root.withdraw()
                try:
                    view = desktop_ui.Workbench(root)
                    page = view.switch_page('delivery')
                    page.switch_delivery_tab('inspect')
                    root.update()
                    self.assertTrue(hasattr(page, 'dfm_preflight_btn'))
                    self.assertTrue(hasattr(page, 'revision_diff_btn'))
                    self.assertIn('已检 1 件', page.build_dfm_summary_text({'parts_checked': 1, 'error_count': 0, 'warning_count': 0, 'passed_preflight': True, 'parts': []}))
                    ui_diff = page.run_revision_diff_on_dirs(old_m, new_m)
                    self.assertEqual(ui_diff['counts']['sheet_changes'], 1)
                finally:
                    root.destroy()


if __name__ == '__main__':
    unittest.main()
