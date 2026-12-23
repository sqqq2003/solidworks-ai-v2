# -*- coding: utf-8 -*-
"""Batch 4 离线与 Stdio 子进程实测：确定性视觉自检、MCP Server、Skill/文档与单环境统一诊断。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ezdxf
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class Batch4McpVisualDoctorTests(unittest.TestCase):
    def test_audit_preview_png_detects_blank_small_clipping_and_missing_red(self) -> None:
        from drawing_visual_review import audit_preview_png

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)

            # 1) Valid dark CAD PNG with white outline + red bend line + clean margin
            good_p = p / 'good.png'
            img = Image.new('RGB', (800, 500), (33, 40, 48))
            draw = ImageDraw.Draw(img)
            draw.rectangle([100, 100, 700, 400], outline=(255, 255, 255), width=2)
            draw.line([(120, 200), (680, 200)], fill=(255, 0, 0), width=2)
            img.save(good_p)
            r_good = audit_preview_png(good_p, require_red_bend_pixels=True)
            self.assertTrue(r_good['passed'], r_good)
            self.assertGreater(r_good['red_pixel_count'], 50)

            # 2) Blank PNG -> blank_or_nearly_empty + missing_visible_red_bend_lines
            blank_p = p / 'blank.png'
            Image.new('RGB', (800, 500), (33, 40, 48)).save(blank_p)
            r_blank = audit_preview_png(blank_p, require_red_bend_pixels=True)
            self.assertFalse(r_blank['passed'])
            self.assertIn('blank_or_nearly_empty', r_blank['issues'])
            self.assertIn('missing_visible_red_bend_lines', r_blank['issues'])

            # 3) Too small PNG -> resolution_too_small
            small_p = p / 'small.png'
            s_img = Image.new('RGB', (320, 200), (33, 40, 48))
            ImageDraw.Draw(s_img).rectangle([40, 40, 280, 160], outline=(255, 255, 255), width=2)
            s_img.save(small_p)
            r_small = audit_preview_png(small_p)
            self.assertFalse(r_small['passed'])
            self.assertIn('resolution_too_small', r_small['issues'])

            # 4) Clipped PNG hitting outer 2px border -> possible_edge_clipping
            clip_p = p / 'clipped.png'
            c_img = Image.new('RGB', (800, 500), (33, 40, 48))
            c_draw = ImageDraw.Draw(c_img)
            c_draw.rectangle([0, 0, 799, 499], outline=(255, 255, 255), width=3)
            c_img.save(clip_p)
            r_clip = audit_preview_png(clip_p)
            self.assertFalse(r_clip['passed'])
            self.assertIn('possible_edge_clipping', r_clip['issues'])

            # 5) Narrow strip DXF preview (e.g. 2080x289) should NOT trigger resolution_too_small
            narrow_p = p / 'narrow.png'
            n_img = Image.new('RGB', (2080, 289), (33, 40, 48))
            ImageDraw.Draw(n_img).rectangle([100, 40, 1980, 249], outline=(255, 255, 255), width=2)
            n_img.save(narrow_p)
            r_narrow = audit_preview_png(narrow_p)
            self.assertTrue(r_narrow['passed'], r_narrow)
            self.assertNotIn('resolution_too_small', r_narrow['issues'])

    def test_audit_five_sheets_visual_on_live_banjin_pack(self) -> None:
        from drawing_visual_review import audit_five_sheets_visual
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            l_dir = tp / 'laser'
            (l_dir / '4T').mkdir(parents=True)
            ref4 = l_dir / '4T' / '4T-侧板-x2-折弯参考.dxf'
            cut4 = l_dir / '4T' / '4T-侧板-x2.dxf'
            for fp in (cut4, ref4):
                doc = ezdxf.new('R2007')
                doc.units = 4
                doc.linetypes.add('HIDDEN', pattern=[20.0, 10.0, -5.0])
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (800, 0), (800, 140), (0, 140)], close=True)
                if fp == ref4:
                    msp.add_line((0, 50), (800, 50), dxfattribs={'linetype': 'HIDDEN'})
                doc.saveas(str(fp))
            lm_p = l_dir / 'laser_export_manifest.json'
            lm_p.write_text(json.dumps({
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'sheet_parts': [{
                    'name': '侧板', 'thickness_mm': 4.0, 'thickness_tag': '4T',
                    'flat_length_mm': 800.0, 'flat_width_mm': 140.0, 'bend_count': 1,
                    'unit_qty': 2, 'dxf_path': str(cut4),
                    'dxf_relpath': '4T/4T-侧板-x2.dxf',
                    'bend_reference_relpath': '4T/4T-侧板-x2-折弯参考.dxf',
                }],
            }, ensure_ascii=False), encoding='utf-8')

            out_dir = tp / 'five_pack'
            generate_five_sheets(
                out_dir,
                template_dir=tpl_dir,
                machine_name='1.0米视觉自检测试线',
                order='ORD-VIS',
                revision='R01',
                offline=True,
                render_preview=True,
                laser_manifest=lm_p,
            )
            rep = audit_five_sheets_visual(out_dir)
            self.assertFalse(rep['production_approved'])
            self.assertTrue(rep['passed_deterministic'], rep)
            self.assertEqual(rep['vlm_review']['status'], 'skipped_no_vision_endpoint')
            self.assertTrue((out_dir / 'visual_review_report.json').is_file())

    def test_mcp_server_inprocess_and_subprocess_stdio_pipe(self) -> None:
        from five_sheet_drawing import detect_default_template_dir
        from sw_mcp_server import MCPServer

        # In-process protocol coverage
        srv = MCPServer()
        init_res = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}})
        self.assertEqual(init_res['result']['serverInfo']['name'], 'solidworks-ai-v2')
        self.assertIsNone(srv.handle_message({'jsonrpc': '2.0', 'method': 'notifications/initialized'}))
        self.assertEqual(srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'ping'})['result'], {})

        tlist = srv.handle_message({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/list'})['result']['tools']
        tool_names = {t['name'] for t in tlist}
        core_tools = {
            'sw_doctor', 'craft_get_config', 'generate_five_sheets', 'export_assembly_laser_dxfs',
            'export_excel_summary', 'batch_custom_properties', 'audit_drawing_visual',
            'build_workshop_package', 'run_full_delivery',
        }
        self.assertTrue(core_tools.issubset(tool_names), tool_names - core_tools)

        # Unknown tool -> isError=True, server stays healthy
        err_call = srv.handle_message({'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'no_such_tool', 'arguments': {}}})
        self.assertTrue(err_call['result']['isError'])

        # Real subprocess stdio pipe end-to-end test
        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            five_out = tp / 'mcp_five_out'
            xl_out = tp / 'mcp_xl.xlsx'
            pkg_out = tp / 'mcp_pkg'
            props_src = tp / 'part1.SLDPRT'
            props_src.write_bytes(b'MOCK-PART-BYTES')
            props_out = tp / 'mcp_props_out'

            requests: list[dict] = [
                {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2024-11-05'}},
                {'jsonrpc': '2.0', 'method': 'notifications/initialized'},
                {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': 'sw_doctor', 'arguments': {}}},
                {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'craft_get_config', 'arguments': {'thickness_mm': 3}}},
                {'jsonrpc': '2.0', 'id': 4, 'method': 'resources/list'},
                {'jsonrpc': '2.0', 'id': 5, 'method': 'resources/read', 'params': {'uri': 'solidworks://craft-config'}},
                {'jsonrpc': '2.0', 'id': 6, 'method': 'resources/read', 'params': {'uri': 'solidworks://capabilities'}},
                {'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call', 'params': {
                    'name': 'batch_custom_properties',
                    'arguments': {
                        'mode': 'write',
                        'sources': [str(props_src)],
                        'out_dir': str(props_out),
                        'properties': {'订单号': 'MCP-01'},
                        'offline_fixture': {'mass_by_name': {'part1': 1.25}},
                    },
                }},
            ]
            if detect_default_template_dir() is not None:
                requests.extend([
                    {'jsonrpc': '2.0', 'id': 8, 'method': 'tools/call', 'params': {
                        'name': 'generate_five_sheets',
                        'arguments': {
                            'out_dir': str(five_out),
                            'machine_name': '1.0米MCP测试线',
                            'order': 'MCP-ORD',
                            'revision': 'R01',
                            'offline': True,
                            'render_preview': True,
                        },
                    }},
                    {'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call', 'params': {
                        'name': 'export_excel_summary',
                        'arguments': {
                            'output_path': str(xl_out),
                            'five_sheets_manifest': str(five_out / 'five_sheets_manifest.json'),
                            'sets_qty': 2,
                        },
                    }},
                    {'jsonrpc': '2.0', 'id': 10, 'method': 'tools/call', 'params': {
                        'name': 'audit_drawing_visual',
                        'arguments': {'pack_dir': str(five_out), 'kind': 'five_sheets'},
                    }},
                    {'jsonrpc': '2.0', 'id': 11, 'method': 'tools/call', 'params': {
                        'name': 'build_workshop_package',
                        'arguments': {
                            'source_root': str(five_out),
                            'order': 'MCP-ORD',
                            'revision': 'R01',
                            'destination': str(pkg_out),
                        },
                    }},
                ])

            stdin_blob = ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in requests)
            proc = subprocess.Popen(
                [sys.executable, '-X', 'utf8', str(ROOT / 'work' / 'project.py'), 'mcp-server'],
                cwd=ROOT,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding='utf-8',
            )
            stdout_data, stderr_data = proc.communicate(stdin_blob, timeout=120)
            self.assertEqual(proc.returncode, 0, stderr_data)
            lines = [ln for ln in stdout_data.splitlines() if ln.strip()]
            expected_resp = sum(1 for r in requests if 'id' in r)
            self.assertEqual(len(lines), expected_resp, (stdout_data, stderr_data))
            by_id = {json.loads(ln)['id']: json.loads(ln) for ln in lines}

            doc_payload = json.loads(by_id[2]['result']['content'][0]['text'])
            self.assertFalse(doc_payload['production_approved'])
            craft_payload = json.loads(by_id[3]['result']['content'][0]['text'])
            self.assertAlmostEqual(craft_payload['bend_rule_match']['deduction_mm'], 5.0)
            self.assertEqual(len(by_id[4]['result']['resources']), 2)
            self.assertFalse(json.loads(by_id[7]['result']['content'][0]['text'])['production_approved'])

            if detect_default_template_dir() is not None:
                self.assertTrue(json.loads(by_id[10]['result']['content'][0]['text'])['passed_deterministic'])
                self.assertFalse(json.loads(by_id[11]['result']['content'][0]['text'])['production_approved'])
                self.assertEqual(json.loads(by_id[11]['result']['content'][0]['text'])['counts']['files'], 6)

    def test_doctor_unified_fields_skill_frontmatter_and_mcp_docs(self) -> None:
        from project_workbench import doctor, capabilities

        doc = doctor()
        for key in ('pillow_available', 'matplotlib_available', 'openpyxl_available', 'single_python_unified'):
            self.assertIn(key, doc)

        mod_ids = {m['id'] for m in capabilities()['modules']}
        self.assertTrue({'five_sheet_drawing', 'assembly_laser_export', 'excel_summary_export',
                         'batch_custom_properties', 'drawing_visual_review', 'sw_mcp_server'} <= mod_ids)

        skill_md = (ROOT / 'skills' / 'solidworks-ai' / 'SKILL.md').read_text(encoding='utf-8')
        self.assertTrue(skill_md.startswith('---\nname: solidworks-ai\ndescription:'))
        mcp_doc = (ROOT / 'docs' / 'MCP_SETUP.md').read_text(encoding='utf-8')
        self.assertIn('"mcpServers"', mcp_doc)
        self.assertIn('mcp-server', mcp_doc)


if __name__ == '__main__':
    unittest.main()
