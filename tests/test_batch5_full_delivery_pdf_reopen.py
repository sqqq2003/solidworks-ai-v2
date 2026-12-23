# -*- coding: utf-8 -*-
"""Batch 5 离线/CLI/MCP 验证：5 页合订本 PDF、全链路一键交付、实机钣金 BOM 重出保留与车间打包增强。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _make_offline_laser_fixture(base: Path) -> Path:
    fx_path = base / 'offline_laser_fixture.json'
    fx_data = {
        'configuration': '默认',
        'assembly_path': str(base / 'mock_asm.SLDASM'),
        'parts': [
            {
                'name': '两侧挡板',
                'is_sheet_metal': True,
                'thickness_mm': 4.0,
                'radius_mm': 1.0,
                'angle_degrees': 90.0,
                'flat_length_mm': 1000.0,
                'flat_width_mm': 139.0,
                'bend_count': 2,
                'unit_qty': 2,
                'material': 'Q235',
            },
            {
                'name': '支撑折弯板',
                'is_sheet_metal': True,
                'thickness_mm': 3.0,
                'radius_mm': 1.0,
                'angle_degrees': 90.0,
                'flat_length_mm': 240.0,
                'flat_width_mm': 95.0,
                'bend_count': 1,
                'unit_qty': 4,
                'material': '碳钢板',
            },
            {
                'name': '720琨管',
                'is_sheet_metal': False,
                'unit_qty': 10,
                'material': '镀锌管',
                'bounds_sorted_mm': [50.0, 50.0, 790.0],
            },
        ],
    }
    fx_path.write_text(json.dumps(fx_data, ensure_ascii=False, indent=2), encoding='utf-8')
    return fx_path


class Batch5FullDeliveryPdfReopenTests(unittest.TestCase):
    def test_five_sheets_pdf_booklet_and_workshop_enrichment(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets
        from workshop_delivery import build_workshop_package
        from workshop_manifest import collect_workshop_manifest
        from ui.pages.drawing_delivery_page import scan_workshop_source

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            laser_dir = tp / 'laser'
            (laser_dir / '4T').mkdir(parents=True)
            ref4 = laser_dir / '4T' / '4T-侧板-x2-折弯参考.dxf'
            cut4 = laser_dir / '4T' / '4T-侧板-x2.dxf'
            for fp in (cut4, ref4):
                doc = ezdxf.new('R2007')
                doc.units = 4
                doc.linetypes.add('HIDDEN', pattern=[20.0, 10.0, -5.0])
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (800, 0), (800, 140), (0, 140)], close=True)
                if fp == ref4:
                    msp.add_line((0, 45), (800, 45), dxfattribs={'linetype': 'HIDDEN'})
                doc.saveas(str(fp))
            lm_p = laser_dir / 'laser_export_manifest.json'
            lm_p.write_text(json.dumps({
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'order': 'ORD-B5',
                'revision': 'R01',
                'sheet_parts': [{
                    'name': '侧板', 'thickness_mm': 4.0, 'thickness_tag': '4T',
                    'flat_length_mm': 800.0, 'flat_width_mm': 140.0, 'bend_count': 1,
                    'unit_qty': 2, 'total_qty': 2, 'material': 'Q235',
                    'dxf_path': str(cut4),
                    'dxf_relpath': '4T/4T-侧板-x2.dxf',
                    'bend_reference_relpath': '4T/4T-侧板-x2-折弯参考.dxf',
                }],
            }, ensure_ascii=False), encoding='utf-8')

            five_dir = tp / 'five_pack'
            res = generate_five_sheets(
                five_dir,
                template_dir=tpl_dir,
                machine_name='1.0米B5合订本线',
                order='ORD-B5',
                revision='R01',
                offline=True,
                render_preview=True,
                laser_manifest=lm_p,
            )
            self.assertFalse(res['production_approved'])
            self.assertFalse(res['banjin_geometry_from_template'])
            self.assertEqual(Path(res['banjin_live_info']['laser_manifest_path']).resolve(), lm_p.resolve())

            pdf_bk = res.get('pdf_booklet')
            self.assertIsNotNone(pdf_bk)
            pdf_p = Path(pdf_bk['path'])
            self.assertTrue(pdf_p.is_file())
            self.assertEqual(pdf_bk['page_count'], 5)
            self.assertTrue(pdf_p.read_bytes().startswith(b'%PDF-'))

            scanned = scan_workshop_source(five_dir)
            self.assertIn('合订本PDF', scanned['summary_lines'][0])
            w_man = collect_workshop_manifest(
                scanned['source_root'],
                order='ORD-B5',
                revision='R01',
                reports=scanned['reports'],
                cut_lists=scanned['cut_lists'],
            )
            issue_codes = [str(it.get('code') or '') for it in w_man['issues']]
            self.assertTrue(any('钣金图已采用实机展开几何' in c for c in issue_codes), issue_codes)

            pkg_dir = tp / 'pkg_out'
            pkg = build_workshop_package(w_man, scanned['source_root'], pkg_dir)
            self.assertEqual(pkg['counts']['files'], 6)
            notes_txt = (pkg_dir / '车间交付说明.txt').read_text(encoding='utf-8-sig')
            self.assertIn('工序目录归档汇总', notes_txt)
            self.assertIn('05-总装', notes_txt)

    def test_full_delivery_pipeline_cli_and_mcp_roundtrip(self) -> None:
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline, run_isolated_sw_call
        from sw_mcp_server import MCPServer
        from workshop_manifest import collect_workshop_manifest

        doc_iso = run_isolated_sw_call('project_workbench', 'doctor', {})
        self.assertTrue(doc_iso.get('ezdxf_available'), doc_iso)
        self.assertTrue(doc_iso.get('tkinter_available'), doc_iso)
        self.assertTrue(doc_iso.get('pillow_available'), doc_iso)
        self.assertTrue(doc_iso.get('matplotlib_available'), doc_iso)
        if doc_iso.get('openpyxl_available'):
            self.assertTrue(doc_iso.get('single_python_unified'), doc_iso)

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            fx_path = _make_offline_laser_fixture(tp)

            # 1) Direct Python API run
            out_api = tp / 'full_api'
            rep = run_full_delivery_pipeline(
                out_api,
                template_dir=tpl_dir,
                machine_name='1.0米全链路测试线',
                thickness_mm=4.0,
                order='ORD-FULL-01',
                revision='R02',
                sets_qty=3,
                offline=True,
                offline_laser_fixture=fx_path,
                render_preview=True,
            )
            self.assertFalse(rep['production_approved'])
            self.assertTrue(rep['passed_deterministic'], rep)
            self.assertEqual(rep['status'], 'review_required')
            self.assertFalse(rep['stages']['five_sheets']['banjin_geometry_from_template'])
            self.assertEqual(rep['stages']['laser_export']['sheet_parts_count'], 2)
            xl_stage = rep['stages']['excel_summary']
            xl_path = Path(xl_stage['path'])
            if xl_stage.get('format') == 'xlsx':
                self.assertTrue(xl_path.is_file())
            else:
                self.assertEqual(xl_stage.get('format'), 'csv_fallback')
                self.assertTrue(xl_path.is_dir())
                self.assertEqual(len(list(xl_path.glob('*.csv'))), 4)
            self.assertTrue((out_api / 'full_delivery_manifest.json').is_file())
            self.assertTrue((out_api / '04_视觉与几何自检' / 'full_visual_review.json').is_file())

            pkg_out = Path(rep['stages']['workshop_package']['report_directory'])
            pkg_json = json.loads((pkg_out / '车间交付清单.json').read_text(encoding='utf-8'))
            if xl_stage.get('format') == 'xlsx':
                self.assertTrue(any(it.get('role') == 'bom' and str(it.get('path', '')).endswith('.xlsx') for it in pkg_json['items']))
            else:
                bom_stems = {Path(it['path']).stem for it in pkg_json['items'] if it.get('role') == 'bom'}
                self.assertTrue({'01-总BOM明细', '02-钣金激光下料', '03-型材方管下料', '04-外购标准件采购'} <= bom_stems, bom_stems)
            # Laser items must have material populated rather than missing material
            sheet_items = [it for it in pkg_json['items'] if it.get('category') == 'sheet' and it.get('part_id') == '两侧挡板']
            self.assertTrue(sheet_items and sheet_items[0].get('material') == 'Q235', sheet_items)
            missing_for_baffle = [it for it in pkg_json['issues'] if it.get('part_id') == '两侧挡板']
            self.assertFalse(any(it.get('missing') == 'material' for it in missing_for_baffle), missing_for_baffle)

            # Verify re-scanning out_api excludes 05_车间交付包 internal copies
            from ui.pages.drawing_delivery_page import scan_workshop_source
            rescanned = scan_workshop_source(out_api)
            rescan_man = collect_workshop_manifest(
                rescanned['source_root'],
                order='ORD-FULL-01',
                revision='R02',
                reports=rescanned['reports'],
                cut_lists=rescanned['cut_lists'],
            )
            self.assertEqual(len(rescan_man['items']), pkg_json['counts']['files'])

            # 2) CLI work/project.py full-delivery
            out_cli = tp / 'full_cli'
            proc = subprocess.run(
                [
                    sys.executable, '-X', 'utf8', str(ROOT / 'work' / 'project.py'),
                    'full-delivery',
                    '--out', str(out_cli),
                    '--template-dir', str(tpl_dir),
                    '--machine-name', 'CLI全链路线',
                    '--order', 'ORD-CLI',
                    '--revision', 'R01',
                    '--sets', '2',
                    '--offline',
                    '--offline-laser-fixture', str(fx_path),
                    '--no-preview',
                ],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding='utf-8',
            )
            self.assertEqual(proc.returncode, 3, (proc.stdout, proc.stderr))
            cli_payload = json.loads(proc.stdout)
            self.assertTrue(cli_payload['passed_deterministic'])
            self.assertFalse(cli_payload['production_approved'])

            # 3) MCP run_full_delivery tool
            srv = MCPServer()
            out_mcp = tp / 'full_mcp'
            mcp_res = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {
                    'name': 'run_full_delivery',
                    'arguments': {
                        'out_dir': str(out_mcp),
                        'template_dir': str(tpl_dir),
                        'machine_name': 'MCP全链路线',
                        'order': 'ORD-MCP',
                        'revision': 'R01',
                        'offline': True,
                        'offline_laser_fixture': str(fx_path),
                        'render_preview': False,
                    },
                },
            })
            self.assertFalse(mcp_res['result']['isError'], mcp_res)
            mcp_data = json.loads(mcp_res['result']['content'][0]['text'])
            self.assertTrue(mcp_data['passed_deterministic'])
            self.assertFalse(mcp_data['production_approved'])


if __name__ == '__main__':
    unittest.main()
