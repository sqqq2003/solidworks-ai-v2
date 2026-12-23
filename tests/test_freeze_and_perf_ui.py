# -*- coding: utf-8 -*-
"""UI 主线程性能、Liquid Glass 防抖/缓存、模态弹窗防假死与异步化回归测试。"""

from __future__ import annotations

import ast
import gc
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(_ROOT), str(_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _tk_usable() -> bool:
    if os.name != 'nt' and not os.environ.get('DISPLAY'):
        return False
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.update()
        r.destroy()
        return True
    except Exception:
        return False


class UIFreezeAndPerfHeadlessTests(unittest.TestCase):
    def test_zero_top_level_tk_or_com_imports_in_updated_ui_modules(self) -> None:
        forbidden = {'tkinter', 'win32com', 'pythoncom', 'win32api'}
        targets = [
            _ROOT / 'ui' / 'apple_ui.py',
            _ROOT / 'ui' / 'dialogs' / 'sheet_bend_confirm_dialog.py',
            _ROOT / 'ui' / 'dialogs' / 'mobilizer_dialogs.py',
            _ROOT / 'ui' / 'dialogs' / 'delivery_quality_dialogs.py',
        ]
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split('.', 1)[0], forbidden, str(path))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split('.', 1)[0], forbidden, str(path))


