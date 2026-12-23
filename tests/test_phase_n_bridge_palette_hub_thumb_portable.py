# -*- coding: utf-8 -*-
"""Phase N 端到端测试：SW当前激活文档接管、实机COM排雷自检、Ctrl+K命令面板、订单总档案持久化、零SW 3D缩略图、便携分发包与MCP v0.12.0。"""

from __future__ import annotations

import gc
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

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


class TestPhaseNMaturityUpgrades(unittest.TestCase):
    def test_n1_active_sw_bridge_and_live_smoke_selftest(self):
        from sw_active_doc_bridge import read_active_solidworks_document, run_live_cad_smoke_selftest

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            asm = base / 'Line_Main.SLDASM'
            asm.write_bytes(b'ASM_HEADER_BYTES')
            sha0 = digest_file(asm)

            doc_info = read_active_solidworks_document(
                offline_fixture={
                    'connected': True,
                    'title': 'Line_Main.SLDASM',
                    'path': str(asm),
                    'doc_type': 'assembly',
                    'active_configuration': '默认',
                    'selected_components': ['SC40-100-1'],
                    'custom_properties': {'订单号': 'ORD-N1'},
                }
            )
            self.assertTrue(doc_info['connected'])
            self.assertEqual(doc_info['doc_type'], 'assembly')
            self.assertFalse(doc_info['production_approved'])

            diag = run_live_cad_smoke_selftest(
                asm,
                out_dir=base / 'diag_out',
                offline_fixture={'item_count': 4, 'planes': ['前视基准面', '上视基准面', '右视基准面'], 'mass_kg': 12.5},
            )
            self.assertTrue(diag['all_passed'])
            self.assertEqual(diag['passed_count'], 5)
            self.assertTrue(diag['source_unchanged'])
            self.assertEqual(digest_file(asm), sha0)
            self.assertTrue(Path(diag['report_path']).is_file())
            self.assertFalse(diag['production_approved'])

    def test_n2_command_palette_search_and_registry_integrity(self):
        from ui.command_palette import COMMAND_PALETTE_ENTRIES, filter_command_entries

        # 确认全部命令条目均无重复 ID，且关键业务入口均可被汉语及缩写搜出
        ids = [e['id'] for e in COMMAND_PALETTE_ENTRIES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 25)

        for q, expect_id in (
            ('压铆', 'pem_audit'),
            ('无法移动', 'std_part_mobilize'),
            ('柔性', 'flex_subassembly'),
            ('扳手', 'gdt_dfa_audit'),
            ('合订 pdf', 'bom_pdf_bundle'),
            ('脱敏', 'customer_envelope'),
            ('重命名 图号', 'batch_rename'),
            ('读sw', 'sync_active_sw'),
            ('订单档案', 'order_project_hub'),
        ):
            hits = filter_command_entries(q)
            self.assertTrue(hits, f'Query {q!r} returned no hits')
            self.assertEqual(hits[0]['id'], expect_id, f'Query {q!r} expected {expect_id}, got {hits[0]}')

    def test_n3_order_project_hub_persistence_crud(self):
        from order_project_hub import delete_order_project, list_order_projects, load_order_project, save_order_project

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp) / 'projects'
            saved = save_order_project(
                'ORD-2026-N3',
                {
                    'revision': 'R02',
                    'machine_pack': 'roller_conveyor · 无动力/动力滚筒输送线',
                    'editable_bom': [{'no': 1, 'name': '无动力滚筒', 'spec': 'Φ50-720', 'qty': 10, 'remark': '外购件'}],
                    'notes': '已完成气动与链条核算，明日核对 FAI',
                },
                projects_dir=pdir,
            )
            self.assertTrue(saved['saved'])
            self.assertFalse(saved['production_approved'])

            listed = list_order_projects(keyword='N3', projects_dir=pdir)
            self.assertEqual(listed['count'], 1)
            self.assertEqual(listed['projects'][0]['bom_count'], 1)

            loaded = load_order_project('ORD-2026-N3', projects_dir=pdir)
            self.assertEqual(loaded['project']['revision'], 'R02')
            self.assertEqual(len(loaded['project']['editable_bom']), 1)

            deleted = delete_order_project('ORD-2026-N3', projects_dir=pdir)
            self.assertTrue(deleted['deleted'])
            self.assertEqual(list_order_projects(projects_dir=pdir)['count'], 0)

    def test_n4_cad_thumbnail_embedded_png_and_step_metadata(self):
        from PIL import Image
        from cad_thumbnail_preview import extract_cad_thumbnail_and_info

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cache = base / 'thumb_cache'

            # 1) 含内嵌 PNG 流块的伪造 .SLDPRT（不依赖 SolidWorks 与 olefile 即可毫秒抽出真实图片）
            raw_img = Image.new('RGB', (120, 90), (20, 120, 90))
            buf = io.BytesIO()
            raw_img.save(buf, format='PNG')
            sldprt = base / 'Bracket_A.SLDPRT'
            sldprt.write_bytes(b'FAKE_SW_OLE_HEADER_BYTES' + buf.getvalue() + b'TRAILING_DATA')
            sha_prt = digest_file(sldprt)

            info_prt = extract_cad_thumbnail_and_info(sldprt, cache_dir=cache)
            self.assertEqual(info_prt['thumbnail_source'], 'embedded_png')
            self.assertTrue(Path(info_prt['thumbnail_png']).is_file())
            self.assertEqual(digest_file(sldprt), sha_prt)
            self.assertFalse(info_prt['production_approved'])

            # 2) 重型外购 STEP 几何复杂度分析（超过 5000 个曲面触发轻量化预警）
            heavy_step = base / 'Heavy_Motor.STEP'
            step_lines = [
                "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('Heavy Vendor Step'),'2;1');\n",
                "FILE_NAME('Heavy_Motor.STEP','2026-11-26',(''),(''),'AP214','','');\n",
                "ENDSEC;\nDATA;\n#1=PRODUCT('SEW_R37_MOTOR','','',(#2));\n#3=MANIFOLD_SOLID_BREP('Body',#4);\n",
            ]
            step_lines.append('#10=ADVANCED_FACE(\'\',(),#11,.T.);\n' * 5100)
            step_lines.append('ENDSEC;\nEND-ISO-10303-21;\n')
            heavy_step.write_text(''.join(step_lines), encoding='utf-8')
            sha_step = digest_file(heavy_step)

            info_step = extract_cad_thumbnail_and_info(heavy_step, cache_dir=cache)
            self.assertEqual(info_step['thumbnail_source'], 'step_card')
            self.assertEqual(info_step['metadata']['advanced_face_count'], 5100)
            self.assertTrue(info_step['metadata']['heavy_geometry_warning'])
            self.assertTrue(Path(info_step['thumbnail_png']).is_file())
            self.assertEqual(digest_file(heavy_step), sha_step)

    def test_n5_portable_bundle_builder_and_mcp_v012(self):
        from scripts.build_portable_bundle import build_portable_bundle
        from sw_mcp_server import MCPServer, TOOL_SPECS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dry = build_portable_bundle(ROOT, base / 'portable_dry.zip', dry_run=True)
            self.assertGreater(dry['file_count'], 50)
            self.assertFalse(dry['production_approved'])

            zip_path = base / 'portable_team.zip'
            built = build_portable_bundle(ROOT, zip_path, dry_run=False)
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path, 'r') as zf:
                names = set(zf.namelist())
                self.assertIn('solidworks-ai-v2/PORTABLE_INSTALL_README.md', names)
                self.assertIn('solidworks-ai-v2/skills/solidworks-nonstandard-delivery/SKILL.md', names)
                self.assertFalse(any('__pycache__' in n for n in names))

            # MCP v0.12.0 (58 tools)
            ws = base / 'ws'
            ws.mkdir()
            prt = ws / 'Demo.SLDPRT'
            prt.write_bytes(b'PART_HEADER')
            srv = MCPServer(allowed_roots=[ws])
            init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertEqual(init_r['result']['serverInfo']['version'], '0.12.0')
            list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            t_names = {t['name'] for t in list_r['result']['tools']}
            self.assertEqual(len(TOOL_SPECS), 58)
            self.assertTrue({
                'read_active_solidworks_doc',
                'manage_order_project_hub',
                'extract_cad_thumbnail_info',
                'run_live_cad_smoke_selftest',
            }.issubset(t_names))

            calls = (
                ('read_active_solidworks_doc', {'offline_fixture': {'connected': True, 'title': 'Demo.SLDPRT', 'path': str(prt), 'doc_type': 'part'}}),
                ('manage_order_project_hub', {'action': 'save', 'order_id': 'ORD-MCP-N', 'state': {'revision': 'R01'}, 'projects_dir': str(ws / 'proj')}),
                ('manage_order_project_hub', {'action': 'list', 'keyword': 'MCP', 'projects_dir': str(ws / 'proj')}),
                ('extract_cad_thumbnail_info', {'file_path': str(prt), 'cache_dir': str(ws / 'thumbs')}),
                ('run_live_cad_smoke_selftest', {'source_path': str(prt), 'out_dir': str(ws / 'diag'), 'offline_fixture': {'item_count': 1}}),
            )
            for idx, (tname, targs) in enumerate(calls, start=10):
                resp = srv.handle_message({'jsonrpc': '2.0', 'id': idx, 'method': 'tools/call', 'params': {'name': tname, 'arguments': targs}})
                self.assertFalse(resp['result']['isError'], resp)
                payload = json.loads(resp['result']['content'][0]['text'])
                self.assertFalse(payload['production_approved'])

            outside = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {'name': 'manage_order_project_hub', 'arguments': {'action': 'list', 'projects_dir': str(base / 'escape_proj')}},
            })
            self.assertTrue(outside['result']['isError'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_phase_n_ui_workbench_smoke(self):
        from PIL import Image
        from order_project_hub import save_order_project

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            prt = base / 'Shaft.SLDPRT'
            im = Image.new('RGB', (100, 80), (40, 90, 140))
            buf = io.BytesIO()
            im.save(buf, format='PNG')
            prt.write_bytes(b'SW_HEAD' + buf.getvalue())

            view = _create_test_workbench(self, base)

            # 1) Ctrl+K 全局命令面板打开与搜索
            pal = view.open_command_palette('压铆')
            self.addCleanup(lambda d=pal: d.destroy() if d.winfo_exists() else None)
            self.assertEqual(pal._shown_entries[0]['id'], 'pem_audit')
            pal.destroy()

            # 2) 一键接管 SolidWorks 当前激活文档并联动交付页
            sw_res = view.sync_active_solidworks_doc(
                offline_fixture={'connected': True, 'title': 'Shaft.SLDPRT', 'path': str(prt), 'doc_type': 'part', 'active_configuration': '默认'}
            )
            self.assertTrue(sw_res['connected'])
            self.assertEqual(view.active_page_key, 'delivery')

            # 3) 订单总档案快照保存与一键恢复
            proj_dir = base / 'ui_proj'
            dp = view.pages['delivery']
            dp.append_bom_rows([{'name': '深沟球轴承', 'spec': '6205-2RS', 'qty': 2, 'remark': '外购件'}])
            snap = view.capture_active_order_snapshot()
            save_order_project('ORD-RESTORE-01', snap, projects_dir=proj_dir)
            dp._editable_bom = []
            dp._render_bom_rows()
            view.restore_order_project('ORD-RESTORE-01', projects_dir=proj_dir)
            self.assertEqual(len(dp._editable_bom), 1)
            self.assertEqual(dp._editable_bom[0]['name'], '深沟球轴承')

            hub_dlg = view.open_order_project_hub_dialog(projects_dir=proj_dir)
            self.assertEqual(hub_dlg['count'], 1)

            # 4) 订单页 3D 缩略图速览弹窗
            op = view.switch_page('order')
            thumb_res = op.open_selected_3d_preview(file_path=prt, cache_dir=base / 'ui_thumbs')
            self.assertEqual(thumb_res['thumbnail_source'], 'embedded_png')


if __name__ == '__main__':
    unittest.main()
