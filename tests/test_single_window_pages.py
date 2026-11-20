# -*- coding: utf-8 -*-
"""单窗工作台 4 条产线嵌入式页面、全局上下文与零弹窗切换测试。"""

from __future__ import annotations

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

        self.root = tk.Tk()
        self.view = Workbench(self.root)
        self.root.update()
        self.addCleanup(self.view.close)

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
        msp.add_line((50, 0), (50, 100), dxfattribs={'linetype': 'DASHED'})
        doc.saveas(dxf)

        sheet_page = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sheet_page.report is not None and not sheet_page.is_busy()))

        self.assertGreater(len(sheet_page.tree.get_children()), 0)
        self.assertGreater(len(sheet_page.canvas.find_all()), 0)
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
        })
        self.root.update()
        self.assertEqual(str(resize_page.send_part_draw_btn.cget('state')), 'normal')
        self.assertGreater(len(resize_page.cmp_canvas.find_all()), 0)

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


if __name__ == '__main__':
    unittest.main()
