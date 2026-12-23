# -*- coding: utf-8 -*-
"""Phase M 端到端测试：装配树批量重命名、外购历史价库与报价联动、FAI气泡质检单、SKILL.md+GD&T/DFA审查、BOM序PDF合订与客户脱敏STEP + MCP v0.11.0。"""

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


class TestPhaseMFeatures(unittest.TestCase):
    def test_m1_assembly_batch_rename_plan_and_isolated_execute(self):
        from assembly_batch_rename import execute_assembly_batch_rename, plan_assembly_batch_rename

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src = base / 'messy_order'
            src.mkdir()
            (src / '滚筒输送总装.SLDASM').write_bytes(b'ASM_DATA')
            (src / '侧板-副本 (2).SLDPRT').write_bytes(b'PART1')
            (src / '侧板-副本 (2).SLDDRW').write_bytes(b'DRW1')
            (src / '支架_copy.SLDPRT').write_bytes(b'PART2')
            (src / 'GB5783-M8x25六角螺栓.SLDPRT').write_bytes(b'BOLT')
            (src / '~$滚筒输送总装.SLDASM').write_bytes(b'TEMP_LOCK')

            sha_map = {p.name: digest_file(p) for p in src.iterdir() if p.is_file()}

            plan = plan_assembly_batch_rename(src, order_prefix='QL2608', group_code='02')
            self.assertEqual(plan['total_files'], 5)
            self.assertEqual(plan['keep_count'], 1)
            self.assertEqual(plan['paired_drawing_count'], 1)
            self.assertTrue(plan['source_unchanged'])
            self.assertFalse(plan['production_approved'])

            by_old = {it['old_name']: it for it in plan['items']}
            self.assertEqual(by_old['GB5783-M8x25六角螺栓.SLDPRT']['action'], 'keep')
            self.assertEqual(by_old['侧板-副本 (2).SLDPRT']['new_name'], 'QL2608-02-01_侧板.SLDPRT')
            self.assertEqual(by_old['侧板-副本 (2).SLDDRW']['new_name'], 'QL2608-02-01_侧板.SLDDRW')
            self.assertEqual(by_old['支架_copy.SLDPRT']['new_name'], 'QL2608-02-02_支架.SLDPRT')

            # 严禁输出到源目录
            with self.assertRaises(ValueError):
                execute_assembly_batch_rename(src, src, order_prefix='QL2608', group_code='02')

            out_dir = base / 'clean_copy'
            rep = execute_assembly_batch_rename(src, out_dir, order_prefix='QL2608', group_code='02')
            self.assertTrue(rep['source_unchanged'])
            self.assertFalse(rep['production_approved'])
            self.assertTrue((out_dir / 'QL2608-02-01_侧板.SLDPRT').is_file())
            self.assertTrue((out_dir / 'QL2608-02-01_侧板.SLDDRW').is_file())
            self.assertTrue((out_dir / 'GB5783-M8x25六角螺栓.SLDPRT').is_file())
            for name, old_sha in sha_map.items():
                self.assertEqual(digest_file(src / name), old_sha)

    def test_m2_purchased_price_catalog_and_quote_rollup_integration(self):
        from machine_quote_rollup import rollup_machine_quote
        from purchased_price_catalog import (
            delete_price_catalog_item,
            list_price_catalog,
            match_purchased_item_price,
            upsert_price_catalog_item,
        )

        with tempfile.TemporaryDirectory() as tmp:
            cat_file = Path(tmp) / 'prices.json'
            r1 = upsert_price_catalog_item(
                '伺服电机',
                1680.0,
                spec='750W',
                brand='台达',
                supplier='苏州工控代理',
                sku='ECMA-C20807',
                catalog_file=cat_file,
            )
            upsert_price_catalog_item(
                '带座轴承 UCP205',
                28.5,
                spec='Φ25',
                quoted_date='2024-01-01',
                catalog_file=cat_file,
            )
            cat_list = list_price_catalog(catalog_file=cat_file, expiry_days=180)
            self.assertEqual(cat_list['count'], 2)
            self.assertEqual(cat_list['stale_count'], 1)

            m = match_purchased_item_price('伺服电机', '750W', catalog_file=cat_file)
            self.assertTrue(m['matched'])
            self.assertEqual(m['unit_price_rmb'], 1680.0)
            self.assertFalse(m['is_stale'])

            five_m = {
                'order': 'ORD-PCAT',
                'revision': 'R01',
                'sheets': [],
                'bom': [
                    {'no': 1, 'name': '伺服电机', 'spec': '750W', 'qty': 1, 'remark': '外购件'},
                    {'no': 2, 'name': '带座轴承 UCP205', 'spec': 'Φ25', 'qty': 4, 'remark': '外购件'},
                    {'no': 3, 'name': '未知定制传感器', 'spec': 'NPN', 'qty': 2, 'remark': '外购件'},
                ],
            }

            # 保持旧接口默认行为不变：未启用 use_price_catalog 时全部未报价
            q_legacy = rollup_machine_quote(five_sheets_manifest=five_m, sets_qty=1)
            self.assertEqual(q_legacy['purchased_parts']['unpriced_count'], 3)

            # 启用历史价库 + 手工覆盖价优先
            q_cat = rollup_machine_quote(
                five_sheets_manifest=five_m,
                sets_qty=1,
                purchased_unit_prices={'伺服电机': 1590.0},
                use_price_catalog=True,
                catalog_file=cat_file,
            )
            self.assertEqual(q_cat['purchased_parts']['priced_count'], 2)
            self.assertEqual(q_cat['purchased_parts']['unpriced_count'], 1)
            self.assertEqual(q_cat['purchased_parts']['catalog_matched_count'], 1)
            self.assertEqual(q_cat['purchased_parts']['stale_price_count'], 1)
            # 1590*1 + 28.5*4 = 1704.0
            self.assertAlmostEqual(q_cat['totals']['purchased_cost_rmb'], 1704.0, places=2)
            self.assertFalse(q_cat['production_approved'])

            del_r = delete_price_catalog_item(r1['entry']['id'], catalog_file=cat_file)
            self.assertEqual(del_r['removed_count'], 1)

    def test_m3_drawing_fai_balloon_png_and_excel(self):
        import ezdxf
        from drawing_fai_balloon import generate_drawing_fai_package, parse_tolerance_callout

        iso_p = parse_tolerance_callout('Φ25 H7', nominal=25.0)
        self.assertEqual(iso_p['tolerance_source'], 'ISO_H7')
        self.assertAlmostEqual(iso_p['max_limit_mm'], 25.021, places=3)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dxf_p = base / 'shaft_dwg.dxf'
            doc = ezdxf.new('R2010')
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (120, 0), (120, 30), (0, 30)], close=True)
            msp.add_linear_dim(base=(60, 42), p1=(0, 30), p2=(120, 30), text='120 ±0.05').render()
            msp.add_text('Φ25 H7', dxfattribs={'insert': (15, 15), 'height': 3.5})
            msp.add_text('2×M8-6H', dxfattribs={'insert': (95, 15), 'height': 3.5})
            doc.saveas(str(dxf_p))
            sha0 = digest_file(dxf_p)

            fai_out = base / 'fai_pkg'
            rep = generate_drawing_fai_package(dxf_p, fai_out, part_name='主传动轴', dwg_no='QL-01-01')
            self.assertTrue(rep['source_unchanged'])
            self.assertEqual(digest_file(dxf_p), sha0)
            self.assertGreaterEqual(rep['characteristic_count'], 3)
            self.assertTrue(Path(rep['balloon_png_path']).is_file())
            self.assertGreater(Path(rep['balloon_png_path']).stat().st_size, 1000)
            self.assertTrue(Path(rep['fai_table_path']).is_file())
            self.assertFalse(rep['production_approved'])

    def test_m4_skill_md_and_gdt_dfa_auditor(self):
        import ezdxf
        from gdt_dfa_audit import audit_dfa_wrench_clearance, audit_drawing_gdt_consistency

        skill_md = ROOT / 'skills' / 'solidworks-nonstandard-delivery' / 'SKILL.md'
        self.assertTrue(skill_md.is_file())
        sk_txt = skill_md.read_text(encoding='utf-8')
        self.assertIn('name: solidworks-nonstandard-delivery', sk_txt)
        self.assertIn('production_approved == False', sk_txt)

        # 1) GD&T：缺少未定义基准 D + 垂直度 0.2 > 尺寸公差带 0.1 + 精密配合 H7 配粗糙度 Ra6.3
        gdt_bad = audit_drawing_gdt_consistency({
            'datums': ['A'],
            'dimensions': [{'name': '轴承台阶厚', 'tol_band_mm': 0.10, 'fit_zone': 'H7'}],
            'gdt_frames': [
                {'symbol': '⊥', 'tolerance_mm': 0.20, 'datum': 'D', 'related_dim_band_mm': 0.10},
                {'symbol': '∥', 'tolerance_mm': 0.03, 'datum': ''},
            ],
            'roughness': ['Ra6.3'],
        })
        self.assertFalse(gdt_bad['passed'])
        codes = {f['code'] for f in gdt_bad['findings']}
        self.assertIn('undefined_datum_letter', codes)
        self.assertIn('missing_datum_reference', codes)
        self.assertIn('gdt_looser_than_size_tol', codes)
        self.assertIn('roughness_mismatch_fit', codes)
        self.assertFalse(gdt_bad['production_approved'])

        # Read-only DXF 检查
        with tempfile.TemporaryDirectory() as tmp:
            dxf_p = Path(tmp) / 'gdt.dxf'
            doc = ezdxf.new('R2010')
            msp = doc.modelspace()
            msp.add_text('基准 A', dxfattribs={'insert': (10, 10), 'height': 3})
            msp.add_text('⊥ 0.02 A', dxfattribs={'insert': (20, 20), 'height': 3})
            doc.saveas(str(dxf_p))
            sha0 = digest_file(dxf_p)
            gdt_ok = audit_drawing_gdt_consistency(dxf_p)
            self.assertTrue(gdt_ok['passed'])
            self.assertEqual(digest_file(dxf_p), sha0)

        # 2) DFA 扳手/套筒安装空间：M10 内六角距边仅 7mm 且上方净空仅 25mm -> 径向撞墙 + 轴向拔不出
        dfa_bad = audit_dfa_wrench_clearance([
            {'name': '方管侧壁顶丝', 'thread': 'M10', 'bolt_type': 'socket_head', 'bolt_length_mm': 30.0, 'distance_to_wall_mm': 7.0, 'axial_clearance_mm': 25.0},
            {'name': '敞开面固定螺钉', 'thread': 'M8', 'bolt_type': 'socket_head', 'bolt_length_mm': 20.0, 'distance_to_wall_mm': 18.0, 'axial_clearance_mm': 60.0},
        ])
        self.assertFalse(dfa_bad['passed'])
        dfa_codes = {f['code'] for f in dfa_bad['findings']}
        self.assertTrue('washer_wall_interference' in dfa_codes or 'radial_wrench_clash' in dfa_codes)
        self.assertIn('axial_extraction_blocked', dfa_codes)
        self.assertFalse(dfa_bad['production_approved'])

    def test_m5_bom_pdf_bundle_customer_envelope_and_mcp_v011(self):
        from pypdf import PdfReader, PdfWriter
        from drawing_bundle_and_defeature import bundle_drawings_by_bom_order, export_customer_envelope_step
        from sw_mcp_server import MCPServer, TOOL_SPECS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ws = base / 'workspace'
            ws.mkdir()

            # 构造 2 张不同图幅 PDF（A3 与 A4）并按 BOM 顺序逆序命名以测试排序能力
            pdf_dir = ws / 'pdfs'
            pdf_dir.mkdir()
            for fname, w_pt, h_pt in (('ZZ-02_侧板.pdf', 1190.55, 841.89), ('AA-01_主轴.pdf', 841.89, 595.28)):
                pw = PdfWriter()
                pw.add_blank_page(width=w_pt, height=h_pt)
                with (pdf_dir / fname).open('wb') as fp:
                    pw.write(fp)

            sha_a4 = digest_file(pdf_dir / 'AA-01_主轴.pdf')
            bom_rows = [
                {'no': 1, 'dwg_no': 'AA-01', 'name': '主轴'},
                {'no': 2, 'dwg_no': 'ZZ-02', 'name': '侧板'},
            ]
            bundle_res = bundle_drawings_by_bom_order(pdf_dir, ws / 'bundle_out', bom_rows=bom_rows, order='ORD-M5', revision='R01')
            self.assertEqual(bundle_res['total_drawings'], 2)
            self.assertEqual(bundle_res['total_pages'], 2)
            self.assertEqual([it['stem'] for it in bundle_res['items']], ['AA-01_主轴', 'ZZ-02_侧板'])
            self.assertEqual(bundle_res['sheet_size_counts'], {'A4': 1, 'A3': 1})
            self.assertTrue(Path(bundle_res['merged_pdf_path']).is_file())
            self.assertEqual(len(PdfReader(bundle_res['merged_pdf_path']).pages), 2)
            self.assertEqual(digest_file(pdf_dir / 'AA-01_主轴.pdf'), sha_a4)
            self.assertFalse(bundle_res['production_approved'])

            # 客户脱敏外廓 STEP
            asm_f = ws / 'Main_Line.SLDASM'
            asm_f.write_bytes(b'ASM_SRC')
            sha_asm = digest_file(asm_f)
            env_fx = {
                'name': '滚筒输送线',
                'overall_envelope_mm': [2000, 800, 750],
                'components': [
                    {'name': '主框架焊件', 'is_outer_envelope': True, 'properties': {'材质': 'Q235B', '采购价': '980', '供应商': '某某厂'}},
                    {'name': '内部偏心凸轮机构', 'is_internal': True, 'is_outer_envelope': False},
                    {'name': 'GB5783-M8x20螺栓', 'is_outer_envelope': True},
                ],
            }
            env_res = export_customer_envelope_step(asm_f, ws / 'env_out', offline_fixture=env_fx)
            self.assertEqual(env_res['kept_count'], 1)
            self.assertEqual(env_res['stripped_count'], 2)
            self.assertEqual(env_res['stripped_sensitive_props_count'], 2)
            self.assertTrue(Path(env_res['step_path']).is_file())
            self.assertEqual(digest_file(asm_f), sha_asm)
            self.assertFalse(env_res['production_approved'])

            # MCP v0.11.0 (54 tools)
            import ezdxf

            dxf_p = ws / 'fai_test.dxf'
            d_doc = ezdxf.new('R2010')
            d_doc.modelspace().add_lwpolyline([(0, 0), (50, 0), (50, 50), (0, 50)], close=True)
            d_doc.modelspace().add_text('Φ20 ±0.02', dxfattribs={'insert': (10, 20), 'height': 3})
            d_doc.saveas(str(dxf_p))

            ren_src = ws / 'ren_src'
            ren_src.mkdir()
            (ren_src / '支撑块-副本.SLDPRT').write_bytes(b'PART')

            cat_file = ws / 'cat.json'
            srv = MCPServer(allowed_roots=[ws])
            init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertIn(init_r['result']['serverInfo']['version'], {'0.11.0', '0.12.0'})
            list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            names = {t['name'] for t in list_r['result']['tools']}
            self.assertGreaterEqual(len(TOOL_SPECS), 54)
            m_tools = {
                'batch_rename_assembly_tree',
                'manage_purchased_price_catalog',
                'generate_drawing_fai_balloon',
                'audit_gdt_and_dfa_clearance',
                'bundle_drawings_by_bom_pdf',
                'export_customer_envelope_step',
            }
            self.assertTrue(m_tools.issubset(names))

            calls = (
                ('batch_rename_assembly_tree', {'action': 'execute', 'source_dir': str(ren_src), 'out_dir': str(ws / 'ren_out'), 'order_prefix': 'QL01'}),
                ('manage_purchased_price_catalog', {'action': 'upsert', 'name': '调速电机', 'spec': '90W', 'unit_price_rmb': 420.0, 'catalog_file': str(cat_file)}),
                ('manage_purchased_price_catalog', {'action': 'list', 'keyword': '调速', 'catalog_file': str(cat_file)}),
                ('generate_drawing_fai_balloon', {'dxf_path': str(dxf_p), 'out_dir': str(ws / 'fai_out')}),
                ('audit_gdt_and_dfa_clearance', {'fasteners': [{'name': '螺栓1', 'thread': 'M6', 'distance_to_wall_mm': 12.0}]}),
                ('bundle_drawings_by_bom_pdf', {'drawing_dir': str(pdf_dir), 'out_dir': str(ws / 'mcp_bundle')}),
                ('export_customer_envelope_step', {'source_path': str(asm_f), 'out_dir': str(ws / 'mcp_env'), 'offline_fixture': env_fx}),
            )
            for idx, (tname, targs) in enumerate(calls, start=10):
                resp = srv.handle_message({'jsonrpc': '2.0', 'id': idx, 'method': 'tools/call', 'params': {'name': tname, 'arguments': targs}})
                self.assertFalse(resp['result']['isError'], resp)
                payload = json.loads(resp['result']['content'][0]['text'])
                self.assertFalse(payload['production_approved'])

            # 越界 catalog_file / drawing_dir 必须被 MCP 沙箱拦截
            out_resp = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {'name': 'manage_purchased_price_catalog', 'arguments': {'action': 'list', 'catalog_file': str(base / 'escape.json')}},
            })
            self.assertTrue(out_resp['result']['isError'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_phase_m_ui_dialogs_smoke(self):
        import ezdxf
        from pypdf import PdfWriter
        from purchased_price_catalog import upsert_price_catalog_item

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ren_src = base / 'ren_src'
            ren_src.mkdir()
            (ren_src / '侧板-副本.SLDPRT').write_bytes(b'PRT')

            cat_file = base / 'ui_cat.json'
            upsert_price_catalog_item('伺服电机', 1350.0, spec='750W', catalog_file=cat_file)

            dxf_p = base / 'ui_fai.dxf'
            doc = ezdxf.new('R2010')
            doc.modelspace().add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
            doc.modelspace().add_text('Φ25 H7', dxfattribs={'insert': (20, 20), 'height': 3})
            doc.saveas(str(dxf_p))

            pdf_dir = base / 'ui_pdfs'
            pdf_dir.mkdir()
            pw = PdfWriter()
            pw.add_blank_page(width=841.89, height=595.28)
            with (pdf_dir / 'P01_底座.pdf').open('wb') as fp:
                pw.write(fp)

            view = _create_test_workbench(self, base)

            op = view.switch_page('order')
            r_ren = op.open_batch_rename_dialog(source_dir=ren_src, out_dir=base / 'ui_ren_out', offline_fixture={'ok': True})
            self.assertEqual(r_ren['rename_count'], 1)

            dp = view.switch_page('delivery')
            dp._draw_manifest = {'order': 'ORD-UI-M', 'revision': 'R01', 'sheets': [], 'bom': [{'no': 1, 'name': '伺服电机', 'spec': '750W', 'qty': 1, 'remark': '外购件'}]}
            q_ui = dp.open_machine_quote_dialog(catalog_file=cat_file)
            self.assertEqual(q_ui['purchased_parts']['catalog_matched_count'], 1)
            f_ui = dp.open_fai_balloon_dialog(dxf_path=dxf_p, out_dir=base / 'ui_fai_out')
            self.assertGreaterEqual(f_ui['characteristic_count'], 1)
            b_ui = dp.open_bom_pdf_bundle_dialog(drawing_dir=pdf_dir, out_dir=base / 'ui_pdf_out')
            self.assertEqual(b_ui['total_drawings'], 1)
            e_ui = dp.open_customer_envelope_dialog(
                out_dir=base / 'ui_env_out',
                offline_fixture={'name': '线体', 'components': [{'name': '机架', 'is_outer_envelope': True}]},
            )
            self.assertEqual(e_ui['kept_count'], 1)

            rp = view.switch_page('resize')
            g_ui = rp.open_gdt_dfa_audit_dialog(dxf_path=dxf_p)
            self.assertIn('dfa', g_ui)
            self.assertIn('gdt', g_ui)


if __name__ == '__main__':
    unittest.main()