@unittest.skipUnless(_tk_usable(), 'desktop Tk runtime unavailable')
class UIFreezeAndPerfTkTests(unittest.TestCase):
    def setUp(self) -> None:
        import tkinter as tk
        from desktop_ui import Workbench
        import user_settings

        os.environ['SW_AI_SILENT_NOTIFY'] = '1'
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
            if self.view is not None:
                delivery = getattr(self.view, 'pages', {}).get('delivery')
                if delivery is not None:
                    delivery._preview_photo = None
                    delivery._preview_modal_photo = None
                try:
                    self.view.close()
                except Exception:
                    try:
                        self.root.destroy()
                    except Exception:
                        pass
            self.view = None
            self.root = None
            gc.collect()

        self.addCleanup(_cleanup)

    def test_pill_button_noop_configure_zero_redraw_and_hover_photo_cache(self) -> None:
        from PIL import ImageTk
        from ui.pill_button import PillButton

        btn = self.view.generate_button
        self.assertIsInstance(btn, PillButton)
        self.root.update()

        # 重复同值 configure（如 busy 期间重复设为 disabled / normal）必须零重绘
        cur_state = str(btn.cget('state'))
        cur_bg = str(btn.cget('bg'))
        with patch.object(PillButton, '_redraw', wraps=btn._redraw) as spy:
            for _ in range(10):
                btn.configure(state=cur_state)
                btn.configure(bg=cur_bg)
            self.assertEqual(spy.call_count, 0)

        # Hover 预热一次后，连续 20 次 <Enter>/<Leave> 命中实例级 PhotoImage 缓存（零 PhotoImage 分配）
        btn.event_generate('<Enter>')
        self.root.update_idletasks()
        btn.event_generate('<Leave>')
        self.root.update_idletasks()

        photo_count = [0]
        orig_init = ImageTk.PhotoImage.__init__

        def counted_init(s, *a, **kw):
            photo_count[0] += 1
            return orig_init(s, *a, **kw)

        with patch.object(ImageTk.PhotoImage, '__init__', counted_init):
            for _ in range(20):
                btn.event_generate('<Enter>')
                self.root.update_idletasks()
                btn.event_generate('<Leave>')
                self.root.update_idletasks()
        self.assertEqual(photo_count[0], 0)

    def test_busy_poll_triggers_zero_pill_redraws(self) -> None:
        from ui.pill_button import PillButton

        self.view.state['busy'] = True
        self.addCleanup(self.view.state.__setitem__, 'busy', False)

        redraws = [0]
        orig_redraw = PillButton._redraw

        def counted(btn_self):
            redraws[0] += 1
            return orig_redraw(btn_self)

        with patch.object(PillButton, '_redraw', counted):
            for _ in range(10):
                self.view.poll()
            self.root.update_idletasks()
        self.assertEqual(redraws[0], 0)

    def test_theme_switch_skips_hidden_pages_and_cuts_redraw_storm(self) -> None:
        import ui.apple_ui as apple_ui
        from ui.pill_button import PillButton

        for pk in ('order', 'sheet', 'resize', 'delivery', 'craft', 'home'):
            self.view.switch_page(pk)
            self.root.update()
        self.view.switch_page('sheet')
        self.root.update()

        pill_calls = [0]
        card_calls = [0]
        orig_pill = PillButton._redraw
        orig_card = apple_ui.render_glass_card_image

        def count_pill(s):
            pill_calls[0] += 1
            return orig_pill(s)

        def count_card(*a, **kw):
            card_calls[0] += 1
            return orig_card(*a, **kw)

        orig_theme = self.view.theme
        try:
            with patch.object(PillButton, '_redraw', count_pill), \
                    patch.object(apple_ui, 'render_glass_card_image', count_card):
                self.view.set_theme('dark' if orig_theme == 'light' else 'light')
                self.root.update()
            # 优化前切主题触发 1,790 次 PillButton._redraw 与 38 次 glass card 重建；
            # 优化后合并 configure + 跳过 5 个隐藏页，应大幅下降！
            self.assertLess(pill_calls[0], 220, f'Theme switch PillButton._redraw still too high: {pill_calls[0]}')
            self.assertLess(card_calls[0], 20, f'Theme switch rendered hidden glass cards: {card_calls[0]}')

            # 切到隐藏页时应自动懒补绘且无 TclError
            self.view.switch_page('delivery')
            self.root.update()
            self.assertEqual(self.view.pages['delivery'].frame.cget('bg'), self.root.cget('bg'))
        finally:
            self.view.set_theme(orig_theme)
            self.root.update()

    def test_glass_bg_debounces_rapid_resizes_and_cleans_up_on_destroy(self) -> None:
        import tkinter as tk
        import ui.apple_ui as apple_ui

        win = tk.Toplevel(self.root)
        win.geometry('500x360')
        card = tk.Frame(win, bg='#EFEFF4', padx=14, pady=10)
        card.pack(fill='both', expand=True, padx=10, pady=10)

        card_calls = [0]
        orig_card = apple_ui.render_glass_card_image

        def count_card(*a, **kw):
            card_calls[0] += 1
            return orig_card(*a, **kw)

        with patch.object(apple_ui, 'render_glass_card_image', count_card):
            apple_ui.attach_glass_bg(
                card,
                radius=12,
                fill_getter=lambda: '#FFFFFF',
                border_getter=lambda: '#E6E6EC',
                parent_bg_getter=lambda: '#EFEFF4',
            )
            win.update()
            first_count = card_calls[0]
            self.assertGreaterEqual(first_count, 1)

            card_calls[0] = 0
            # 连续 8 次快速 Resize（无 35ms 停顿）应被防抖合并，销毁时不残留异常回调
            for i in range(8):
                win.geometry(f'{500 + (i % 2) * 120}x{360 + (i % 2) * 80}')
                win.update_idletasks()
            self.assertEqual(card_calls[0], 0)
            win.destroy()
            self.root.update()

    def test_modal_dialog_transient_is_toplevel_and_releases_grab_cleanly(self) -> None:
        from ui.dialogs.sheet_bend_confirm_dialog import SheetBendConfirmDialog
        from ui.workbench_context import THEME_PALETTES

        sp = self.view.switch_page('sheet')
        self.root.update()
        pending = [{
            'label': '件1_#1',
            'profile': 1,
            'part_no': 'P1',
            'thickness_mm': 5.0,
            'thickness_source': '图面',
            'thickness_origin': '图面识别',
            'radius_mm': 1.0,
            'angle_degrees': 90.0,
            'direction': 'normal',
            'bend_count': 1,
            'rule_status': 'missing_rule',
            'error': '本厂扣除表未覆盖',
        }]
        dlg = SheetBendConfirmDialog(
            sp.frame,
            pending_rows=pending,
            tokens=THEME_PALETTES['light'],
            ctx=self.view.ctx,
            modal=True,
        )
        self.root.update()
        # transient 必须指向顶层窗口而非子 Frame
        self.assertEqual(str(dlg.window.transient()), str(self.root))
        self.assertEqual(dlg.window.grab_current(), dlg.window)
        dlg.cancel()
        self.root.update()
        self.assertIsNone(self.root.grab_current())

    def test_resize_page_cad_lock_helpers_and_sheet_chip_reuse(self) -> None:
        rp = self.view.switch_page('resize')
        self.root.update()
        self.assertTrue(hasattr(rp, '_try_acquire_cad_lock'))
        self.assertTrue(hasattr(rp, '_release_cad_lock'))
        self.assertTrue(rp._try_acquire_cad_lock('单测锁验证'))
        self.assertTrue(rp.is_busy())
        rp._release_cad_lock()
        self.assertFalse(rp.is_busy())

        # SheetPipelinePage 重复刷新同芯片列表不重建 PillButton
        sp = self.view.switch_page('sheet')
        self.root.update()
        sp._rebuild_thickness_chips(None)
        before_ids = [id(w) for w in sp.part_thk_chip_frame.winfo_children()]
        self.assertGreaterEqual(len(before_ids), 3)
        sp._rebuild_thickness_chips(None)
        after_ids = [id(w) for w in sp.part_thk_chip_frame.winfo_children()]
        self.assertEqual(before_ids, after_ids)

    def test_sync_active_solidworks_doc_async_when_live_and_sync_when_offline(self) -> None:
        # 1) offline_fixture 保持同步返回
        res_off = self.view.sync_active_solidworks_doc(offline_fixture={
            'connected': True,
            'title': '模拟总装.SLDASM',
            'path': '',
            'doc_type': 'assembly',
        })
        self.assertEqual(res_off.get('mode'), 'offline_fixture')
        self.assertEqual(res_off.get('title'), '模拟总装.SLDASM')
        self.assertFalse(bool(res_off.get('async_pending')))

        # 2) live 路径在后台线程运行，绝不阻塞主线程
        caller_threads: list[int] = []
        main_tid = threading.get_ident()

        def fake_live_read(*_a, **_kw):
            caller_threads.append(threading.get_ident())
            return {'connected': False, 'has_active_doc': False, 'reason': '模拟未运行 SW'}

        with patch('sw_active_doc_bridge.read_active_solidworks_document', side_effect=fake_live_read), \
                patch('tkinter.messagebox.showinfo'):
            res_live = self.view.sync_active_solidworks_doc()
            self.assertTrue(res_live.get('async_pending'))
            deadline = time.monotonic() + 3.0
            while getattr(self.view, '_sw_doc_syncing', False) and time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.02)
        self.assertEqual(len(caller_threads), 1)
        self.assertNotEqual(caller_threads[0], main_tid)

    @unittest.skipUnless(os.name == 'nt', 'WM_DROPFILES requires Windows')
    def test_windows_file_drop_fast_path_delivers_unicode_paths(self) -> None:
        import ctypes as ct
        from ctypes import wintypes as wt
        import struct

        self.assertIsNotNone(self.view.file_drop)
        kernel = ct.windll.kernel32
        kernel.GlobalAlloc.argtypes = (wt.UINT, ct.c_size_t)
        kernel.GlobalAlloc.restype = wt.HGLOBAL
        kernel.GlobalLock.argtypes = (wt.HGLOBAL,)
        kernel.GlobalLock.restype = ct.c_void_p
        kernel.GlobalUnlock.argtypes = (wt.HGLOBAL,)
        user = ct.windll.user32
        user.SendMessageW.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
        user.SendMessageW.restype = ct.c_ssize_t

        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            dxf = folder / '滚筒钣金_测试.dxf'
            dxf.write_bytes(b'0\nEOF\n')
            names = (str(dxf) + '\0\0').encode('utf-16-le')
            data = struct.pack('<IiiII', 20, 0, 0, 0, 1) + names
            handle = kernel.GlobalAlloc(0x42, len(data))
            self.assertTrue(handle)
            mem = kernel.GlobalLock(handle)
            self.assertTrue(mem)
            ct.memmove(mem, data, len(data))
            kernel.GlobalUnlock(handle)
            with patch.object(self.view, 'switch_page') as switch_page:
                user.SendMessageW(self.view.composer.winfo_id(), 0x0233, handle, 0)
                self.root.update()
            switch_page.assert_called_once_with('sheet', {'source': str(dxf.resolve())})

    def test_theme_roundtrip_visible_pill_buttons_consistent_on_home_and_sheet(self) -> None:
        """首页与钣金页经历 light -> dark -> light 切换后，所有可见 PillButton 的
        dark_mode、表面底色、文字色及禁用底色均必须严格匹配当前主题（不出现旧闭包或双重重映射）。"""
        from ui.pill_button import PillButton
        from ui.workbench_context import THEME_PALETTES

        def collect_visible_pills(root_w):
            found = []
            stack = [root_w]
            while stack:
                w = stack.pop()
                if isinstance(w, PillButton):
                    if w.winfo_ismapped() and w._sw_surface.winfo_width() >= 2 and w._sw_surface.winfo_height() >= 2:
                        found.append(w)
                    continue
                try:
                    stack.extend(w.winfo_children())
                except Exception:
                    pass
            return found

        def assert_all_visible_pills_match(theme_name: str, label: str) -> int:
            palette = THEME_PALETTES[theme_name]
            expect_dark = (theme_name == 'dark')
            pills = collect_visible_pills(self.root)
            self.assertGreater(len(pills), 5, f'{label}: 应存在可见 PillButton')
            for btn in pills:
                bg_key = btn._sw_last_bg_key
                self.assertIsNotNone(bg_key, f'{label}: 按钮 {btn.cget("text")!r} 尚未完成绘制')
                self.assertEqual(
                    bg_key[10],
                    expect_dark,
                    f'{label}: 按钮 {btn.cget("text")!r} dark_mode={bg_key[10]} 应为 {expect_dark}',
                )
                surface_bg = str(btn._sw_surface.cget('bg')).upper()
                master_bg = str(btn.master.cget('bg')).upper()
                self.assertEqual(
                    surface_bg,
                    master_bg,
                    f'{label}: 按钮 {btn.cget("text")!r} _sw_surface bg={surface_bg} != master bg={master_bg}',
                )
                self.assertIsNotNone(btn._sw_text_item, f'{label}: 按钮 {btn.cget("text")!r} 缺少文字图元')
                text_fill = str(btn._sw_surface.itemcget(btn._sw_text_item, 'fill')).upper()
                if str(btn.cget('state')) != 'disabled':
                    btn_fg = str(btn.cget('fg')).upper()
                    self.assertEqual(
                        text_fill,
                        btn_fg,
                        f'{label}: 按钮 {btn.cget("text")!r} 文字 fill={text_fill} != fg={btn_fg}',
                    )
                else:
                    self.assertEqual(
                        text_fill,
                        palette['INK3'].upper(),
                        f'{label}: 禁用按钮 {btn.cget("text")!r} 文字 fill={text_fill} != INK3={palette["INK3"]}',
                    )
                    if not getattr(btn, '_sw_quiet', False):
                        self.assertEqual(
                            bg_key[3],
                            palette['SURFACE3'].upper(),
                            f'{label}: 禁用按钮 {btn.cget("text")!r} 底色={bg_key[3]} != SURFACE3={palette["SURFACE3"]}',
                        )
            return len(pills)

        # 预加载钣金页后再回首页，同时验证可见页直接重绘与隐藏页 <Map> 懒重绘
        self.view.switch_page('sheet')
        self.root.update()
        self.view.switch_page('home')
        self.root.update()

        self.view.set_theme('dark')
        self.root.update()
        assert_all_visible_pills_match('dark', 'home light->dark')

        self.view.switch_page('sheet')
        self.root.update()
        assert_all_visible_pills_match('dark', 'sheet mapped in dark')

        self.view.set_theme('light')
        self.root.update()
        assert_all_visible_pills_match('light', 'sheet dark->light')

        self.view.set_theme('dark')
        self.root.update()
        assert_all_visible_pills_match('dark', 'sheet light->dark')

        self.view.set_theme('light')
        self.root.update()
        assert_all_visible_pills_match('light', 'sheet dark->light 2')

        self.view.switch_page('home')
        self.root.update()
        assert_all_visible_pills_match('light', 'home mapped back in light')


if __name__ == '__main__':
    unittest.main()
