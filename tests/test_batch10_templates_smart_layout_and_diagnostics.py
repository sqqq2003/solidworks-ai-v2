# -*- coding: utf-8 -*-
"""Batch 10 离线/CLI/MCP/UI 验证：多机型模板包、智能防碰撞出图排版与装配重建四层因果诊断。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
UI = str(ROOT / 'ui')
for _p in (str(ROOT), SRC):
    if _p not in sys.path:
        sys.path.insert(0, _p)
if UI not in sys.path:
    sys.path.append(UI)


class Batch10TemplatesSmartLayoutAndDiagnosticsTests(unittest.TestCase):
    def test_machine_template_packs_registry_detect_params_and_five_sheets_hook(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets
        from machine_template_packs import (
            build_five_sheet_config_from_pack,
            detect_machine_template_pack,
            get_machine_template_pack,
            list_machine_template_packs,
            register_machine_template_pack,
            validate_pack_parameters,
        )

        builtins = list_machine_template_packs(include_user_dir=False)
        builtin_ids = {p['pack_id'] for p in builtins}
        self.assertEqual(builtin_ids, {'roller_conveyor', 'belt_conveyor', 'lift_platform', 'sheet_enclosure'})
        for p in builtins:
            self.assertFalse(p['production_approved'])

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            saved = register_machine_template_pack(
                {
                    'pack_id': 'spiral_chute',
                    'display_name': '螺旋滑槽输送机',
                    'keywords': ['螺旋滑槽', 'spiral'],
                    'parameter_schema': {
                        'length_mm': {'label': '中心高度', 'min': 500, 'max': 6000, 'default': 2000, 'required': True},
                    },
                },
                dest_dir=tp,
            )
            self.assertTrue(Path(saved['path']).is_file())
            self.assertFalse(saved['production_approved'])

            # Tampered SHA JSON must be ignored silently
            bad_p = tp / 'tampered.json'
            bad_p.write_text(json.dumps({
                'pack_id': 'bad_pack',
                'display_name': '篡改包',
                'keywords': ['bad'],
                'record_sha256': '0' * 64,
            }), encoding='utf-8')
            all_packs = list_machine_template_packs(extra_dirs=[tp], include_user_dir=False)
            self.assertIn('spiral_chute', {p['pack_id'] for p in all_packs})
            self.assertNotIn('bad_pack', {p['pack_id'] for p in all_packs})

            det_belt = detect_machine_template_pack('皮带总装_2m.SLDASM', ['包胶驱动滚筒', '托辊支架'])
            self.assertEqual(det_belt['status'], 'matched')
            self.assertEqual(det_belt['selected_pack_id'], 'belt_conveyor')
            self.assertFalse(det_belt['production_approved'])

            det_tie = detect_machine_template_pack('设备.SLDASM', ['滚筒', '皮带'])
            self.assertEqual(det_tie['status'], 'ambiguous')
            self.assertIsNone(det_tie['selected_pack_id'])

            det_none = detect_machine_template_pack('未知机构.SLDASM', ['底座'])
            self.assertEqual(det_none['status'], 'fallback_generic')
            self.assertIsNone(det_none['selected_pack_id'])

            belt_pack = get_machine_template_pack('belt_conveyor')
            bad_param = validate_pack_parameters(belt_pack, {'length_mm': 50, 'belt_width_mm': True})
            self.assertFalse(bad_param['valid'])
            self.assertGreaterEqual(len(bad_param['issues']), 2)
            ok_cfg = build_five_sheet_config_from_pack(belt_pack, machine_name='B10皮带测试线')
            self.assertEqual(ok_cfg['machine_pack_id'], 'belt_conveyor')

            tpl_dir = detect_default_template_dir()
            if tpl_dir is not None:
                out5 = tp / 'five_belt_pack'
                res5 = generate_five_sheets(
                    out5,
                    template_dir=tpl_dir,
                    machine_name='B10皮带机',
                    order='ORD-B10',
                    revision='R01',
                    offline=True,
                    render_preview=False,
                    machine_pack='belt_conveyor',
                )
                self.assertEqual(res5['machine_pack_id'], 'belt_conveyor')
                self.assertFalse(res5['production_approved'])

    def test_smart_drawing_layout_scale_collision_reflow_leader_uncross_and_dxf_audit(self) -> None:
        import ezdxf
        from cad_checkpoint import digest_file
        from drawing_smart_layout import (
            audit_dxf_annotation_collisions,
            recommend_sheet_and_scale,
            solve_annotation_layout,
        )

        rec = recommend_sheet_and_scale((1200.0, 800.0, 750.0), preferred_sheet='A3')
        self.assertFalse(rec['production_approved'])
        self.assertFalse(rec['cad_executed'])
        self.assertIn(rec['sheet'], {'A3', 'A2', 'A1', 'A0'})
        self.assertTrue(rec['scale'].startswith('1:'))
        self.assertTrue(rec['view_boxes'])

        # Test colliding annotations inside keepout zone + crossed balloons
        solved = solve_annotation_layout(
            [
                {'id': 'dim_title_hit', 'kind': 'dimension', 'bbox': [260.0, 20.0, 320.0, 36.0]},
                {'id': 'dim_overlap_a', 'kind': 'dimension', 'bbox': [40.0, 180.0, 100.0, 198.0]},
                {'id': 'dim_overlap_b', 'kind': 'dimension', 'bbox': [55.0, 185.0, 115.0, 203.0]},
                {'id': 'balloon_left_to_right', 'kind': 'balloon', 'bbox': [170.0, 220.0, 186.0, 236.0], 'anchor': [70.0, 120.0]},
                {'id': 'balloon_right_to_left', 'kind': 'balloon', 'bbox': [60.0, 220.0, 76.0, 236.0], 'anchor': [190.0, 120.0]},
            ],
            sheet_bounds=[0.0, 0.0, 420.0, 297.0],
            keepout_zones=[{'id': 'title_block', 'bbox': [225.0, 15.0, 405.0, 71.0]}],
            view_boxes=[[30.0, 85.0, 210.0, 155.0]],
            padding_mm=2.5,
        )
        self.assertGreaterEqual(solved['before_overlaps'], 1)
        self.assertGreaterEqual(solved['before_keepout_hits'], 1)
        self.assertGreaterEqual(solved['before_leader_crossings'], 1)
        self.assertEqual(solved['after_overlaps'], 0, solved)
        self.assertEqual(solved['after_keepout_hits'], 0, solved)
        self.assertEqual(solved['after_leader_crossings'], 0, solved)
        self.assertTrue(solved['passed_layout'])
        self.assertFalse(solved['production_approved'])

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            dxf_p = tp / 'ann_test.dxf'
            doc = ezdxf.new('R2007')
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (300, 0), (300, 200), (0, 200)], close=True)
            msp.add_text('DIM_100mm', dxfattribs={'insert': (50, 170), 'height': 6.0})
            msp.add_text('DIM_200mm', dxfattribs={'insert': (55, 171), 'height': 6.0})
            doc.saveas(str(dxf_p))
            before_sha = digest_file(dxf_p)

            out_rep_dir = tp / 'layout_out'
            dxf_rep = audit_dxf_annotation_collisions(dxf_p, write_dir=out_rep_dir)
            self.assertEqual(digest_file(dxf_p), before_sha)
            self.assertGreaterEqual(dxf_rep['before_overlaps'], 1)
            self.assertEqual(dxf_rep['after_overlaps'], 0)
            self.assertTrue((out_rep_dir / 'drawing_layout_report.json').is_file())

    def test_assembly_reconstruction_diagnostics_causal_ordering_and_markdown(self) -> None:
        from assembly_reconstruction_diagnostics import run_assembly_reconstruction_diagnostics

        snapshot = {
            'assembly_id': 'ConveyorAsm_B10',
            'external_references': [
                {'name': 'MissingSub.SLDPRT', 'path': 'D:/missing/MissingSub.SLDPRT', 'status': 'missing'},
            ],
            'equations': [
                {'index': 0, 'equation': '"DeckHeight" = "Height" - 50', 'value': 700.0},
                {'index': 1, 'equation': '"Height" = 850', 'value': 850.0},
                {'index': 2, 'equation': '"BadSpan" = "Width" * 2', 'value': 100.0},
            ],
            'feature_errors': [
                {'component': 'SidePlate-1', 'feature': 'Edge-Flange2', 'error_code': 3, 'severity': 'error'},
            ],
            'replaced_components': ['SidePlate-1'],
            'components': [
                {'id': 'Frame-1', 'entities': {'Face_Base': {'type': 'face', 'normal': [0, 0, 1], 'area': 5000}}},
                {
                    'id': 'SidePlate-1',
                    'entities': {
                        'NewFace_A': {'type': 'face', 'normal': [0, 0, -1], 'centroid': [100, 0, 0], 'area': 2000},
                        'NewFace_B': {'type': 'face', 'normal': [0, 0, -1], 'centroid': [101, 0, 0], 'area': 2000},
                    },
                },
                {'id': 'LooseRoller-1', 'entities': {'Cyl_1': {'type': 'cylinder'}}},
            ],
            'mates': [
                {
                    'id': 'Mate_FixedFrame',
                    'type': 'fixed',
                    'references': [{'component': 'Frame-1', 'entity': 'Face_Base'}, {'component': 'Frame-1', 'entity': 'Face_Base'}],
                },
                {
                    'id': 'Mate_Ambiguous',
                    'type': 'coincident',
                    'references': [
                        {'component': 'Frame-1', 'entity': 'Face_Base'},
                        {
                            'component': 'SidePlate-1',
                            'entity': 'OldFace_Gone',
                            'entity_type': 'face',
                            'last_known_geometry': {'type': 'face', 'normal': [0, 0, -1], 'centroid': [100, 0, 0], 'area': 2000},
                        },
                    ],
                },
                {
                    'id': 'Mate_Over',
                    'type': 'parallel',
                    'error_code': 5,
                    'status': 'over_defined',
                    'references': [
                        {'component': 'Frame-1', 'entity': 'Face_Base'},
                        {'component': 'SidePlate-1', 'entity': 'NewFace_A'},
                    ],
                },
            ],
        }

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'diag_out'
            rep = run_assembly_reconstruction_diagnostics(out_dir=out_dir, offline_fixture=snapshot)
            self.assertFalse(rep['production_approved'])
            self.assertFalse(rep['cad_executed'])
            self.assertEqual(rep['status'], 'repair_required')
            self.assertLess(rep['health_score'], 100)

            phases = [s['phase'] for s in rep['repair_sequence']]
            self.assertEqual(phases, [1, 2, 3, 4], rep['repair_sequence'])
            self.assertTrue((out_dir / 'reconstruction_diagnostics_report.json').is_file())
            md_p = out_dir / '装配重建诊断与修复方案.md'
            self.assertTrue(md_p.is_file())
            md_txt = md_p.read_text(encoding='utf-8')
            self.assertIn('Phase 1', md_txt)
            self.assertIn('Phase 4', md_txt)

            # Ambiguous mate repair must preserve ambiguous status (never auto-guess)
            props = rep['layers']['mates']['repair_proposals']['repair_proposals']
            amb_prop = next(p for p in props if p['mate_id'] == 'Mate_Ambiguous')
            self.assertFalse(amb_prop['auto_repairable'])
            self.assertEqual(amb_prop['status'], 'ambiguous_candidates')

    def test_workshop_source_ignores_batch10_reports_and_manifest_rejects_them(self) -> None:
        from assembly_laser_export import export_assembly_laser_dxfs
        from ui.pages.drawing_delivery_page import scan_workshop_source
        from workshop_manifest import collect_workshop_manifest

        fixture = {
            'configuration': '默认',
            'assembly_path': 'C:/mock/Asm.SLDASM',
            'parts': [{
                'name': '支架板',
                'is_sheet_metal': True,
                'thickness_mm': 4.0,
                'radius_mm': 1.0,
                'flat_length_mm': 200.0,
                'flat_width_mm': 100.0,
                'bend_count': 1,
                'unit_qty': 2,
            }],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'laser_ws'
            export_assembly_laser_dxfs(
                None, out_dir, sets_qty=1, order='ORD-B10W', revision='R01', render_preview=False, offline_fixture=fixture,
            )
            (out_dir / 'reconstruction_diagnostics_report.json').write_text(
                json.dumps({'schema_version': 1, 'artifact_type': 'reconstruction_diagnostics_report'}),
                encoding='utf-8',
            )
            (out_dir / 'drawing_layout_report.json').write_text(
                json.dumps({'schema_version': 1, 'artifact_type': 'drawing_layout_report'}),
                encoding='utf-8',
            )
            (out_dir / 'custom_pack.json').write_text(
                json.dumps({'schema_version': 1, 'artifact_type': 'machine_template_pack', 'kind': 'company_five_sheets'}),
                encoding='utf-8',
            )

            scanned = scan_workshop_source(out_dir)
            self.assertEqual(len(scanned['reports']), 1)
            self.assertTrue(scanned['reports'][0].endswith('laser_export_manifest.json'))

            for bad_name in ('reconstruction_diagnostics_report.json', 'drawing_layout_report.json', 'custom_pack.json'):
                with self.assertRaises(ValueError):
                    collect_workshop_manifest(
                        str(out_dir),
                        order='ORD-B10W',
                        revision='R01',
                        reports=[str(out_dir / bad_name)],
                    )

    def test_cli_mcp_and_ui_machine_pack_selector_integration(self) -> None:
        from sw_mcp_server import MCPServer
        import desktop as desktop_ui
        import user_settings
        import tkinter as tk

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            # 1) CLI subcommands (pass stdin=DEVNULL)
            p_mp = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'machine-packs', '--list'],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(p_mp.returncode, 3, p_mp.stderr)
            mp_json = json.loads(p_mp.stdout)
            self.assertGreaterEqual(mp_json['count'], 4)
            self.assertFalse(mp_json['production_approved'])

            lay_fx = tp / 'lay_fx.json'
            lay_fx.write_text(json.dumps({
                'model_extents_mm': [800.0, 500.0, 400.0],
                'items': [
                    {'id': 'd1', 'kind': 'dimension', 'bbox': [50.0, 50.0, 90.0, 65.0]},
                    {'id': 'd2', 'kind': 'dimension', 'bbox': [60.0, 55.0, 100.0, 70.0]},
                ],
            }), encoding='utf-8')
            p_lay = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'drawing-layout-check', '--fixture', str(lay_fx), '--out', str(tp / 'cli_lay')],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(p_lay.returncode, 3, p_lay.stderr)
            self.assertTrue(json.loads(p_lay.stdout)['passed_layout'])

            diag_fx = tp / 'diag_fx.json'
            diag_fx.write_text(json.dumps({
                'assembly_id': 'CliAsm',
                'external_references': [{'name': 'Missing.SLDPRT', 'path': 'X:/Missing.SLDPRT', 'status': 'missing'}],
            }), encoding='utf-8')
            p_diag = subprocess.run(
                [sys.executable, '-X', 'utf8', 'work/project.py', 'assembly-diagnostics', '--offline-fixture', str(diag_fx), '--out', str(tp / 'cli_diag')],
                cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
            )
            self.assertIn(p_diag.returncode, (0, 3), p_diag.stderr)
            self.assertEqual(json.loads(p_diag.stdout)['repair_sequence'][0]['layer'], 'external_references')
            self.assertTrue((tp / 'cli_diag' / '装配重建诊断与修复方案.md').is_file())

            # 2) MCP tools
            srv = MCPServer()
            tools = {t['name'] for t in srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})['result']['tools']}
            self.assertTrue({'list_machine_template_packs', 'smart_drawing_layout', 'diagnose_assembly_reconstruction'}.issubset(tools))

            m_mp = json.loads(srv.handle_message({
                'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                'params': {'name': 'list_machine_template_packs', 'arguments': {'asm_name': '提升机总装.SLDASM'}},
            })['result']['content'][0]['text'])
            self.assertEqual(m_mp['selected_pack_id'], 'lift_platform')

            m_lay = json.loads(srv.handle_message({
                'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call',
                'params': {'name': 'smart_drawing_layout', 'arguments': {'model_extents_mm': [900, 600, 400], 'preferred_sheet': 'A3'}},
            })['result']['content'][0]['text'])
            self.assertIn(m_lay['sheet'], {'A3', 'A2', 'A1', 'A0'})

            m_diag = json.loads(srv.handle_message({
                'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call',
                'params': {'name': 'diagnose_assembly_reconstruction', 'arguments': {'offline_fixture': {'assembly_id': 'McpAsm'}}},
            })['result']['content'][0]['text'])
            self.assertEqual(m_diag['health_score'], 100)

            # 3) Headless UI selector on DrawingDeliveryPage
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
                    root.update()
                    self.assertTrue(hasattr(page, 'machine_pack_combo'))
                    self.assertTrue(hasattr(page, 'detect_machine_pack_btn'))
                    self.assertIsNone(page.resolve_selected_machine_pack_id())
                    page.machine_pack_var.set('belt_conveyor · 皮带输送线')
                    self.assertEqual(page.resolve_selected_machine_pack_id(), 'belt_conveyor')
                    det_ui = page.detect_machine_pack_for_text('皮带总装.SLDASM', ['托辊'])
                    self.assertEqual(det_ui['selected_pack_id'], 'belt_conveyor')
                finally:
                    root.destroy()


if __name__ == '__main__':
    unittest.main()
