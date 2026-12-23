# -*- coding: utf-8 -*-
"""Phase O 架构升级测试：声明式工程工具插件注册表、ui/dialogs 模块化抽离、页面瘦身与动态工具箱挂载验证。"""

from __future__ import annotations

import ast
import gc
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


_FORBIDDEN_TOP_LEVEL_ROOTS: frozenset[str] = frozenset({
    'tkinter',
    'PIL',
    'win32com',
    'pythoncom',
    'win32api',
    'solidworks_generator',
})


def _top_level_imported_roots(py_file: Path) -> list[str]:
    tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
    found: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split('.', 1)[0]
                if root in _FORBIDDEN_TOP_LEVEL_ROOTS:
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            root = node.module.split('.', 1)[0]
            if root in _FORBIDDEN_TOP_LEVEL_ROOTS:
                found.append(node.module)
    return found


class PhaseOPluginRegistryTests(unittest.TestCase):
    def tearDown(self):
        from ui.tool_plugin_registry import reset_custom_tool_plugins

        reset_custom_tool_plugins()

    def test_o1_headless_zero_gui_com_imports_across_registry_and_all_dialog_modules(self):
        dialog_dir = _ROOT / 'ui' / 'dialogs'
        dialog_files = sorted(dialog_dir.glob('*.py'))
        self.assertGreaterEqual(len(dialog_files), 10)

        targets = [
            _ROOT / 'ui' / 'tool_plugin_registry.py',
            _ROOT / 'ui' / 'command_palette.py',
            _ROOT / 'ui' / 'pages' / '_common.py',
            _ROOT / 'ui' / 'pages' / 'order_page.py',
            _ROOT / 'ui' / 'pages' / 'sheet_page.py',
            _ROOT / 'ui' / 'pages' / 'resize_page.py',
            _ROOT / 'ui' / 'pages' / 'drawing_delivery_page.py',
            *dialog_files,
        ]
        blocked = {
            'tkinter': None,
            'tkinter.ttk': None,
            'tkinter.filedialog': None,
            'tkinter.messagebox': None,
            'tkinter.simpledialog': None,
            'PIL': None,
            'PIL.Image': None,
            'PIL.ImageTk': None,
            'win32com': None,
            'win32com.client': None,
            'pythoncom': None,
            'win32api': None,
            'solidworks_generator': None,
        }
        for path in targets:
            self.assertEqual(
                _top_level_imported_roots(path),
                [],
                f'{path.relative_to(_ROOT)} contains forbidden top-level GUI/COM imports',
            )
        with patch.dict(sys.modules, blocked):
            for idx, path in enumerate(targets):
                mod_name = f'_phase_o_headless_{idx}'
                spec = importlib.util.spec_from_file_location(mod_name, path)
                mod = importlib.util.module_from_spec(spec)
                assert spec is not None and spec.loader is not None
                sys.modules[mod_name] = mod
                try:
                    spec.loader.exec_module(mod)
                finally:
                    sys.modules.pop(mod_name, None)

    def test_o2_builtin_plugin_registry_resolution_and_uniqueness(self):
        from ui.command_palette import COMMAND_PALETTE_ENTRIES
        from ui.tool_plugin_registry import (
            BUILTIN_TOOL_PLUGINS,
            get_tool_plugin,
            list_menu_groups,
            list_tool_plugins,
            resolve_plugin_callable,
        )

        plugins = list_tool_plugins()
        self.assertGreaterEqual(len(plugins), 32)
        self.assertEqual(len(BUILTIN_TOOL_PLUGINS), len(COMMAND_PALETTE_ENTRIES))

        ids = [p.id for p in plugins]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(list_menu_groups()), 6)

        resolved_dialog_count = 0
        for sp in plugins:
            self.assertTrue(sp.menu_group.strip())
            self.assertTrue(sp.category.strip())
            self.assertTrue(sp.keywords.strip())
            self.assertIsNotNone(get_tool_plugin(sp.id))
            if sp.handler.startswith('ui.dialogs.'):
                fn = resolve_plugin_callable(sp.handler)
                self.assertTrue(callable(fn), f'Failed to resolve plugin callable: {sp.handler}')
                resolved_dialog_count += 1
        self.assertGreaterEqual(resolved_dialog_count, 22)

    def test_o3_dynamic_custom_plugin_registration_and_palette_auto_discovery(self):
        from ui.command_palette import filter_command_entries, get_command_palette_entries
        from ui.tool_plugin_registry import (
            ToolPluginSpec,
            list_tool_plugins,
            register_tool_plugin,
            unregister_tool_plugin,
        )

        spec = ToolPluginSpec(
            id='custom_demo_roller_check',
            title='自定义滚筒壁厚与轴承寿命快算（演示插件）',
            short_label='自定义滚筒壁厚与寿命快算…',
            category='扩展插件',
            menu_group='⑦ 扩展实验工具',
            page='resize',
            handler='ui.dialogs.mechanics_tolerance_dialogs:open_beam_deflection_dialog',
            keywords='自定义插件 custom_demo_roller_check 轴承寿命',
        )
        registered = register_tool_plugin(spec)
        self.assertEqual(registered.id, 'custom_demo_roller_check')

        with self.assertRaises(ValueError):
            register_tool_plugin(spec)

        # 不改 command_palette.py 与 resize_page.py，直接可搜索并被所属页工具箱发现
        hits = filter_command_entries('custom_demo_roller_check')
        self.assertTrue(hits)
        self.assertEqual(hits[0]['id'], 'custom_demo_roller_check')
        self.assertIn('custom_demo_roller_check', [e['id'] for e in get_command_palette_entries()])
        self.assertIn('custom_demo_roller_check', [sp.id for sp in list_tool_plugins(page='resize')])

        # 允许显式 replace=True 更新已有自定义插件，并阻止覆盖内置插件
        updated = register_tool_plugin({
            'id': 'custom_demo_roller_check',
            'title': '自定义滚筒与轴承寿命校核 v2',
            'category': '扩展插件',
            'menu_group': '⑦ 扩展实验工具',
            'page': 'resize',
            'handler': 'ui.dialogs.mechanics_tolerance_dialogs:open_beam_deflection_dialog',
            'keywords': 'v2 custom_demo_roller_check',
        }, replace=True)
        self.assertIn('v2', updated.title)

        with self.assertRaises(ValueError):
            register_tool_plugin(spec.__class__(
                id='std_part_mobilize',
                title='非法覆盖',
                short_label='非法',
                category='x',
                menu_group='x',
                page='resize',
                handler='focus_page',
                keywords='x',
            ))

        self.assertTrue(unregister_tool_plugin('custom_demo_roller_check'))
        self.assertFalse(unregister_tool_plugin('custom_demo_roller_check'))
        self.assertEqual(filter_command_entries('custom_demo_roller_check'), [])


@unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'desktop display unavailable')
class PhaseOModularDialogsAndToolboxUITests(unittest.TestCase):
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

        def _cleanup() -> None:
            from ui.tool_plugin_registry import reset_custom_tool_plugins

            reset_custom_tool_plugins()
            if self.view is not None:
                delivery = getattr(self.view, 'pages', {}).get('delivery')
                if delivery is not None:
                    delivery._preview_photo = None
                    delivery._preview_modal_photo = None
                self.view.close()
            self.view = None
            self.root = None
            gc.collect()

        self.addCleanup(_cleanup)

    def test_o4_page_line_budget_decluttered_toolbox_and_palette_plugin_dispatch(self):
        import tkinter as tk
        from ui.command_palette import execute_palette_command
        from ui.tool_plugin_registry import register_tool_plugin
        from scripts.build_portable_bundle import collect_portable_bundle_files

        # 1. 页面代码大幅瘦身 & 便携分发包完整收录 ui/dialogs 与注册表
        resize_lines = len((_ROOT / 'ui' / 'pages' / 'resize_page.py').read_text(encoding='utf-8').splitlines())
        deliv_lines = len((_ROOT / 'ui' / 'pages' / 'drawing_delivery_page.py').read_text(encoding='utf-8').splitlines())
        self.assertLess(resize_lines, 1650)
        self.assertLess(deliv_lines, 3850)

        bundle_rels = {p.relative_to(_ROOT).as_posix() for p in collect_portable_bundle_files(_ROOT)}
        self.assertIn('ui/tool_plugin_registry.py', bundle_rels)
        self.assertIn('ui/dialogs/mobilizer_dialogs.py', bundle_rels)
        self.assertIn('ui/dialogs/quote_logistics_dialogs.py', bundle_rels)

        # 2. High-DPI 1000x700 顶栏按钮不挤出可视区
        self.root.geometry('1000x700')
        self.root.update()
        self.assertEqual(int(self.view.preview_check_btn.winfo_ismapped()), 1)

        # 3. 顶部「工具 ▾ → 专业工程工具箱 (按工序)」动态生成按工序分类的子菜单
        self.view._populate_plugin_toolbox_menu()
        end_idx = self.view.plugin_toolbox_menu.index('end')
        self.assertIsNotNone(end_idx)
        self.assertGreaterEqual(int(end_idx), 6)

        # 4. 改型页 & 出图页单排收口工具栏 + 🧰 工程工具箱 ▾ 下拉菜单校验
        rp = self.view.switch_page('resize')
        rp.switch_submode('machine')
        self.root.update()
        self.assertTrue(hasattr(rp, 'drive_sel_btn'))
        self.assertTrue(hasattr(rp, 'resize_toolbox_btn'))
        rp.resize_toolbox_btn._populate_toolbox_menu()
        self.assertGreaterEqual(int(rp.resize_toolbox_btn._toolbox_menu.index('end')), 10)

        dp = self.view.switch_page('delivery')
        dp.switch_delivery_tab('workshop')
        self.root.update()
        self.assertTrue(hasattr(dp, 'delivery_toolbox_btn'))
        dp.delivery_toolbox_btn._populate_toolbox_menu()
        self.assertGreaterEqual(int(dp.delivery_toolbox_btn._toolbox_menu.index('end')), 12)

        # 5. 通过动态注册的插件在 Ctrl+K 面板一路唤起实际模块化弹窗
        register_tool_plugin({
            'id': 'custom_phase_o_plugin',
            'title': '动态插件唤起测试（梁挠度独立模块）',
            'short_label': '动态插件测试…',
            'category': '扩展工具',
            'menu_group': '⑦ 扩展实验工具',
            'page': 'resize',
            'handler': 'ui.dialogs.mechanics_tolerance_dialogs:open_beam_deflection_dialog',
            'keywords': 'custom_phase_o_plugin',
        })
        self.view.switch_page('home')
        res = execute_palette_command(self.view, 'custom_phase_o_plugin')
        self.root.update()
        self.assertEqual(self.view.active_page_key, 'resize')
        self.assertIn('max_deflection_mm', res)
        dialogs = [w for w in rp.frame.winfo_children() if isinstance(w, tk.Toplevel)]
        self.assertTrue(dialogs)
        for d in dialogs:
            if d.winfo_exists():
                d.destroy()


if __name__ == '__main__':
    unittest.main()
