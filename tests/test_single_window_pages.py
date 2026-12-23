# -*- coding: utf-8 -*-
"""单窗工作台 4 条产线嵌入式页面、全局上下文与零弹窗切换测试。"""

from __future__ import annotations

import gc
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class HeadlessImportTests(unittest.TestCase):
    def test_new_ui_modules_have_no_top_level_tk_or_com_import(self):
        targets = [
            _ROOT / 'ui' / 'workbench_context.py',
            _ROOT / 'ui' / 'pages' / '_common.py',
            _ROOT / 'ui' / 'pages' / '__init__.py',
            _ROOT / 'ui' / 'pages' / 'order_page.py',
            _ROOT / 'ui' / 'pages' / 'sheet_page.py',
            _ROOT / 'ui' / 'pages' / 'resize_page.py',
            _ROOT / 'ui' / 'pages' / 'drawing_delivery_page.py',
            _ROOT / 'ui' / 'pages' / 'craft_settings_page.py',
        ]
        blocked = {
            'tkinter': None,
            'tkinter.ttk': None,
            'tkinter.filedialog': None,
            'tkinter.messagebox': None,
            'win32com': None,
            'win32com.client': None,
            'pythoncom': None,
            'win32api': None,
            'solidworks_generator': None,
        }
        with patch.dict(sys.modules, blocked):
            for idx, path in enumerate(targets):
                spec = importlib.util.spec_from_file_location(f'_headless_ui_{idx}', path)
                mod = importlib.util.module_from_spec(spec)
                assert spec.loader is not None
                spec.loader.exec_module(mod)


class WorkbenchContextTests(unittest.TestCase):
    def test_context_autodetects_persists_and_preserves_other_settings(self):
        from ui.workbench_context import WorkbenchContext
        import user_settings

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cfg_file = base / 'settings.json'
            sw_exe = base / 'SOLIDWORKS 2025' / 'SLDWORKS.exe'
            sw_exe.parent.mkdir(parents=True)
            sw_exe.write_bytes(b'stub')
            lib_dir = base / 'std_lib'
            lib_dir.mkdir()
            preset = base / 'preset.json'
            preset.write_text('{}', encoding='utf-8')
            cfg_file.write_text(json.dumps({'drawing': {'sheet': 'A3', 'scale': '1:5'}}), encoding='utf-8')

            with patch.object(user_settings, 'settings_path', return_value=cfg_file), \
                    patch('ui.direct_generation.installed_solidworks', return_value=str(sw_exe)):
                ctx = WorkbenchContext(root=_ROOT)
                loaded = ctx.detect_and_load_defaults()
                self.assertEqual(Path(loaded['sw_exe']).resolve(), sw_exe.resolve())
                ready, badge = ctx.sw_status_summary()
                self.assertTrue(ready)
                self.assertIn('2025', badge)

                ctx.standard_library = str(lib_dir)
                ctx.drawing_preset = str(preset)
                self.assertTrue(ctx.save_preferences())

                saved = json.loads(cfg_file.read_text(encoding='utf-8'))
                self.assertEqual(saved['drawing'], {'sheet': 'A3', 'scale': '1:5'})
                self.assertEqual(Path(saved['workbench']['standard_library']).resolve(), lib_dir.resolve())
                self.assertEqual(Path(saved['workbench']['drawing_preset']).resolve(), preset.resolve())

                ctx2 = WorkbenchContext(root=_ROOT)
                with patch('ui.direct_generation.installed_solidworks', return_value=''):
                    ctx2.detect_and_load_defaults()
                self.assertEqual(Path(ctx2.sw_exe).resolve(), sw_exe.resolve())
                self.assertEqual(Path(ctx2.standard_library).resolve(), lib_dir.resolve())


@unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'desktop display unavailable')
class SingleWindowWorkbenchTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench
        import user_settings

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        cfg_file = Path(self._tmp.name) / 'settings.json'
        self._patch = patch.object(user_settings, 'settings_path', return_value=cfg_file)
        self._patch.start()
        self.addCleanup(self._patch.stop)

        gc.collect()
        self.root = tk.Tk()
        self.view = Workbench(self.root)
        self.root.update()

        def _cleanup_tk() -> None:
            if self.view is not None:
                delivery = getattr(self.view, 'pages', {}).get('delivery')
                if delivery is not None:
                    delivery._preview_photo = None
                    delivery._preview_modal_photo = None
                self.view.close()
            self.view = None
            self.root = None
            gc.collect()

        self.addCleanup(_cleanup_tk)

    def _pump_until(self, predicate, timeout=6.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())

    def test_single_window_switching_theme_and_1000x700_fit_without_popups(self):
        import tkinter as tk

        self.root.geometry('1000x700')
        self.root.update()

        initial_toplevels = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}
        for key in ('order', 'sheet', 'resize', 'delivery', 'home'):
            page = self.view.switch_page(key)
            self.root.update()
            self.assertEqual(self.view.active_page_key, key)
            self.assertTrue(page.winfo_ismapped(), f'{key} page not mapped')
            now_toplevels = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}
            self.assertEqual(now_toplevels, initial_toplevels, f'Switching to {key} created unexpected Toplevel')

        # 主题动态切换后四页与主页均正常保留与重染
        orig_theme = self.view.theme
        target_theme = 'dark' if orig_theme == 'light' else 'light'
        self.view.set_theme(target_theme)
        self.root.update()
        self.assertEqual(self.view.pages['order'].tokens['BG'], self.view.pages['resize'].tokens['BG'])
        self.view.set_theme(orig_theme)
        self.root.update()

        # 回到首页后 1000x700 关键操作区依然完整可见
        self.view.switch_page('home')
        self.root.update()
        for w in (self.view.composer, self.view.send_button, self.view.generate_button):
            self.assertTrue(w.winfo_ismapped())
            self.assertLessEqual(w.winfo_rooty() + w.winfo_height(), self.root.winfo_rooty() + 700)

    def test_order_preflight_page_scans_and_hands_off_across_pages(self):
        base = Path(self._tmp.name) / 'order_sample'
        (base / '钣金').mkdir(parents=True)
        (base / '方管').mkdir(parents=True)
        dxf = base / '钣金' / '侧板.dxf'
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
        doc.saveas(dxf)
        part = base / '方管' / '横梁.SLDPRT'
        part.write_bytes(b'part fixture')

        order_page = self.view.switch_page('order')
        order_page.order_var.set(str(base))
        order_page.check_native_var.set(False)
        order_page.scan()
        self.assertTrue(self._pump_until(lambda: order_page.report is not None and not order_page.is_busy()))

        self.assertEqual(order_page.kpi_vars['total'].get(), '2')
        self.assertEqual(len(order_page.tree.get_children()), 2)

        # 选中 DXF 行 -> 一键送去图纸转 3D
        dxf_iid = next(
            iid for iid in order_page.tree.get_children()
            if '侧板.dxf' in str(order_page.tree.item(iid, 'values')[0])
        )
        order_page.tree.selection_set(dxf_iid)
        order_page._sync_selection_actions()
        self.assertEqual(str(order_page.handoff_sheet_btn.cget('state')), 'normal')
        self.assertEqual(str(order_page.handoff_resize_btn.cget('state')), 'disabled')

        with patch('ui.pages.sheet_page.SheetPipelinePage.inspect_current'):
            order_page.send_to_sheet()
        self.assertEqual(self.view.active_page_key, 'sheet')
        self.assertEqual(Path(self.view.pages['sheet'].source_var.get()).resolve(), dxf.resolve())

        # 回到订单页选中 .SLDPRT 行 -> 一键送去模型改型 / 出图
        self.view.switch_page('order')
        part_iid = next(
            iid for iid in order_page.tree.get_children()
            if '横梁.SLDPRT' in str(order_page.tree.item(iid, 'values')[0])
        )
        order_page.tree.selection_set(part_iid)
        order_page._sync_selection_actions()
        self.assertEqual(str(order_page.handoff_resize_btn.cget('state')), 'normal')
        self.assertEqual(str(order_page.handoff_delivery_btn.cget('state')), 'normal')

        order_page.send_to_resize()
        self.assertEqual(self.view.active_page_key, 'resize')
        self.assertEqual(Path(self.view.pages['resize'].part_source_var.get()).resolve(), part.resolve())

    def test_sheet_pipeline_page_renders_canvas_toggles_and_requires_explicit_thickness(self):
        dxf = Path(self._tmp.name) / 'sheet_sample.dxf'
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
        msp.add_lwpolyline([(300, 0), (400, 0), (400, 50), (300, 50)], close=True)
        msp.add_line((50, 0), (50, 100), dxfattribs={'linetype': 'DASHED'})
        doc.saveas(dxf)

        sheet_page = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sheet_page.report is not None and not sheet_page.is_busy()))

        self.assertGreater(len(sheet_page.tree.get_children()), 0)
        self.assertGreater(len(sheet_page.canvas.find_all()), 0)
        first = sheet_page.editor_profile
        second = next(p for p in sheet_page._iid_by_profile if p != first)
        def click_profile(profile):
            b = sheet_page._by_profile[profile]['bounds_mm']
            x0, y0, scale, ch, pad = sheet_page._last_transform
            x = round(pad + ((b[0]+b[2])/2-x0)*scale + sheet_page._pan_x)
            y = round(ch-20-((b[1]+b[3])/2-y0)*scale + sheet_page._pan_y)
            if sheet_page.selected_profile != profile:
                sheet_page.canvas.event_generate('<Motion>', x=x, y=y)
                self.assertTrue(sheet_page.canvas.find_withtag('preselect'))
                self.assertNotEqual(sheet_page.selected_profile, profile)
            for event in ('<ButtonPress-1>', '<ButtonRelease-1>'):
                sheet_page.canvas.event_generate(event, x=x, y=y)
            self.root.update()
            self.assertEqual(sheet_page.editor_profile, profile)
            self.assertTrue(sheet_page.length_toolbar.winfo_ismapped())

        self.assertFalse(sheet_page.length_toolbar.winfo_ismapped())
        click_profile(second)
        for event in ('<ButtonPress-1>', '<ButtonRelease-1>'):
            sheet_page.canvas.event_generate(event, x=1, y=1)
        self.root.update()
        self.assertIsNone(sheet_page.selected_profile)
        self.assertFalse(sheet_page.length_toolbar.winfo_ismapped())
        click_profile(first)
        for event, x in (('<ButtonPress-2>', 30), ('<B2-Motion>', 40)):
            sheet_page.canvas.event_generate(event, x=x, y=50)
        self.root.update()
        self.assertFalse(sheet_page.length_toolbar.winfo_ismapped())
        sheet_page.canvas.event_generate('<ButtonRelease-2>', x=40, y=50)
        self.root.update()
        self.assertTrue(sheet_page.length_toolbar.winfo_ismapped())
        sheet_page.length_var.set('240')
        pen = lambda: sheet_page.canvas.find_withtag('length_cursor')
        self.assertTrue(self._pump_until(lambda: len(pen()) == 2 and
            sheet_page.canvas.coords(pen()[0])[0] < sheet_page.canvas.coords(pen()[1])[0]))
        left, right = (sheet_page.canvas.coords(item) for item in pen())
        self.assertAlmostEqual(left[1], right[1])
        self.assertTrue(self._pump_until(lambda: not pen()))
        sheet_page._animate_length_cursors((80, 100), 40, False, '#3377aa')
        self.assertTrue(self._pump_until(lambda: len(pen()) == 2 and
            sheet_page.canvas.coords(pen()[0])[1] < sheet_page.canvas.coords(pen()[1])[1]))
        upper, lower = (sheet_page.canvas.coords(item) for item in pen())
        self.assertAlmostEqual(upper[0], lower[0])
        self.assertAlmostEqual(upper[1] + lower[1], 200)
        self.assertTrue(self._pump_until(lambda: not pen()))
        bounds = sheet_page._by_profile[first]['bounds_mm']
        x0, _, scale, _, pad = sheet_page._last_transform
        mid = (bounds[0] + bounds[2]) / 2
        expected = [pad + (mid + delta - x0) * scale + sheet_page._pan_x for delta in (-120, 120)]
        lines = [sheet_page.canvas.coords(i)[::2] for i in sheet_page.canvas.find_all()
                 if sheet_page.canvas.type(i) == 'line']
        self.assertTrue(any(abs(min(xs)-expected[0]) < 0.01 and abs(max(xs)-expected[1]) < 0.01 for xs in lines))
        self.assertFalse(sheet_page.tree.winfo_ismapped())
        full_width = sheet_page.canvas.winfo_width()
        sheet_page.parts_toggle.invoke()
        self.root.update()
        self.assertTrue(sheet_page.tree.winfo_ismapped())
        self.assertLess(sheet_page.canvas.winfo_width(), full_width)
        self.assertEqual(sheet_page.drawing_menu.entrycget('逐线核对', 'state'), 'normal')
        for profile in (second, first):
            sheet_page.tree.selection_set(sheet_page._iid_by_profile[profile])
            self.root.update()
        self.assertEqual(sheet_page.length_var.get(), '240')
        self.assertNotIn(first, sheet_page.confirmed_lengths)
        sheet_page.length_entry.focus_force()
        self.root.update()
        sheet_page.length_entry.event_generate('<Return>')
        self.assertTrue(sheet_page.changed_count.get().startswith('已改 1 件'))
        self.assertEqual(self.root.focus_get(), sheet_page.tree)
        sheet_page.tree.event_generate('<Down>')
        self.root.update()
        sheet_page.tree.event_generate('<Return>')
        self.assertEqual(sheet_page.editor_profile, second)
        self.assertEqual(self.root.focus_get(), sheet_page.length_entry)
        self.assertTrue(sheet_page.length_entry.selection_present())
        self.assertNotIn(second, sheet_page.confirmed_lengths)
        sheet_page.tree.selection_set(sheet_page._iid_by_profile[first])
        self.root.update()
        self.assertIn(first, sheet_page.confirmed_lengths)
        click_profile(first)
        sheet_page.length_var.set('250')
        self.assertNotIn(first, sheet_page.confirmed_lengths)
        sheet_page.length_entry.focus_force()
        self.root.update()
        sheet_page.length_entry.event_generate('<Escape>')
        self.assertEqual(sheet_page.length_var.get(), '240')
        self.assertIn(first, sheet_page.confirmed_lengths)
        sheet_page.tree.selection_set(sheet_page._iid_by_profile[second])
        self.root.update()
        original = sheet_page.length_var.get()
        sheet_page.length_var.set('invalid')
        sheet_page.length_entry.event_generate('<Escape>')
        self.assertEqual(sheet_page.length_var.get(), original)
        self.assertNotIn(second, sheet_page.length_drafts)
        sheet_page.fit_canvas()
        sheet_page.search_var.set('no_matching_part')
        self.assertEqual(sheet_page.tree.get_children(), ())
        click_profile(second)
        sheet_page.length_var.set('135')
        sheet_page._confirm_length()
        self.assertEqual(sheet_page.last_confirmed_length[second], '135')
        self.assertEqual(sheet_page.tree.get_children(), ())
        click_profile(second)
        sheet_page._reset_single_length()
        self.assertNotIn(second, sheet_page.last_confirmed_length)
        self.assertIn(first, sheet_page.last_confirmed_length)
        sheet_page.reset_lengths_btn.invoke()
        self.assertFalse(sheet_page.length_drafts)
        self.assertEqual(sheet_page.changed_count.get(), '已改 0 件')
        sheet_page.search_var.set('')
        self.assertEqual(len(sheet_page.tree.get_children()), 2)
        # 未识别板厚输入框初始必须为空，绝不静默代填
        self.assertEqual(sheet_page.thickness_var.get(), '')

        # 操作员点击常用板厚按钮显式赋值并重置确认状态
        sheet_page.confirmed_var.set(True)
        sheet_page.quick_thickness_buttons['2.0'].invoke()
        self.assertEqual(sheet_page.thickness_var.get(), '2.0')
        self.assertFalse(sheet_page.confirmed_var.get())

        # 勾选/全不选按钮联动正常且保持只读不入队
        sheet_page.select_none()
        self.assertEqual(len(sheet_page.checked_labels), 0)
        sheet_page.select_all()
        self.assertGreater(len(sheet_page.checked_labels), 0)
        self.assertEqual(self.view.state['jobs'], [])

    def test_resize_page_widening_preview_zero_json_and_part_badges(self):
        resize_page = self.view.switch_page('resize')
        resize_page.switch_submode('machine')
        self.root.update()

        # 高级 JSON 抽屉默认折叠，日常仅看到直观数字输入
        self.assertFalse(resize_page.advanced_open)
        self.assertFalse(resize_page.adv_drawer.winfo_ismapped())

        resize_page.before_w_var.set('500')
        resize_page.after_w_var.set('650')
        res = resize_page.run_widening_preview()
        self.root.update()

        self.assertIsNotNone(res)
        self.assertFalse(res['production_approved'])
        self.assertFalse(res['cad_executed'])
        self.assertGreater(int(resize_page.machine_kpis['affected'].get()), 0)
        self.assertGreater(len(resize_page.machine_tree.get_children()), 0)

        resize_page.toggle_advanced_drawer()
        self.root.update()
        self.assertTrue(resize_page.advanced_open)
        self.assertTrue(resize_page.adv_drawer.winfo_ismapped())

        # 验证单件改长 7 项复验徽章与包络对照画布渲染
        resize_page.switch_submode('part')
        copy_file = Path(self._tmp.name) / 'resized_roller.SLDPRT'
        copy_file.write_bytes(b'resized')
        resize_page.apply_resize_result({
            'status': 'verified',
            'copy': str(copy_file),
            'checks': {
                'length': True, 'section': True, 'topology': True,
                'cylindrical_interfaces': True, 'configuration': True,
                'dimension': True, 'source_hash': True,
            },
            'comparison': {
                'axis': 'Z', 'transverse': 'X', 'alignment': 'start',
                'original': {'bounds_mm': [0, -25, 700, 25], 'cylinder_markers': [[15, 0, 12], [685, 0, 12]]},
                'resized': {'bounds_mm': [0, -25, 720, 25], 'cylinder_markers': [[15, 0, 12], [705, 0, 12]]},
            },
            'deviations': [{'item': 'wall_thickness', 'message': '壁厚偏差 0.20 mm（实测 1.00 / 原件 1.20）'}],
        })
        self.root.update()
        self.assertEqual(str(resize_page.send_part_draw_btn.cget('state')), 'normal')
        self.assertGreater(len(resize_page.cmp_canvas.find_all()), 0)
        self.assertIn('壁厚偏差 0.20 mm', resize_page.part_info_var.get())

        # 验证多段结构件仅含 all_linear_dimensions 时的手工绑定预览与总长差值联动提示
        preview_ok = resize_page.apply_part_preview({
            'status': 'ok',
            'configuration': '默认',
            'axis': 0,
            'span_mm': [720.0, 50.0, 50.0],
            'candidates': {},
            'all_linear_dimensions': {'D1@凸台-拉伸1': 660.0, 'D2@基准面1': 30.0},
        })
        self.root.update()
        self.assertTrue(preview_ok)
        self.assertEqual(list(resize_page.part_dim_combo.cget('values')), ['D1@凸台-拉伸1', 'D2@基准面1'])
        self.assertEqual(resize_page.part_dim_var.get(), 'D1@凸台-拉伸1')
        self.assertIn('线性尺寸', resize_page.part_info_var.get())
        self.assertIn('总长差值联动加减', resize_page.part_info_var.get())

    def test_drawing_delivery_page_builds_workshop_package_without_manual_sha(self):
        src_root = Path(self._tmp.name) / 'drawing_run'
        src_root.mkdir()
        part_src = Path(self._tmp.name) / 'models' / '总装.SLDASM'
        part_src.parent.mkdir()
        part_src.write_bytes(b'asm source')

        slddrw = src_root / '总装.SLDDRW'
        pdf = src_root / '总装.pdf'
        bom_csv = src_root / '总装_BOM.csv'
        slddrw.write_bytes(b'drw')
        pdf.write_bytes(b'%PDF-1.4 sample')
        bom_csv.write_text('项目号,零件号,说明,数量\n1,P-01,侧板,2\n', encoding='utf-8-sig')

        manifest = {
            'schema_version': 1,
            'order': 'ORD-2026',
            'revision': 'R01',
            'items': [{'id': '总装', 'status': 'passed'}],
            'output_bindings': [{
                'id': '总装',
                'status': 'bound_for_review',
                'source': str(part_src.resolve()),
                'source_sha256': _sha256(part_src),
                'configuration': '默认',
                'issues': [],
                'artifacts': {
                    'slddrw': {'path': str(slddrw.resolve()), 'sha256': _sha256(slddrw)},
                    'pdf': {'path': str(pdf.resolve()), 'sha256': _sha256(pdf)},
                    'bom_csv': {'path': str(bom_csv.resolve()), 'sha256': _sha256(bom_csv)},
                },
            }],
        }
        (src_root / 'batch_drawing_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')

        page = self.view.switch_page('delivery', {'source_dir': str(src_root)})
        self.root.update()
        self.assertGreater(page.shop_listbox.size(), 0)

        pkg_dest = Path(self._tmp.name) / 'ORD-2026-R01-车间交付包'
        report = page.create_workshop_package_sync(
            order='ORD-2026',
            revision='R01',
            source_root=src_root,
            destination=pkg_dest,
        )
        self.assertFalse(report['production_approved'])
        self.assertTrue((pkg_dest / '车间交付清单.json').is_file())
        self.assertTrue((pkg_dest / '车间交付说明.txt').is_file())
        self.assertGreaterEqual(report['counts']['files'], 3)

    def test_drawing_delivery_page_five_sheets_mode_handoff_and_scan(self):
        page = self.view.switch_page('delivery')
        self.root.update()
        self.assertEqual(page.draw_mode_var.get(), 'five_sheets')
        self.assertIn('一键出五张图', str(page.start_draw_btn.cget('text')))

        page.accept_handoff({'models': [r'D:\orders\1.0米无动力滚筒线（台面650H）\总装\总装.SLDASM']})
        self.assertEqual(page.five_machine_var.get(), '1.0米无动力滚筒线')

        page.switch_draw_mode('sw_native')
        self.root.update()
        self.assertEqual(page.draw_mode_var.get(), 'sw_native')
        self.assertIn('PDF + BOM', str(page.start_draw_btn.cget('text')))
        page.switch_draw_mode('five_sheets')
        self.root.update()

        five_root = Path(self._tmp.name) / 'five_run'
        five_root.mkdir()
        dxf_files = []
        for sheet_name in ('钣金图', '方管图', '明细图', '总图', '三视图'):
            fp = five_root / f'1.0米无动力滚筒线_{sheet_name}_20261122.dxf'
            fp.write_bytes(f'DXF-{sheet_name}'.encode('utf-8'))
            dxf_files.append({'name': sheet_name, 'path': str(fp.resolve()), 'sha256': _sha256(fp), 'latest': str(five_root / f'1.0米无动力滚筒线_{sheet_name}.dxf')})
        (five_root / 'five_sheets_manifest.json').write_text(
            json.dumps({
                'schema_version': 1,
                'kind': 'company_five_sheets',
                'order': 'ORD-5',
                'revision': 'R01',
                'machine_name': '1.0米无动力滚筒线',
                'views_geometry_from_template': True,
                'sheets': dxf_files,
                'validation': {'passed': True},
            }, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        page.shop_order_var.set('ORD-5')
        page.shop_rev_var.set('R01')
        page.shop_source_var.set(str(five_root))
        scanned = page.scan_shop_inputs(silent=True)
        self.assertIsNotNone(scanned)
        self.assertEqual(len(scanned['reports']), 1)
        self.assertIn('五张车间套图', scanned['summary_lines'][0])

        pkg_dest = Path(self._tmp.name) / 'ORD-5-R01-车间交付包'
        report = page.create_workshop_package_sync(
            order='ORD-5',
            revision='R01',
            source_root=five_root,
            destination=pkg_dest,
        )
        self.assertFalse(report['production_approved'])
        self.assertEqual(report['counts']['files'], 5)

    def test_drawing_delivery_page_inline_preview_bom_edit_and_reexport(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        tmp_root = Path(self._tmp.name)
        out1 = tmp_root / 'five_out_1'
        out2 = tmp_root / 'five_out_2'
        manifest1 = generate_five_sheets(
            out1,
            template_dir=tpl_dir,
            machine_name='1.0米无动力滚筒线',
            order='ORD-INLINE',
            revision='R01',
            offline=True,
            render_preview=True,
        )

        page = self.view.switch_page('delivery')
        self.root.update()

        page.load_five_sheets_manifest(manifest1, out1)
        self.root.update()

        self.assertEqual(len(page._editable_bom), len(manifest1['bom']))
        self.assertEqual(len(page.bom_tree.get_children()), len(manifest1['bom']))
        self.assertIsNotNone(page._active_preview_path)
        self.assertTrue(page._active_preview_path.is_file())
        self.assertEqual(str(page.zoom_preview_btn.cget('state')), 'normal')
        self.assertEqual(str(page.quick_reexport_btn.cget('state')), 'normal')

        with self.assertRaises(ValueError):
            page.apply_bom_row_edit_by_index(0, remark='现货')

        page.apply_bom_row_edit_by_index(0, qty=24)
        self.assertEqual(page._editable_bom[0]['qty'], 24)
        self.assertEqual(str(page.bom_tree.item('0', 'values')[3]), '24')

        manifest2 = page.reexport_five_sheets_sync(out_dir=out2, render_preview=True)
        self.assertFalse(manifest2['production_approved'])
        self.assertTrue(manifest2['validation']['passed'], manifest2['validation'])
        self.assertEqual(manifest2['bom'][0]['qty'], 24)

        bom_dxf = out2 / '明细图_latest.dxf'
        self.assertTrue(bom_dxf.is_file())
        bom_doc = ezdxf.readfile(str(bom_dxf))
        bom_texts = [e.plain_text() for e in bom_doc.modelspace().query('MTEXT')]
        self.assertTrue(any('24' in t for t in bom_texts))

        page.load_five_sheets_manifest(manifest2, out2)
        self.root.update()
        self.assertEqual(page._editable_bom[0]['qty'], 24)

    def test_craft_settings_page_switch_edit_save_and_reset(self) -> None:
        import tkinter as tk
        import user_settings

        initial_toplevels = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}
        craft_page = self.view.switch_page('craft')
        self.root.update()
        self.assertEqual(self.view.active_page_key, 'craft')
        self.assertTrue(craft_page.winfo_ismapped())
        self.assertEqual(len(craft_page.rules_tree.get_children()), 3)

        orig_theme = self.view.theme
        self.view.set_theme('dark' if orig_theme == 'light' else 'light')
        self.root.update()
        self.view.set_theme(orig_theme)
        self.root.update()

        craft_page.upsert_bend_rule(
            rule_id='factory-t5-r1-a90',
            thickness_mm=5.0,
            radius_mm=1.0,
            angle_degrees=90.0,
            deduction_mm=8.5,
            confirmed=True,
            source='单测添加5mm',
        )
        saved = craft_page.save_current_config()
        self.assertEqual(len(saved['bend_rules']), 4)

        raw = json.loads(user_settings.settings_path().read_text(encoding='utf-8'))
        self.assertEqual(len(raw['factory_craft']['bend_rules']), 4)

        reset_cfg = craft_page.reset_to_defaults()
        self.assertEqual(len(reset_cfg['bend_rules']), 3)
        self.assertEqual(len(craft_page.rules_tree.get_children()), 3)
        now_toplevels = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}
        self.assertEqual(now_toplevels, initial_toplevels)

    def test_drawing_delivery_page_excel_summary_sync(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        tmp_root = Path(self._tmp.name)
        out1 = tmp_root / 'five_for_excel'
        manifest = generate_five_sheets(
            out1,
            template_dir=tpl_dir,
            machine_name='1.0米无动力滚筒线',
            order='ORD-XLUI',
            revision='R01',
            offline=True,
            render_preview=False,
        )
        page = self.view.switch_page('delivery')
        self.root.update()
        page.load_five_sheets_manifest(manifest, out1)
        self.root.update()

        xl_res = page.export_excel_summary_sync(tmp_root / 'out_xl.xlsx', sets_qty=2, order='ORD-XLUI', revision='R01')
        self.assertFalse(xl_res['production_approved'])
        self.assertTrue(Path(xl_res['path']).exists())

    def test_drawing_delivery_page_batch3_toggles_and_props_cmd(self) -> None:
        tmp_root = Path(self._tmp.name)
        page = self.view.switch_page('delivery')
        self.root.update()
        self.assertFalse(page.five_live_banjin_var.get())
        self.assertFalse(page.reuse_sw_var.get())

        page.five_live_banjin_var.set(True)
        page.reuse_sw_var.set(True)
        cmd = page.build_batch_props_command(
            [tmp_root / 'a.SLDPRT', tmp_root / 'b.SLDPRT'],
            tmp_root / 'props_out',
            sw_exe='D:/SW/SLDWORKS.exe',
            properties={'订单号': 'ORD-3', '版次': 'R01'},
            drawing_prefix='650H-',
            reuse_existing=bool(page.reuse_sw_var.get()),
        )
        self.assertIn('batch-props', cmd)
        self.assertIn('--reuse-existing', cmd)
        self.assertIn('--drawing-prefix', cmd)
        self.assertIn('订单号=ORD-3', cmd)

    def test_drawing_delivery_page_visual_review_sync(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        tmp_root = Path(self._tmp.name)
        out1 = tmp_root / 'five_for_vis'
        manifest = generate_five_sheets(
            out1,
            template_dir=tpl_dir,
            machine_name='1.0米无动力滚筒线',
            order='ORD-VISUI',
            revision='R01',
            offline=True,
            render_preview=True,
        )
        page = self.view.switch_page('delivery')
        self.root.update()
        page.load_five_sheets_manifest(manifest, out1)
        self.root.update()

        vis = page.run_visual_review_sync()
        self.assertFalse(vis['production_approved'])
        self.assertTrue(vis['passed_deterministic'], vis)
        self.assertTrue((out1 / 'visual_review_report.json').is_file())

    def test_drawing_delivery_page_load_existing_pack_and_full_delivery_sync(self) -> None:
        from five_sheet_drawing import detect_default_template_dir

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        tmp_root = Path(self._tmp.name)
        fx_path = tmp_root / 'ui_laser_fx.json'
        fx_path.write_text(json.dumps({
            'configuration': '默认',
            'parts': [{
                'name': '侧护板',
                'is_sheet_metal': True,
                'thickness_mm': 4.0,
                'radius_mm': 1.0,
                'angle_degrees': 90.0,
                'flat_length_mm': 650.0,
                'flat_width_mm': 120.0,
                'bend_count': 1,
                'unit_qty': 2,
                'material': 'Q235',
            }],
        }, ensure_ascii=False), encoding='utf-8')

        page = self.view.switch_page('delivery')
        self.root.update()
        page.five_machine_var.set('UI全链路测试线')
        page.shop_order_var.set('ORD-UI5')
        page.shop_rev_var.set('R01')
        page.sets_qty_var.set('2')

        full_out = tmp_root / 'ui_full_delivery'
        res = page.run_full_delivery_sync(full_out, offline=True, offline_laser_fixture=fx_path)
        self.assertFalse(res['production_approved'])
        self.assertTrue(res['passed_deterministic'], res)
        self.assertEqual(str(page.open_pkg_btn.cget('state')), 'normal')
        self.assertFalse(page._draw_manifest['banjin_geometry_from_template'])
        self.assertIsNotNone(page._laser_manifest)

        # Edit a BOM row and offline re-export: live sheet-metal nesting must be preserved!
        page.apply_bom_row_edit_by_index(0, qty=18)
        re_dir = tmp_root / 'ui_live_reexport'
        re_man = page.reexport_five_sheets_sync(out_dir=re_dir, render_preview=True)
        self.assertFalse(re_man['banjin_geometry_from_template'])
        self.assertEqual(re_man['bom'][0]['qty'], 18)
        self.assertTrue(Path(re_man['pdf_booklet']['path']).is_file())

        # Switch to laser pack dir directly via load_existing_pack_dir
        laser_dir = full_out / '01_整机激光下料'
        loaded_laser = page.load_existing_pack_dir(laser_dir)
        self.assertEqual(loaded_laser['kind'], 'assembly_laser_export')
        self.assertGreater(len(page.draw_tree.get_children()), 0)

        # Reload full delivery pack dir cleanly
        reloaded = page.load_existing_pack_dir(full_out)
        self.assertEqual(reloaded['kind'], 'full_delivery_pipeline')
        self.assertEqual(page.shop_order_var.get(), 'ORD-UI5')

    def test_batch6_bambu_onshape_ui_chrome_ai_drawer_and_sheet_pills(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets
        from ui.workbench_context import THEME_PALETTES

        orig_theme = self.view.theme
        orig_geom = self.root.geometry()
        try:
            if orig_theme != 'light':
                self.view.set_theme('light')
                self.root.update()
            self.root.geometry('1000x700')
            self.root.update()

            self.assertEqual(self.view.top_nav_bar.cget('bg'), THEME_PALETTES['light']['NAV'])
            self.assertTrue(self.view.left_rail.winfo_ismapped())
            self.assertTrue(self.view.preview_check_btn.winfo_ismapped())

            craft_btn = self.view.nav_buttons['craft']
            craft_right = craft_btn.winfo_rootx() + craft_btn.winfo_width()
            badge_left = self.view.sw_badge_frame.winfo_rootx()
            self.assertLess(craft_right, badge_left)

            # AI 抽屉展开、快捷提示芯片填入、深浅色切换保持外观一致性
            self.assertFalse(self.view.ai_drawer.winfo_ismapped())
            self.view.ai_drawer_btn.invoke()
            self.root.update()
            self.assertTrue(self.view.ai_drawer.winfo_ismapped())
            self.assertEqual(self.view.ai_drawer.cget('bg'), THEME_PALETTES['light']['AI_BG'])
            self.view._apply_ai_chip_prompt('按当前工作区参数生成预检清单')
            self.assertIn('预检', self.view.ai_drawer_input.get('1.0', 'end').strip())
            self.view.ai_drawer_btn.invoke()
            self.root.update()
            self.assertFalse(self.view.ai_drawer.winfo_ismapped())

            order_page = self.view.switch_page('order')
            self.root.update()
            light_bg = order_page.tokens['BG']
            self.view.set_theme('dark')
            self.root.update()
            self.assertEqual(self.view.top_nav_bar.cget('bg'), THEME_PALETTES['dark']['NAV'])
            self.assertEqual(self.view.ai_drawer.cget('bg'), THEME_PALETTES['dark']['AI_BG'])
            self.assertNotEqual(THEME_PALETTES['dark']['NAV'], THEME_PALETTES['light']['NAV'])
            self.assertNotEqual(order_page.tokens['BG'], light_bg)
            self.view.set_theme('light')
            self.root.update()
            self.assertEqual(self.view.top_nav_bar.cget('bg'), THEME_PALETTES['light']['NAV'])
            self.assertEqual(order_page.tokens['BG'], light_bg)

            # Chutu 五图快捷核验胶囊与诚实状态标记
            delivery = self.view.switch_page('delivery')
            self.root.update()
            live_dir = Path(r'C:\Users\yue\Desktop\text\实机验证-20261121\batch5_full_delivery_live\650H_850_full_delivery_v1')
            loaded_full = False
            if (live_dir / 'full_delivery_manifest.json').is_file():
                delivery.load_existing_pack_dir(live_dir)
                loaded_full = True
            else:
                tpl_dir = detect_default_template_dir()
                if tpl_dir is None:
                    self.skipTest('未找到 D:\\工程\\出图自动化 模板目录且无实机全套交付包')
                out_dir = Path(self._tmp.name) / 'batch6_five_sheets'
                generate_five_sheets(out_dir, template_dir=tpl_dir, offline=True, render_preview=True)
                delivery.load_existing_pack_dir(out_dir)
            self.root.update()

            badge_text = delivery.draw_state_badge.cget('text')
            self.assertEqual(badge_text, '自动核验通过 · 待放行')
            self.assertNotIn('合格', badge_text)
            if loaded_full:
                self.assertIn('就绪', delivery.pdf_booklet_pill.cget('text'))
            delivery._sheet_pill_buttons['总图'].invoke()
            self.root.update()
            self.assertIn('总图', delivery.preview_title_var.get())

            # 钣金页缺失板厚琥珀高亮与主动填入恢复 Num.TEntry
            dxf = Path(self._tmp.name) / 'unthickened_plate.dxf'
            doc = ezdxf.new()
            doc.units = 4
            doc.modelspace().add_lwpolyline([(0, 0), (180, 0), (180, 90), (0, 90)], close=True)
            doc.saveas(dxf)
            sheet_page = self.view.switch_page('sheet', {'source': str(dxf)})
            self.assertTrue(self._pump_until(lambda: bool(sheet_page._candidates)))
            self.assertEqual(str(sheet_page.thickness_entry.cget('style')), 'Missing.TEntry')
            sheet_page.set_explicit_thickness('3.0')
            self.root.update()
            self.assertEqual(str(sheet_page.thickness_entry.cget('style')), 'Num.TEntry')
        finally:
            if self.view.theme != orig_theme:
                self.view.set_theme(orig_theme)
            self.root.geometry(orig_geom)
            self.root.update()


if __name__ == '__main__':
    unittest.main()
