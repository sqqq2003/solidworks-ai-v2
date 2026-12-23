# -*- coding: utf-8 -*-
"""UI 重设计与交互增强验证：双射主题色、PillButton 统一、斑马纹、首页仪表盘、通知/报错展开/设置调宽。"""

from __future__ import annotations

import gc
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


@unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'desktop display unavailable')
class UIRedesignPolishTests(unittest.TestCase):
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

    def test_theme_tokens_bijective_for_elevation_shadow_and_stripe(self):
        from ui.desktop import _THEMES, theme_color_map

        l2d = theme_color_map('light', 'dark')
        d2l = theme_color_map('dark', 'light')
        for token in ('SURFACE_ELEVATED', 'SHADOW', 'STRIPE'):
            lv = _THEMES['light'][token]
            dv = _THEMES['dark'][token]
            self.assertNotEqual(lv, dv)
            self.assertEqual(l2d[lv], dv)
            self.assertEqual(d2l[dv], lv)

        # 确保与 SURFACE / SURFACE2 无碰撞，light <-> dark 可完整往返还原
        self.assertNotEqual(_THEMES['light']['SURFACE_ELEVATED'], _THEMES['light']['SURFACE'])
        self.assertNotEqual(_THEMES['light']['SURFACE_ELEVATED'], _THEMES['light']['SURFACE2'])
        self.assertNotEqual(_THEMES['dark']['SURFACE_ELEVATED'], _THEMES['dark']['SURFACE2'])

    def test_pill_button_unification_and_variant_border_sync(self):
        from tkinter import ttk
        from ui.pill_button import PillButton

        sheet_page = self.view.switch_page('sheet')
        self.root.update()
        self.assertIsInstance(sheet_page.reset_lengths_btn, PillButton)

        toolbar_buttons = [w for w in sheet_page.length_toolbar.winfo_children() if isinstance(w, (PillButton, ttk.Button))]
        self.assertEqual(len(toolbar_buttons), 2)
        for btn in toolbar_buttons:
            self.assertIsInstance(btn, PillButton)

        order_page = self.view.switch_page('order')
        self.root.update()
        target_btn = order_page._filter_buttons['review']
        self.assertIsInstance(target_btn, PillButton)
        order_page.set_button_variant(target_btn, 'accent')
        self.assertEqual(target_btn._sw_border, order_page.tokens['ACCENT'])
        order_page.set_button_variant(target_btn, 'chip')
        self.assertEqual(target_btn._sw_border, order_page.tokens['LINE_STRONG'])

    def test_treeview_zebra_striping_across_table_and_pages_and_themes(self):
        from ui.desktop import _THEMES

        # 1. Workbench.table 斑马纹与主题联动
        self.view.state['jobs'].clear()
        for iid in self.view.table.get_children(''):
            self.view.table.delete(iid)
        for i in range(4):
            self.view.table.insert('', 'end', values=('任务', f'part_{i}.dxf', '待复核'), tags=('review',) if i == 1 else ())
        self.view._apply_queue_stripes()
        rows = self.view.table.get_children('')
        self.assertNotIn('stripe', self.view.table.item(rows[0], 'tags'))
        self.assertIn('stripe', self.view.table.item(rows[1], 'tags'))
        self.assertIn('review', self.view.table.item(rows[1], 'tags'))
        self.assertNotIn('stripe', self.view.table.item(rows[2], 'tags'))
        self.assertIn('stripe', self.view.table.item(rows[3], 'tags'))

        # 2. OrderPreflightPage.tree
        order_page = self.view.switch_page('order')
        order_page.load_report({
            'files': [
                {'relative': 'a.dxf', 'format': 'dxf', 'status': 'ok', 'issues': []},
                {'relative': 'b.dxf', 'format': 'dxf', 'status': 'needs_review', 'issues': ['待核对']},
                {'relative': 'c.sldprt', 'format': 'part', 'status': 'ok', 'issues': []},
            ],
            'format_counts': {'dxf': 2, 'dwg': 0, 'part': 1, 'assembly': 0},
            'review_count': 1,
        })
        o_rows = order_page.tree.get_children('')
        self.assertNotIn('stripe', order_page.tree.item(o_rows[0], 'tags'))
        self.assertIn('stripe', order_page.tree.item(o_rows[1], 'tags'))
        self.assertIn('review', order_page.tree.item(o_rows[1], 'tags'))
        self.assertNotIn('stripe', order_page.tree.item(o_rows[2], 'tags'))

        # 3. SheetPipelinePage.tree
        sheet_page = self.view.switch_page('sheet')
        sheet_page._apply_report({
            'candidates': [
                {'profile': 1, 'label': 'P1', 'part_no': 'P1', 'thickness_mm': 2.0, 'bounds_mm': [0, 0, 100, 50]},
                {'profile': 2, 'label': 'P2', 'part_no': 'P2', 'thickness_mm': None, 'bounds_mm': [0, 0, 120, 60]},
                {'profile': 3, 'label': 'P3', 'part_no': 'P3', 'thickness_mm': 3.0, 'bounds_mm': [0, 0, 80, 40]},
            ],
        })
        s_rows = sheet_page.tree.get_children('')
        self.assertNotIn('stripe', sheet_page.tree.item(s_rows[0], 'tags'))
        self.assertIn('stripe', sheet_page.tree.item(s_rows[1], 'tags'))
        self.assertIn('warn', sheet_page.tree.item(s_rows[1], 'tags'))
        self.assertNotIn('stripe', sheet_page.tree.item(s_rows[2], 'tags'))

        # 4. CraftSettingsPage.rules_tree & 主题切换刷新 stripe tag
        craft_page = self.view.switch_page('craft')
        craft_page._populate_ui_from_cfg({
            'bend_rules': [
                {'id': 'r1', 'thickness_mm': 2, 'radius_mm': 1, 'angle_degrees': 90, 'deduction_mm': 3.3, 'confirmed': True, 'source': 'test'},
                {'id': 'r2', 'thickness_mm': 3, 'radius_mm': 1, 'angle_degrees': 90, 'deduction_mm': 5.0, 'confirmed': False, 'source': 'test'},
            ],
            'materials': [{'name': 'Q235', 'density_g_cm3': 7.85, 'default': True}],
        })
        c_rows = craft_page.rules_tree.get_children('')
        self.assertIn('stripe', craft_page.rules_tree.item(c_rows[1], 'tags'))
        self.assertIn('pending', craft_page.rules_tree.item(c_rows[1], 'tags'))

        orig_theme = self.view.theme
        try:
            self.view.set_theme('dark')
            self.root.update()
            self.assertEqual(str(self.view.table.tag_configure('stripe', 'background')), _THEMES['dark']['STRIPE'])
            self.assertEqual(str(order_page.tree.tag_configure('stripe', 'background')), _THEMES['dark']['STRIPE'])
            self.assertEqual(str(sheet_page.tree.tag_configure('stripe', 'background')), _THEMES['dark']['STRIPE'])
            self.assertEqual(str(craft_page.rules_tree.tag_configure('stripe', 'background')), _THEMES['dark']['STRIPE'])

            self.view.set_theme('light')
            self.root.update()
            self.assertEqual(str(self.view.table.tag_configure('stripe', 'background')), _THEMES['light']['STRIPE'])
            self.assertEqual(str(order_page.tree.tag_configure('stripe', 'background')), _THEMES['light']['STRIPE'])
        finally:
            self.view.set_theme(orig_theme)

    def test_home_dashboard_sw_stats_and_recent_3_tasks_update_via_poll(self):
        self.view.switch_page('home')
        self.root.update()
        self.assertTrue(bool(self.view.home_sw_status.cget('text')))
        self.assertTrue(bool(self.view.home_stats_detail.cget('text')))

        self.view.recent_task_summaries = []
        for idx in range(4):
            self.view.running_jobs = [{'kind': 'sheet', 'source': f'part_{idx}.dxf'}]
            self.view.messages.put((
                {
                    'status': 'completed',
                    'results': [{'status': 'analyzed', 'name': f'part_{idx}.dxf', 'events': [{'event': 'analysis', 'profile_count': 1, 'bend_line_count': 0}]}],
                },
                None,
            ))
            self.view.poll()
            self.root.update()

        self.assertEqual(len(self.view.recent_task_summaries), 3)
        self.assertEqual([item['name'] for item in self.view.recent_task_summaries], ['part_3.dxf', 'part_2.dxf', 'part_1.dxf'])
        self.assertEqual(len(self.view.home_recent_list.winfo_children()), 3)

    def test_resizable_settings_panel_maps_sash_and_clamps_width(self):
        self.assertFalse(self.view.settings_open)
        self.assertFalse(self.view.settings_sash.winfo_ismapped())
        self.view.toggle_settings()
        self.root.update()
        self.assertTrue(self.view.settings_open)
        self.assertTrue(self.view.settings_sash.winfo_ismapped())

        self.assertEqual(self.view.set_settings_width(120), 260)
        self.assertEqual(int(self.view.settings.cget('width')), 260)
        self.assertEqual(self.view.set_settings_width(900), 560)
        self.assertEqual(int(self.view.settings.cget('width')), 560)
        self.assertEqual(self.view.set_settings_width(400), 400)
        self.assertEqual(int(self.view.settings.cget('width')), 400)

        self.view.toggle_settings()
        self.root.update()
        self.assertFalse(self.view.settings_open)
        self.assertFalse(self.view.settings_sash.winfo_ismapped())

    def test_inline_expandable_error_detail_toggle(self):
        import tkinter as tk
        from ui.desktop import extract_full_error_detail

        short_row = {'status': 'failed', 'error': 'short error'}
        self.assertIsNone(extract_full_error_detail(short_row))

        long_msg = 'SOLIDWORKS COM Rebuild Failed: ' + ('E' * 420)
        long_row = {'status': 'failed', 'name': 'bad_part.dxf', 'error': long_msg, 'stderr': 'traceback line 1'}
        detail = extract_full_error_detail(long_row)
        self.assertIsNotNone(detail)
        self.assertIn(long_msg, detail)
        self.assertIn('traceback line 1', detail)

        card = self.view.add_message('执行结果 · 失败', '原因：截断摘要', full_error_detail=detail)
        self.root.update()
        # 默认未点击展开时，不应有 Text 子控件
        self.assertFalse(any(isinstance(w, tk.Text) for w in card.winfo_children()))
        toggle_btn = next(w for w in card.winfo_children() if isinstance(w, tk.Button) and w.cget('text') == '展开完整错误 ▾')

        toggle_btn.invoke()
        self.root.update()
        self.assertEqual(toggle_btn.cget('text'), '收起完整错误 ▴')
        err_text = next(w for w in card.winfo_children() if isinstance(w, tk.Text))
        self.assertTrue(err_text.winfo_ismapped())
        self.assertIn(long_msg, err_text.get('1.0', 'end'))

        toggle_btn.invoke()
        self.root.update()
        self.assertEqual(toggle_btn.cget('text'), '展开完整错误 ▾')
        self.assertFalse(err_text.winfo_ismapped())

    def test_task_finished_notification_suppressed_under_pytest_and_runs_when_forced(self):
        self.assertFalse(self.view._notify_task_finished('完成', '测试摘要'))
        with patch('winsound.MessageBeep') as beep:
            ok = self.view._notify_task_finished('完成', '测试摘要', failed=False, force=True)
            self.assertTrue(ok)
            beep.assert_called_once()

    def test_apple_liquid_glass_bijective_palettes_and_pil_renderer(self):
        from ui.apple_ui import HAS_PIL, render_glass_card_image, render_glass_pill_image, render_squircle_logo_image
        from ui.workbench_context import THEME_PALETTES

        for mode in ('light', 'dark'):
            pal = THEME_PALETTES[mode]
            values = [v.upper() for v in pal.values()]
            self.assertEqual(len(values), len(set(values)), f'{mode} 主题存在重复色值，破坏双射！')
            self.assertNotEqual(pal['INK'].upper(), '#000000')
        self.assertEqual(THEME_PALETTES['light']['BG'].upper(), '#EFEFF4')
        self.assertEqual(THEME_PALETTES['light']['ACCENT'].upper(), '#007AFF')
        self.assertEqual(THEME_PALETTES['dark']['BG'].upper(), '#121214')
        self.assertEqual(THEME_PALETTES['dark']['ACCENT'].upper(), '#0A84FF')

        if HAS_PIL:
            for mode, dark in (('light', False), ('dark', True)):
                pal = THEME_PALETTES[mode]
                pill = render_glass_pill_image(
                    120, 36, 18, pal['BTN_BG'], pal['BTN_BG'], pal['BG'],
                    style='primary', dark_mode=dark,
                )
                self.assertEqual(pill.size, (120, 36))
                card = render_glass_card_image(
                    240, 120, 12, pal['SURFACE'], pal['LINE'], pal['BG'],
                    shadow=True, dark_mode=dark,
                )
                self.assertEqual(card.size, (240, 120))
                logo = render_squircle_logo_image(28, dark_mode=dark, parent_bg_hex=pal['NAV'])
                self.assertEqual(logo.size, (28, 28))


if __name__ == '__main__':
    unittest.main()
