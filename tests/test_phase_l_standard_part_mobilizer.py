# -*- coding: utf-8 -*-
"""Phase L 端到端测试：外部下载标准件一键活动化（气缸/导轨/铰链）、极限配置生成、本地复用库、总装柔性切换与 MCP v0.10.0。"""

from __future__ import annotations

import gc
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
for rel in ('src', '.'):
    cand = str(ROOT / rel)
    if cand not in sys.path:
        sys.path.insert(0, cand)

from cad_checkpoint import digest_file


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


class TestPhaseLStandardPartMobilizer(unittest.TestCase):
    def test_scan_and_mobilize_cylinder_guide_hinge_and_single_body_guard(self):
        from standard_part_mobilizer import mobilize_standard_part, scan_external_standard_part

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1) 多实体气缸 STEP（带 3D Interconnect + 从型号自动识别行程 100mm）
            dl_dir = base / 'downloads'
            dl_dir.mkdir()
            cyl_step = dl_dir / 'SC40-100.STEP'
            cyl_step.write_text('ISO-10303-21;SC40-100;END-ISO-10303-21;\n', encoding='utf-8')
            sha0 = digest_file(cyl_step)

            cyl_fx = {
                'name': 'SC40-100',
                'source_kind': 'multibody_part',
                'has_3d_interconnect': True,
                'items': [
                    {'name': 'Cylinder_Barrel_Body', 'kind': 'solid_body', 'bbox_mm': [-30, -30, 0, 30, 30, 145]},
                    {'name': 'Piston_Rod_Shaft', 'kind': 'solid_body', 'bbox_mm': [-10, -10, 40, 10, 10, 260]},
                ],
            }
            scan = scan_external_standard_part(cyl_step, offline_fixture=cyl_fx)
            self.assertTrue(scan['can_mobilize'])
            self.assertTrue(scan['has_3d_interconnect'])
            self.assertEqual(scan['motion_type'], 'linear')
            self.assertEqual(scan['recommended_axis'], 'Z')
            self.assertEqual(scan['recommended_max_travel'], 100.0)
            self.assertEqual([it['name'] for it in scan['items'] if it['role'] == 'fixed'], ['Cylinder_Barrel_Body'])
            self.assertEqual([it['name'] for it in scan['items'] if it['role'] == 'moving'], ['Piston_Rod_Shaft'])
            self.assertEqual(digest_file(cyl_step), sha0)

            # 严禁输出到原文件所在目录
            with self.assertRaises(ValueError):
                mobilize_standard_part(cyl_step, dl_dir, offline_fixture=cyl_fx)

            # 正常隔离改造（拆出定子/动子零件 + 可动 SLDASM + 4 配置 + 外购属性）
            cyl_out = base / 'mobilized_cyl'
            mob = mobilize_standard_part(
                cyl_step,
                cyl_out,
                motion_type=scan['motion_type'],
                axis=scan['recommended_axis'],
                min_travel=0.0,
                max_travel=100.0,
                brand='亚德客 AirTAC',
                model_code='SC40x100',
                category='标准气缸',
                offline_fixture=cyl_fx,
            )
            self.assertTrue(mob['source_unchanged'])
            self.assertEqual(mob['links_broken_count'], 1)
            self.assertTrue(Path(mob['output_assembly_path']).is_file())
            self.assertEqual(len(mob['generated_files']), 3)  # 定子 + 动子 + 装配体
            cfg_names = [c['name'] for c in mob['blueprint']['configurations']]
            self.assertEqual(cfg_names, ['默认_自由拖动', '缩回_0mm', '中位_50mm', '伸出_100mm'])
            self.assertEqual(mob['blueprint']['custom_properties']['备注'], '外购件')
            self.assertFalse(mob['production_approved'])
            self.assertEqual(digest_file(cyl_step), sha0)

            # 2) 直线导轨滑块：从导轨与滑块包围盒长度自动反推行程序列
            guide_fx = {
                'name': 'HIWIN_HGR20R',
                'source_kind': 'assembly',
                'has_3d_interconnect': False,
                'items': [
                    {'name': 'HGR20_Rail', 'kind': 'component', 'bbox_mm': [0, -10, 0, 500, 10, 18]},
                    {'name': 'HGH20CA_Carriage', 'kind': 'component', 'bbox_mm': [20, -22, 8, 97, 22, 30]},
                ],
            }
            g_scan = scan_external_standard_part(None, offline_fixture=guide_fx)
            self.assertEqual(g_scan['recommended_axis'], 'X')
            # rail 500 - carriage 77 - 10 = 413mm
            self.assertAlmostEqual(g_scan['recommended_max_travel'], 413.0, places=1)
            g_mob = mobilize_standard_part(
                None,
                base / 'mobilized_guide',
                axis='X',
                min_travel=0.0,
                max_travel=g_scan['recommended_max_travel'],
                brand='HIWIN',
                model_code='HGR20R-500+HGH20CA',
                category='直线导轨滑块',
                offline_fixture=guide_fx,
            )
            self.assertEqual(g_mob['blueprint']['axis'], 'X')
            self.assertEqual(len(g_mob['generated_files']), 1)

            # 3) 旋转铰链：角度极限配合 0~180 deg 与 闭合/半开/全开 配置
            hinge_fx = {
                'name': '工业铰链CL218',
                'source_kind': 'assembly',
                'items': [
                    {'name': 'Hinge_Base_Fixed', 'kind': 'component', 'bbox_mm': [-20, 0, -20, 20, 6, 20]},
                    {'name': 'Hinge_Door_Leaf', 'kind': 'component', 'bbox_mm': [0, 0, -20, 40, 6, 20]},
                ],
            }
            h_scan = scan_external_standard_part(None, offline_fixture=hinge_fx)
            self.assertEqual(h_scan['motion_type'], 'rotary')
            h_mob = mobilize_standard_part(
                None,
                base / 'mobilized_hinge',
                motion_type='rotary',
                axis='Z',
                min_travel=0.0,
                max_travel=180.0,
                category='铰链/合页',
                offline_fixture=hinge_fx,
            )
            self.assertEqual([c['name'] for c in h_mob['blueprint']['configurations']], ['默认_自由拖动', '闭合_0deg', '半开_90deg', '全开_180deg'])
            self.assertEqual(h_mob['blueprint']['mates'][2]['type'], 'limit_angle')

            # 4) 单一融合死块拦截（仅 1 个实体时禁止欺骗成功）
            dead_fx = {
                'name': 'Fused_Cylinder',
                'source_kind': 'multibody_part',
                'items': [{'name': 'Imported1', 'kind': 'solid_body', 'bbox_mm': [0, 0, 0, 50, 50, 200]}],
            }
            d_scan = scan_external_standard_part(None, offline_fixture=dead_fx)
            self.assertFalse(d_scan['can_mobilize'])
            self.assertEqual(d_scan['source_kind'], 'single_body_warning')
            with self.assertRaises(ValueError):
                mobilize_standard_part(None, base / 'bad_out', offline_fixture=dead_fx)

    def test_reusable_library_and_assembly_flexible_toggle(self):
        from standard_part_mobilizer import (
            delete_from_mobilized_library,
            inspect_assembly_subassemblies,
            list_mobilized_library,
            mobilize_standard_part,
            set_subassemblies_flexible_copy,
        )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            lib_dir = base / 'my_mob_lib'
            fx = {
                'name': 'MGPM32-50',
                'source_kind': 'multibody_part',
                'items': [
                    {'name': 'Body', 'kind': 'solid_body', 'bbox_mm': [0, 0, 0, 92, 48, 80]},
                    {'name': 'Plate_Rod', 'kind': 'solid_body', 'bbox_mm': [0, 0, 80, 92, 48, 95]},
                ],
            }
            mob = mobilize_standard_part(
                None,
                base / 'mgpm_out',
                max_travel=50.0,
                brand='SMC',
                model_code='MGPM32-50',
                save_to_library=True,
                library_dir=lib_dir,
                offline_fixture=fx,
            )
            lib_all = list_mobilized_library(keyword='MGPM', library_dir=lib_dir)
            self.assertEqual(lib_all['count'], 1)
            self.assertTrue(lib_all['entries'][0]['exists_on_disk'])
            eid = mob['library_entry']['id']

            del_res = delete_from_mobilized_library(eid, library_dir=lib_dir)
            self.assertEqual(del_res['removed_count'], 1)
            self.assertEqual(list_mobilized_library(library_dir=lib_dir)['count'], 0)

            # 总装子装配体扫描 + 隔离副本一键切换为柔性 + 伸出配置
            main_asm = base / 'Machine_Main.SLDASM'
            main_asm.write_text('MAIN_ASM_BYTES\n', encoding='utf-8')
            sha_asm = digest_file(main_asm)
            asm_fx = {
                'subassemblies': [
                    {'name': 'Side_Frame-1', 'solving': 'rigid', 'active_configuration': 'Default'},
                    {'name': 'SC40x100_可动标准件-1', 'solving': 'rigid', 'active_configuration': '缩回_0mm', 'available_configurations': ['默认_自由拖动', '缩回_0mm', '伸出_100mm']},
                ]
            }
            insp = inspect_assembly_subassemblies(main_asm, offline_fixture=asm_fx)
            self.assertEqual(insp['subassembly_count'], 2)
            self.assertEqual(insp['rigid_actuator_count'], 1)

            upd = set_subassemblies_flexible_copy(
                main_asm,
                base / 'flex_copy_out',
                ['SC40x100_可动标准件-1'],
                solving='flexible',
                target_configuration='伸出_100mm',
                offline_fixture=asm_fx,
            )
            self.assertEqual(upd['updated_count'], 1)
            self.assertEqual(upd['updated_subassemblies'][0]['active_configuration'], '伸出_100mm')
            self.assertTrue(Path(upd['copy_asm_path']).is_file())
            self.assertEqual(digest_file(main_asm), sha_asm)
            self.assertFalse(upd['production_approved'])

    def test_mcp_v010_tools_and_sandbox(self):
        from sw_mcp_server import MCPServer, TOOL_SPECS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / 'workspace'
            ws.mkdir()
            lib = ws / 'mob_lib'
            src_step = ws / 'MGPM25-75.STEP'
            src_step.write_text('ISO-10303-21;\n', encoding='utf-8')
            asm_f = ws / 'Conveyor.SLDASM'
            asm_f.write_text('ASM\n', encoding='utf-8')

            srv = MCPServer(allowed_roots=[ws])
            init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertIn(init_r['result']['serverInfo']['version'], {'0.10.0', '0.11.0', '0.12.0'})

            list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            names = {t['name'] for t in list_r['result']['tools']}
            self.assertGreaterEqual(len(TOOL_SPECS), 48)
            new_tools = {
                'scan_external_standard_part',
                'mobilize_standard_part',
                'manage_mobilized_standard_parts',
                'toggle_assembly_flexible_subassemblies',
            }
            self.assertTrue(new_tools.issubset(names))

            fx = {
                'name': 'MGPM25-75',
                'source_kind': 'multibody_part',
                'items': [
                    {'name': 'Body_Housing', 'kind': 'solid_body', 'bbox_mm': [0, 0, 0, 80, 40, 90]},
                    {'name': 'Guide_Rod_Plate', 'kind': 'solid_body', 'bbox_mm': [0, 0, 90, 80, 40, 105]},
                ],
            }
            calls = (
                ('scan_external_standard_part', {'source_path': str(src_step), 'offline_fixture': fx}),
                ('mobilize_standard_part', {'source_path': str(src_step), 'out_dir': str(ws / 'mob_out'), 'max_travel': 75.0, 'save_to_library': True, 'library_dir': str(lib), 'offline_fixture': fx}),
                ('manage_mobilized_standard_parts', {'action': 'list', 'keyword': 'MGPM', 'library_dir': str(lib)}),
                ('toggle_assembly_flexible_subassemblies', {'action': 'update', 'asm_path': str(asm_f), 'out_dir': str(ws / 'flex_out'), 'target_subassemblies': ['MGPM25-75-1'], 'solving': 'flexible', 'offline_fixture': {'subassemblies': [{'name': 'MGPM25-75-1', 'solving': 'rigid'}]}}),
            )
            for idx, (tname, targs) in enumerate(calls, start=10):
                resp = srv.handle_message({'jsonrpc': '2.0', 'id': idx, 'method': 'tools/call', 'params': {'name': tname, 'arguments': targs}})
                self.assertFalse(resp['result']['isError'], resp)
                payload = json.loads(resp['result']['content'][0]['text'])
                self.assertFalse(payload['production_approved'])

            # 越界 source_path / library_dir 必须被 MCP 沙箱拒绝
            outside = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {'name': 'scan_external_standard_part', 'arguments': {'source_path': str(base / 'outside.step'), 'offline_fixture': fx}},
            })
            self.assertTrue(outside['result']['isError'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_phase_l_ui_dialogs_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)
            rp = view.switch_page('resize')

            mob_fx = {
                'name': 'SC50-150',
                'source_kind': 'multibody_part',
                'has_3d_interconnect': True,
                'items': [
                    {'name': 'Cylinder_Tube', 'kind': 'solid_body', 'bbox_mm': [-32, -32, 0, 32, 32, 195]},
                    {'name': 'Piston_Rod', 'kind': 'solid_body', 'bbox_mm': [-10, -10, 50, 10, 10, 340]},
                ],
            }
            mob_res = rp.open_standard_part_mobilizer_dialog(
                offline_fixture=mob_fx,
                out_dir=base / 'ui_mob_out',
                library_dir=base / 'ui_lib',
            )
            self.assertEqual(mob_res['blueprint']['max_travel'], 150.0)
            self.assertFalse(mob_res['production_approved'])

            # 1-click BOM handoff to delivery page
            rp.ctx.navigate('delivery', {'append_bom_rows': [mob_res['blueprint']['bom_row']]})
            dp = view.pages['delivery']
            self.assertEqual(len(dp._editable_bom), 1)
            self.assertEqual(dp._editable_bom[0]['remark'], '外购件')

            flex_res = rp.open_flexible_subassembly_dialog(
                offline_fixture={
                    'subassemblies': [
                        {'name': 'SC50-150_可动标准件-1', 'solving': 'rigid', 'active_configuration': '缩回_0mm', 'available_configurations': ['默认_自由拖动', '缩回_0mm', '伸出_150mm']},
                    ]
                },
                out_dir=base / 'ui_flex_out',
            )
            self.assertEqual(flex_res['updated_count'], 1)
            self.assertFalse(flex_res['production_approved'])

    def test_live_com_contract_sta_timeout_and_close_owned_doc_args(self):
        import ast

        src_dir = Path(__file__).resolve().parents[1] / 'src'
        modules = (
            'sw_active_doc_bridge.py',
            'standard_part_mobilizer.py',
            'batch_step_export.py',
            'assembly_batch_rename.py',
            'drawing_bundle_and_defeature.py',
        )
        for mod_name in modules:
            tree = ast.parse((src_dir / mod_name).read_text(encoding='utf-8'), filename=mod_name)
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                fn_name = (
                    node.func.id if isinstance(node.func, ast.Name)
                    else (node.func.attr if isinstance(node.func, ast.Attribute) else '')
                )
                if fn_name == 'run_on_task_sta':
                    kw_names = {kw.arg for kw in node.keywords}
                    self.assertIn('timeout', kw_names, f'{mod_name} line {node.lineno}: run_on_task_sta missing timeout=')
                elif fn_name == 'close_owned_document':
                    kw_names = {kw.arg for kw in node.keywords}
                    self.assertNotIn('lease', kw_names, f'{mod_name} line {node.lineno}: unexpected lease= kwarg')
                    self.assertGreaterEqual(len(node.args), 3, f'{mod_name} line {node.lineno}: expected (lease, app, title)')

    def test_add_plane_mate_sw_avoids_append_selection_pollution_and_wraps_feature(self):
        from standard_part_mobilizer import _add_plane_mate_sw

        selections: list[str] = []
        suppression_calls: list[tuple[int, int]] = []

        class _FakeFeat:
            Name = ''

            def SetSuppression2(self, state, opt, _cfgs):
                suppression_calls.append((state, opt))

        class _FakeExt:
            def SelectByID2(self, name, _tp, _x, _y, _z, append, _mark, _callout, _opt):
                # 仅中文基准面 + 无扩展名装配体名成功；失败的 append=True 模拟 SW2025 射线拾取污染选集
                hit = name.startswith('上视基准面@') and name.endswith('@TestAsm')
                if hit or append:
                    selections.append(name)
                return hit

        class _FakeModel:
            Extension = _FakeExt()

            def ClearSelection2(self, _all):
                selections.clear()

        class _FakeAsm:
            def AddMate5(self, *_args):
                # 必须只有 2 个干净选面，绝不允许超过 2 个
                if len(selections) != 2:
                    return (None, 0)
                return (_FakeFeat(), 1)

        mate = _add_plane_mate_sw(
            _FakeAsm(),
            _FakeModel(),
            'Body-1',
            'Rod-1',
            'TestAsm.SLDASM',
            plane_normal='Y',
            mate_type=0,
            mate_name='导向_Y重合',
        )
        self.assertEqual(mate.Name, '导向_Y重合')


if __name__ == '__main__':
    unittest.main()
