# -*- coding: utf-8 -*-
"""使用者视角实机测试问题修复回归：隔离子进程连续 CAD 调用、深色模式防撞色、跨页订单流转与精准 pip 指引。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _tk_usable() -> bool:
    if 'conda' in sys.version.lower() or os.path.exists(os.path.join(sys.base_prefix, 'conda-meta')):
        return False
    try:
        import tkinter as tk

        r = tk.Tk()
        r.withdraw()
        r.update_idletasks()
        r.destroy()
        return True
    except Exception:
        return False


class LivePerspectiveBackendTests(unittest.TestCase):
    def test_build_install_guidance_uses_explicit_python_executable(self):
        from runtime_env_selector import build_install_guidance

        lines = build_install_guidance([], ['openpyxl', 'pdfplumber'], python_exe=r'C:\MyPy\python.exe')
        cmd_line = next((line for line in lines if 'pip install' in line), '')
        self.assertIn('"C:\\MyPy\\python.exe" -m pip install openpyxl pdfplumber', cmd_line)

        fallback_lines = build_install_guidance([], ['openpyxl'])
        fallback_cmd = next((line for line in fallback_lines if 'pip install' in line), '')
        self.assertIn('python -m pip install openpyxl', fallback_cmd)

    def test_isolated_cad_worker_protocol_roundtrip_and_error_propagation(self):
        from isolated_cad_worker import _RESULT_PREFIX, call_isolated_cad_worker

        with tempfile.TemporaryDirectory() as tmp:
            missing_asm = str(Path(tmp) / 'absent.SLDASM')
            with self.assertRaises(RuntimeError) as ctx_nf:
                call_isolated_cad_worker('inspect_assembly_master', assembly_path=missing_asm, timeout=30.0)
            self.assertIn('FileNotFoundError', str(ctx_nf.exception))

            with self.assertRaises(RuntimeError) as ctx_val:
                call_isolated_cad_worker('assembly_diagnostics', asm_path=missing_asm, timeout=30.0)
            self.assertIn('ValueError', str(ctx_val.exception))

        fake_proc = subprocess.CompletedProcess(
            args=['python'],
            returncode=0,
            stdout='diagnostic preamble log\n' + _RESULT_PREFIX + json.dumps({'result': {'ok': True, 'items': [1, 2]}}),
            stderr='',
        )
        with patch('subprocess.run', return_value=fake_proc) as run_mock:
            res = call_isolated_cad_worker('inspect_order', directory='C:/orders/O1', check_native=True, sw_exe='C:/sw/SLDWORKS.exe')
        self.assertEqual(res, {'ok': True, 'items': [1, 2]})
        kwargs = run_mock.call_args.kwargs
        sent = json.loads(kwargs['input'])
        self.assertEqual(sent['directory'], 'C:/orders/O1')
        self.assertTrue(sent['check_native'])

    def test_dependency_triple_tokens_and_transitive_assembly_ownership(self):
        from owned_document_lifetime import (
            OpenDocumentFact,
            _split_dependency_tokens,
            classify_leased_references,
        )

        # Case 1: 6-element SolidWorks GetDependencies2(..., True) triples ('FALSE'/'TRUE').
        triples = (
            '630方管',
            r'C:\tmp\630方管.SLDPRT',
            'FALSE',
            '3',
            r'C:\tmp\3.SLDPRT',
            'FALSE',
        )
        paths, names = _split_dependency_tokens(triples)
        self.assertIn(r'c:\tmp\630方管.sldprt', paths)
        self.assertIn(r'c:\tmp\3.sldprt', paths)
        self.assertNotIn('false', names)

        asm_fact = OpenDocumentFact('下连接.SLDASM', r'C:\tmp\下连接.SLDASM', triples)
        part_630 = OpenDocumentFact('630方管.SLDPRT', r'C:\tmp\630方管.SLDPRT', ())
        part_3 = OpenDocumentFact('3.SLDPRT', r'C:\tmp\3.SLDPRT', ())
        foreign_3 = OpenDocumentFact('3.SLDPRT', r'D:\other\3.SLDPRT', ())
        dec = classify_leased_references(['下连接.SLDASM'], [asm_fact, part_630, part_3, foreign_3])
        self.assertEqual(dec.note_titles.count('3.SLDPRT'), 1)
        self.assertEqual(set(dec.note_titles), {'630方管.SLDPRT', '3.SLDPRT'})

        # Distinguish foreign same-named file when only foreign is present.
        dec_foreign = classify_leased_references(['下连接.SLDASM'], [asm_fact, part_630, foreign_3])
        self.assertEqual(dec_foreign.note_titles, ('630方管.SLDPRT',))

        # Case 2: 6-element 3-pair tokens still work cleanly.
        three_pairs = (
            'A', r'C:\tmp\a.SLDPRT',
            'B', r'C:\tmp\b.SLDPRT',
            'C', r'C:\tmp\c.SLDPRT',
        )
        pair_paths, _ = _split_dependency_tokens(three_pairs)
        self.assertEqual(
            pair_paths,
            {r'c:\tmp\a.sldprt', r'c:\tmp\b.sldprt', r'c:\tmp\c.sldprt'},
        )

        # Case 3: Transitive multi-hop closure (总装 -> 下连接 -> 3.SLDPRT).
        top_fact = OpenDocumentFact(
            '总装.SLDASM',
            r'C:\tmp\总装.SLDASM',
            ('下连接', r'C:\tmp\下连接.SLDASM', 'TRUE'),
        )
        sub_fact = OpenDocumentFact(
            '下连接.SLDASM',
            r'C:\tmp\下连接.SLDASM',
            triples,
        )
        closure = classify_leased_references(['总装.SLDASM'], [top_fact, sub_fact, part_3])
        self.assertEqual(closure.note_titles, ('下连接.SLDASM', '3.SLDPRT'))

    def test_cmd_launchers_are_ascii_crlf_and_doctor_passes_in_cmd(self):
        for name in ('运行环境检查.cmd', '启动工作台.cmd'):
            raw = (_ROOT / name).read_bytes()
            text = raw.decode('ascii')
            self.assertIn('\r\n', text)
            self.assertNotIn('\n', text.replace('\r\n', ''))
        proc = subprocess.run(
            ['cmd', '/c', str(_ROOT / '运行环境检查.cmd'), 'nopause'],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertEqual(data.get('status'), 'pass')

    def test_scan_workshop_source_handles_excel_csv_fallback_without_ui(self):
        from excel_summary_export import export_excel_summary
        from workshop_manifest import collect_workshop_manifest, scan_workshop_source

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            stage3 = tp / '03_采购与下料汇总'
            stage3.mkdir()
            five = {'schema_version': 1, 'kind': 'company_five_sheets', 'order': 'ORD-W1', 'revision': 'R01',
                    'bom': [{'no': 1, 'name': '挡板', 'spec': '4T', 'qty': 2, 'remark': '自制'}],
                    'xialiao': {'tubes': [{'label': '1: 500mm X 2', 'len': 500, 'qty': 2}]},
                    'banjin': {'thickness_mm': 4.0}}
            with patch.dict(sys.modules, {'openpyxl': None}):
                xl_rep = export_excel_summary(stage3 / '采购与下料汇总.xlsx', five_sheets_manifest=five, order='ORD-W1', revision='R01')
            self.assertEqual(xl_rep['format'], 'csv_fallback')
            (stage3 / 'excel_summary_manifest.json').write_text(json.dumps(xl_rep, ensure_ascii=False, indent=2), encoding='utf-8')
            scanned = scan_workshop_source(tp)
            self.assertEqual(scanned['cut_lists'], [])
            man = collect_workshop_manifest(
                scanned['source_root'], order='ORD-W1', revision='R01', reports=scanned['reports'], cut_lists=scanned['cut_lists'],
            )
            stems = {Path(it['path']).stem for it in man['items']}
            self.assertEqual(stems, {'01-总BOM明细', '02-钣金激光下料', '03-型材方管下料', '04-外购标准件采购'})

    def test_mcp_live_tools_route_to_isolated_worker_and_pdf_fallback(self):
        import sw_mcp_server
        from batch_drawing_export import inspect_pdf_reopen
        from pypdf import PdfWriter

        with patch('full_delivery_pipeline.run_isolated_sw_call', return_value={'ok': True}) as iso_mock:
            out1 = sw_mcp_server._tool_diagnose_assembly_reconstruction({'asm_path': 'a.SLDASM', 'sw_exe': 'sw.exe'})
            out2 = sw_mcp_server._tool_interference_preflight({'asm_path': 'b.SLDASM', 'sw_exe': 'sw.exe'})
        self.assertEqual(out1, {'ok': True})
        self.assertEqual(out2, {'ok': True})
        self.assertEqual(iso_mock.call_count, 2)

        with tempfile.TemporaryDirectory() as tmp:
            pdf_file = Path(tmp) / 'a3.pdf'
            w = PdfWriter()
            w.add_blank_page(width=420.0 * 72.0 / 25.4, height=297.0 * 72.0 / 25.4)
            w.write(str(pdf_file))
            with patch.dict(sys.modules, {'pdfplumber': None}):
                info = inspect_pdf_reopen(pdf_file, expected_sheet_mm=(420.0, 297.0))
            self.assertTrue(info['reopen_verified'])
            self.assertEqual(info['text_backend'], 'pypdf_fallback')


@unittest.skipUnless(_tk_usable(), '当前环境不支持 Tk GUI 测试')
class LivePerspectiveUITests(unittest.TestCase):
    def test_dark_light_theme_cycles_preserve_text_contrast_and_ttk_tab_style(self):
        import tkinter as tk
        from tkinter import ttk
        from ui.desktop import Workbench
        from ui.workbench_context import THEME_PALETTES

        root = tk.Tk()
        root.withdraw()
        view = Workbench(root)
        try:
            order_page = view.switch_page('order')
            resize_page = view.switch_page('resize')
            resize_page.switch_submode('verify')
            root.update_idletasks()

            for theme_name in ('dark', 'light', 'dark'):
                view.set_theme(theme_name)
                root.update_idletasks()
                pal = THEME_PALETTES[theme_name]
                self.assertEqual(order_page.detail_text.cget('bg'), pal['SURFACE'])
                self.assertEqual(order_page.detail_text.cget('fg'), pal['INK'])
                t1 = resize_page.verify_controls['t1_text']
                self.assertEqual(t1.cget('bg'), pal['SURFACE'])
                self.assertEqual(t1.cget('fg'), pal['INK'])
                style = ttk.Style(root)
                self.assertEqual(style.lookup('TNotebook.Tab', 'background'), pal['SURFACE2'])
        finally:
            try:
                view.close()
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass

    def test_order_send_to_delivery_and_handoff_carry_order_and_revision(self):
        import tkinter as tk
        from ui.desktop import Workbench

        root = tk.Tk()
        root.withdraw()
        view = Workbench(root)
        try:
            order_page = view.switch_page('order')
            with tempfile.TemporaryDirectory() as tmp:
                order_dir = Path(tmp) / 'ORD-2026-888'
                order_dir.mkdir()
                asm = order_dir / '主总装.SLDASM'
                asm.write_bytes(b'mock-asm')

                order_page.accept_handoff({'folder': str(order_dir)})
                self.assertEqual(order_page.order_var.get(), str(order_dir))
                order_page.load_report({
                    'order_dir': str(order_dir),
                    'format_counts': {'assembly': 1, 'part': 0, 'dxf': 0, 'dwg': 0},
                    'review_count': 0,
                    'files': [
                        {
                            'path': str(asm),
                            'relative': '主总装.SLDASM',
                            'format': 'assembly',
                            'category_hint': '总装模型',
                            'status': 'ok',
                            'issues': [],
                        }
                    ],
                })
                root.update_idletasks()
                order_page.send_to_delivery()
                root.update_idletasks()

                self.assertEqual(view.active_page_key, 'delivery')
                deliv = view.pages['delivery']
                self.assertEqual(deliv.shop_order_var.get(), 'ORD-2026-888')
                self.assertEqual([p.name for p in deliv.target_models], ['主总装.SLDASM'])

                deliv.accept_handoff({'models': [str(asm)], 'order': 'ORD-99', 'revision': 'R02'})
                self.assertEqual(deliv.shop_order_var.get(), 'ORD-99')
                self.assertEqual(deliv.shop_rev_var.get(), 'R02')
        finally:
            try:
                view.close()
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass


if __name__ == '__main__':
    unittest.main()
