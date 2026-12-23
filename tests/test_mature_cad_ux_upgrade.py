# -*- coding: utf-8 -*-
"""Regression and integration tests for mature CAD UX upgrades:
- Live CAD worker progress parsing and bounded_run streaming
- Live SolidWorks session probe & clean-doc guard
- Global status/progress bar, streamlined left dock, SW badge menu, clickable home recent tasks
- Multi-model downstream handoff (all_models), excluded frame cycling, next-pending nav, pre-generate confirmation sheet, canvas shortcuts
- OrderPreflightPage double-click and right-click context menu
"""

from __future__ import annotations

import gc
import importlib.util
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


class HeadlessNewModuleTests(unittest.TestCase):
    def test_new_modules_have_no_top_level_tk_or_com_imports(self):
        targets = [
            _ROOT / 'src' / 'cad_live_progress.py',
            _ROOT / 'src' / 'sw_live_probe.py',
            _ROOT / 'ui' / 'dialogs' / 'sw_session_ready_dialog.py',
            _ROOT / 'ui' / 'dialogs' / 'sheet_dialogs.py',
            _ROOT / 'ui' / 'desktop_result_helpers.py',
            _ROOT / 'ui' / 'pages' / 'sheet_page.py',
            _ROOT / 'ui' / 'pages' / 'order_page.py',
        ]
        blocked = {
            'tkinter': None,
            'tkinter.ttk': None,
            'tkinter.filedialog': None,
            'tkinter.messagebox': None,
            'win32com': None,
            'win32com.client': None,
            'pythoncom': None,
            'solidworks_generator': None,
        }
        with patch.dict(sys.modules, blocked):
            for idx, path in enumerate(targets):
                spec = importlib.util.spec_from_file_location(f'_mature_ux_headless_{idx}', path)
                mod = importlib.util.module_from_spec(spec)
                assert spec.loader is not None
                spec.loader.exec_module(mod)


class LiveProgressAndProbeBackendTests(unittest.TestCase):
    def test_live_progress_tracker_parses_real_9_part_batch_log(self):
        from cad_live_progress import LiveProgressTracker

        tracker = LiveProgressTracker()
        lines = [
            '2026-12-23 17:10:36,599 INFO batch_export: 一键全部导出：图纸=demo.dxf 件数=9（导出 9）折弯线总数=13 输出=D:\\out',
            '2026-12-23 17:10:38,680 INFO solidworks_generator: 生成钣金零件：图纸=D:\\demo.dxf 轮廓=#80 折弯=2 条 板厚=4.000 半径=1.000 角度=90.000 反向=False 释放槽级别=0 输出=D:\\out\\01×1 4mm.SLDPRT',
            '2026-12-23 17:10:46,235 INFO solidworks_generator: 基体法兰创建成功',
            '2026-12-23 17:10:48,437 INFO solidworks_generator: 孔/槽切除完成：32 个轮廓',
            '2026-12-23 17:10:51,109 INFO solidworks_generator: InsertSheetMetal3dBend try #1',
            '2026-12-23 17:10:53,870 INFO solidworks_generator: 展开验证通过',
            '2026-12-23 17:10:54,992 INFO solidworks_generator: 钣金零件已保存：D:\\out\\01×1 4mm.SLDPRT',
            '2026-12-23 17:10:55,187 INFO batch_export: 导出成功 件01_#80 path=D:\\out\\01×1 4mm.SLDPRT auto_bent=True bends=2 16.8s',
        ]
        events = []
        for ln in lines:
            ev = tracker.feed_line(ln)
            if ev is not None:
                events.append(ev)

        self.assertGreaterEqual(len(events), 6)
        self.assertEqual(events[0]['total_parts'], 9)
        last = events[-1]
        self.assertEqual(last['completed_count'], 1)
        self.assertEqual(last['completed_profiles'], [80])
        self.assertEqual(last['last_completed_label'], '件01_#80')
        self.assertAlmostEqual(last['last_completed_elapsed_s'], 16.8, places=2)
        self.assertAlmostEqual(last['fraction'], 1 / 9, places=3)

    def test_bounded_run_streams_stderr_lines_and_execute_job_handles_legacy_runner(self):
        import subprocess
        import project_workbench as pw

        with tempfile.TemporaryDirectory() as tmp:
            seen: list[str] = []
            cmd = [
                sys.executable,
                '-c',
                "import sys, time; sys.stderr.write('L1\\n'); sys.stderr.flush(); time.sleep(0.05); sys.stderr.write('L2'); sys.stderr.flush()",
            ]
            res = pw.bounded_run(cmd, cwd=tmp, timeout=10, on_output_line=seen.append)
            self.assertEqual(res.returncode, 0)
            self.assertEqual(seen, ['L1', 'L2'])

            # Legacy runner that does NOT accept on_output_line must not raise TypeError
            def legacy_runner(command, *, cwd, capture_output, text, encoding, errors, shell, timeout):
                return subprocess.CompletedProcess(command, 0, stdout='{"event":"analysis","profile_count":1,"bend_line_count":0}\n', stderr='')

            dxf = Path(tmp) / 'a.dxf'
            dxf.write_text('0\nEOF\n', encoding='utf-8')
            out_row = pw.execute_job(
                {'kind': 'sheet', 'action': 'analyze', 'source': str(dxf)},
                root=Path(_ROOT),
                runner=legacy_runner,
                on_worker_progress=lambda _ev: None,
            )
            self.assertEqual(out_row['status'], 'analyzed')

    def test_sw_live_probe_offline_states_and_dirty_doc_guard(self):
        from sw_live_probe import close_clean_solidworks_documents, inspect_live_solidworks_session

        s0 = inspect_live_solidworks_session(offline_fixture={'pids': []})
        self.assertEqual(s0['state'], 'not_running')
        self.assertTrue(s0['ready_for_exclusive'])

        s_empty = inspect_live_solidworks_session(offline_fixture={'pids': [1234], 'open_docs': []})
        self.assertEqual(s_empty['state'], 'running_empty')
        self.assertTrue(s_empty['ready_for_exclusive'])

        s_multi = inspect_live_solidworks_session(offline_fixture={'pids': [100, 200]})
        self.assertEqual(s_multi['state'], 'multiple_instances')
        self.assertFalse(s_multi['ready_for_exclusive'])

        clean_fx = {'pids': [1234], 'open_docs': [{'title': 'A.SLDPRT', 'is_dirty': False}, {'title': 'B.SLDASM', 'is_dirty': False}]}
        s_clean = inspect_live_solidworks_session(offline_fixture=clean_fx)
        self.assertFalse(s_clean['ready_for_exclusive'])
        self.assertFalse(s_clean['has_dirty_docs'])
        c_ok = close_clean_solidworks_documents(offline_fixture=clean_fx)
        self.assertTrue(c_ok['ok'])
        self.assertEqual(c_ok['closed'], ['A.SLDPRT', 'B.SLDASM'])

        dirty_fx = {'pids': [1234], 'open_docs': [{'title': 'Saved.SLDPRT', 'is_dirty': False}, {'title': 'Unsaved.SLDPRT', 'is_dirty': True}]}
        s_dirty = inspect_live_solidworks_session(offline_fixture=dirty_fx)
        self.assertTrue(s_dirty['has_dirty_docs'])
        c_blocked = close_clean_solidworks_documents(offline_fixture=dirty_fx)
        self.assertFalse(c_blocked['ok'])
        self.assertEqual(c_blocked['blocked_dirty'], ['Unsaved.SLDPRT'])
        self.assertEqual(c_blocked['closed'], [])

    def test_discover_result_entries_collects_all_batch_models(self):
        from ui.desktop_result_helpers import discover_result_entries

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            paths = []
            for i in range(1, 10):
                p = folder / f'{i:02d}×1 4mm.SLDPRT'
                p.write_bytes(b'mock')
                paths.append(str(p))

            entries = discover_result_entries({
                'status': 'generated_unverified',
                'output_dir': str(folder),
                'batch_model_paths': paths,
            })
            self.assertEqual(entries['model'], str(Path(paths[0]).resolve()))
            self.assertEqual(len(entries['all_models']), 9)


@unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'desktop display unavailable')
class MatureCadUxWorkbenchTests(unittest.TestCase):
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

    def test_global_status_bar_left_dock_and_home_recent_action_buttons(self):
        self.root.geometry('1000x700')
        self.root.update()

        self.assertTrue(self.view.global_status_bar.winfo_ismapped())
        self.assertTrue(self.view.global_queue_btn.winfo_ismapped())
        self.assertTrue(self.view.global_search_btn.winfo_ismapped())
        # Streamlined left dock should not duplicate top-bar page buttons
        self.assertEqual(self.view._rail_buttons, {})
        self.assertTrue(self.view.left_rail.winfo_ismapped())

        # Home recent tasks keep exact 3 direct children while embedding action buttons
        out_dir = Path(self._tmp.name) / 'recent_out'
        out_dir.mkdir()
        self.view.recent_task_summaries = []
        for i in range(4):
            self.view._record_recent_task(
                {'status': 'completed', 'results': [{'status': 'generated_unverified', 'name': f'p{i}.dxf', 'output_dir': str(out_dir)}]},
                [{'status': 'generated_unverified', 'name': f'p{i}.dxf', 'output_dir': str(out_dir)}],
                [{'kind': 'sheet', 'source': f'p{i}.dxf'}],
            )
        self.view._render_home_recent_tasks()
        self.root.update()
        self.assertEqual(len(self.view.home_recent_list.winfo_children()), 3)
        first_row = self.view.home_recent_list.winfo_children()[0]
        self.assertTrue(any('打开目录' in str(getattr(w, 'cget', lambda _k: '')('text')) for w in first_row.winfo_children()))

        # Theme round-trip keeps global status bar consistent
        from ui.workbench_context import THEME_PALETTES
        orig = self.view.theme
        self.view.set_theme('dark')
        self.root.update()
        self.assertEqual(self.view.global_status_bar.cget('bg'), THEME_PALETTES['dark']['NAV'])
        self.view.set_theme(orig)

    def test_sheet_multi_model_handoff_excluded_frames_shortcuts_and_live_progress(self):
        dxf = Path(self._tmp.name) / 'multi_with_frame.dxf'
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
        msp.add_lwpolyline([(300, 0), (500, 0), (500, 100), (300, 100)], close=True)
        msp.add_line((50, 0), (50, 100), dxfattribs={'linetype': 'DASHED'})
        doc.saveas(dxf)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))

        # Mark one contour as text_frame -> excluded frames button shows up & cycles to it
        profs = [int(c['profile']) for c in sp._candidates]
        sp.set_part_text_frame(profs[1], True)
        self.root.update()
        self.assertTrue(sp.excluded_frames_btn.winfo_ismapped())
        self.assertIn('排除 1 框', sp.excluded_frames_btn.cget('text'))
        jumped = sp.cycle_excluded_text_frames()
        self.assertEqual(jumped, profs[1])
        self.assertTrue(sp._frame_toolbar_open)

        # Navigation & keyboard shortcuts
        nxt = sp.step_part_selection(1)
        self.assertIsNotNone(nxt)
        pending_target = sp.jump_to_next_pending_part()
        self.assertIsNotNone(pending_target)
        sp.zoom_by(2.0)
        self.assertGreater(sp._zoom, 1.5)
        self.assertTrue(bool(sp.canvas.bind('<Double-Button-2>')))
        sp.canvas.focus_force()
        self.root.update()
        sp.canvas.event_generate('<KeyPress-f>')
        self.root.update()
        self.assertAlmostEqual(sp._zoom, 1.0, places=3)

        # Live generation progress updates button, tree, and canvas state
        sp.on_generation_started(9)
        self.assertEqual(str(sp.generate_btn.cget('state')), 'disabled')
        self.assertIn('0/9', sp.generate_btn.cget('text'))
        sp.on_live_generation_progress({
            'total_parts': 9,
            'current_index': 2,
            'completed_count': 1,
            'current_profile': profs[1],
            'stage': '三维自动折弯',
            'headline': '第 2/9 件 · 02×1 4mm.SLDPRT · 三维自动折弯',
            'completed_profiles': [profs[0]],
            'last_completed_elapsed_s': 9.8,
        })
        self.assertIn('2/9', sp.generate_btn.cget('text'))
        self.assertIn(profs[0], sp._live_completed_profiles)

        # Multi-model result bar forwards ALL models to delivery & batch resize
        folder = Path(self._tmp.name) / 'batch_models'
        folder.mkdir()
        models = []
        for i in range(1, 5):
            mp = folder / f'{i:02d}×1 4mm.SLDPRT'
            mp.write_bytes(b'mock')
            models.append(str(mp))

        nav_calls = []
        with patch.object(sp.ctx, 'navigate', side_effect=lambda k, p=None: nav_calls.append((k, p))):
            sp.show_generation_result(
                '完成',
                '已生成 4 件',
                entries={'model': models[0], 'all_models': models},
                output_dir=str(folder),
                open_file_cb=lambda _p: None,
                open_folder_cb=lambda _p: None,
            )
            self.root.update()
            self.assertEqual(sp.generate_btn.cget('text'), '生成 3D 钣金模型')
            btn_map = {str(w.cget('text')): w for w in sp._result_actions_widgets if hasattr(w, 'cget')}
            self.assertIn('打开模型 (4件) ▾', btn_map)
            btn_map['送去一键出图 (4件) →'].invoke()
            btn_map['送去模型改型 (4件) →'].invoke()

        self.assertEqual(nav_calls[0], ('delivery', {'models': models}))
        self.assertEqual(nav_calls[1], ('resize', {'models': models, 'submode': 'batch_part'}))

    def test_order_page_double_click_routes_by_file_type(self):
        base = Path(self._tmp.name) / 'order_dbl'
        base.mkdir()
        dxf = base / 'plate.dxf'
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
        doc.saveas(dxf)
        asm = base / 'line.SLDASM'
        asm.write_bytes(b'mock')

        op = self.view.switch_page('order')
        op.load_report({
            'order_folder': str(base),
            'files': [
                {'relative': 'plate.dxf', 'path': str(dxf), 'format': 'dxf', 'status': 'ok', 'issues': []},
                {'relative': 'line.SLDASM', 'path': str(asm), 'format': 'assembly', 'status': 'ok', 'issues': []},
            ],
            'format_counts': {'dxf': 1, 'dwg': 0, 'part': 0, 'assembly': 1},
            'review_count': 0,
        })
        op.tree.selection_set('0')
        with patch.object(op, 'send_to_sheet') as to_sheet:
            op._on_tree_double_click(None)
            to_sheet.assert_called_once()
        op.tree.selection_set('1')
        with patch.object(op, 'send_to_delivery') as to_deliv:
            op._on_tree_double_click(None)
            to_deliv.assert_called_once()

    def test_pre_generate_dialog_auto_confirms_pending_length_and_submits(self):
        dxf = Path(self._tmp.name) / 'pre_confirm_demo.dxf'
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
        doc.saveas(dxf)

        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.write_bytes(b'stub')
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        first_prof = int(sp._candidates[0]['profile'])
        sp.set_explicit_thickness('3.0')
        sp.output_var.set(str(Path(self._tmp.name) / 'pre_confirm_out'))
        sp.selected_profile = first_prof
        sp._show_length(first_prof)
        sp.length_var.set('240')
        self.assertNotIn(first_prof, sp.confirmed_lengths)
        sp.confirmed_var.set(False)
        sp._allow_pre_confirm_dialog_in_test = True

        before_tops = {w for w in self.root.winfo_children() if w.winfo_class() == 'Toplevel'}

        def _press_enter_in_modal():
            new_tops = [
                w for w in sp.frame.winfo_children()
                if w.winfo_class() == 'Toplevel' and w.winfo_exists()
            ]
            if not new_tops:
                new_tops = [
                    w for w in self.root.winfo_children()
                    if w.winfo_class() == 'Toplevel' and w not in before_tops and w.winfo_exists()
                ]
            if new_tops:
                new_tops[-1].event_generate('<Return>')

        sp.frame.after(80, _press_enter_in_modal)
        captured = []
        with patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showwarning') as warn, \
                patch('tkinter.messagebox.showerror') as err:
            sp.generate_selected()
            warn.assert_not_called()
            err.assert_not_called()

        self.assertTrue(sp.confirmed_var.get())
        self.assertIn(first_prof, sp.confirmed_lengths)
        self.assertEqual(len(captured), 1)

    def test_sw_session_ready_dialog_fast_path_and_auto_close_clean_docs(self):
        import tkinter as tk
        from ui.dialogs.sw_session_ready_dialog import ensure_sw_ready_for_exclusive_job
        from ui.pill_button import PillButton
        from ui.workbench_context import THEME_PALETTES

        tokens = THEME_PALETTES['light']

        # Fast path: ready immediately with zero dialog
        ready_ok = ensure_sw_ready_for_exclusive_job(
            self.root,
            tokens=tokens,
            family=self.view.family,
            probe_fn=lambda: {'state': 'not_running', 'ready_for_exclusive': True, 'open_docs': [], 'has_dirty_docs': False},
        )
        self.assertTrue(ready_ok)

        # Clean open docs: clicking "自动关闭已保存文档并继续" calls close_fn and returns True
        closed_calls = []
        state_box = {'closed': False}

        def _probe():
            if state_box['closed']:
                return {'state': 'running_empty', 'ready_for_exclusive': True, 'open_docs': [], 'has_dirty_docs': False}
            return {
                'state': 'running_with_docs',
                'ready_for_exclusive': False,
                'open_docs': [{'title': 'A.SLDPRT', 'is_dirty': False}],
                'has_dirty_docs': False,
            }

        def _close():
            closed_calls.append(True)
            state_box['closed'] = True
            return {'ok': True, 'closed': ['A.SLDPRT'], 'remaining': []}

        before_tops = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}

        def _click_auto_close():
            def _walk(w):
                yield w
                for ch in w.winfo_children():
                    yield from _walk(ch)

            new_tops = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel) and w not in before_tops and w.winfo_exists()]
            if not new_tops:
                return
            for widget in _walk(new_tops[-1]):
                if isinstance(widget, PillButton) and widget.cget('text') == '自动关闭已保存文档并继续':
                    widget.invoke()
                    return

        self.root.after(80, _click_auto_close)
        ok = ensure_sw_ready_for_exclusive_job(
            self.root,
            tokens=tokens,
            family=self.view.family,
            probe_fn=_probe,
            close_fn=_close,
            initial_state=_probe(),
        )
        self.assertTrue(ok)
        self.assertEqual(len(closed_calls), 1)

    def test_app_window_icon_and_pill_parent_bg_resolution(self):
        from ui.apple_ui import HAS_PIL, render_app_window_icon_image
        from ui.workbench_context import THEME_PALETTES

        if HAS_PIL:
            icon = render_app_window_icon_image(32)
            self.assertIsNotNone(icon)
            self.assertEqual(icon.size, (32, 32))
            self.assertEqual(icon.mode, 'RGBA')
            # 透明圆角四角 + 中央非黑蓝色 Squircle
            self.assertEqual(icon.getpixel((0, 0))[3], 0)
            cx_px = icon.getpixel((16, 16))
            self.assertGreater(cx_px[3], 200)
            self.assertGreater(cx_px[2], 120)

        # top_nav_track 中的胶囊按钮必须读取玻璃轨道真实底色 NAV_TRACK，而不是外层 NAV
        nav_btn = self.view.nav_buttons['home']
        self.assertEqual(nav_btn._resolve_parent_bg().upper(), THEME_PALETTES[self.view.theme]['NAV_TRACK'].upper())

    def test_window_geometry_persistence_roundtrip(self):
        import json
        import user_settings
        from ui.desktop import _parse_valid_geometry
        from ui.workbench_context import WorkbenchContext

        self.assertIsNone(_parse_valid_geometry('bad', 1920, 1080))
        self.assertIsNone(_parse_valid_geometry('500x400+10+10', 1920, 1080))
        self.assertIsNone(_parse_valid_geometry('1200x800+5000+10', 1920, 1080))
        self.assertEqual(_parse_valid_geometry('1280x820+40+40', 1920, 1080), '1280x820+40+40')

        cfg_file = Path(self._tmp.name) / 'geom_settings.json'
        cfg_file.write_text(json.dumps({'drawing': {'sheet': 'A2'}}), encoding='utf-8')
        with patch.object(user_settings, 'settings_path', return_value=cfg_file):
            ctx = WorkbenchContext(root=_ROOT)
            ctx.window_geometry = '1280x820+50+60'
            ctx.window_zoomed = True
            self.assertTrue(ctx.save_preferences())

            saved = json.loads(cfg_file.read_text(encoding='utf-8'))
            self.assertEqual(saved['drawing'], {'sheet': 'A2'})
            self.assertEqual(saved['workbench']['window_geometry'], '1280x820+50+60')
            self.assertTrue(saved['workbench']['window_zoomed'])

            ctx2 = WorkbenchContext(root=_ROOT)
            ctx2.detect_and_load_defaults()
            self.assertEqual(ctx2.window_geometry, '1280x820+50+60')
            self.assertTrue(ctx2.window_zoomed)

    def test_order_page_bottom_actions_no_clipping_at_1000_and_1280(self):
        # Fresh Home composer must stay compact (never wrapped to height=6 during early layout)
        self.view.switch_page('home')
        self.root.geometry('1280x820')
        self.root.update()
        self.assertLess(self.view.composer.winfo_height(), 90, f'composer bloated on fresh launch: {self.view.composer.winfo_height()}')

        op = self.view.switch_page('order')
        all_btns = (
            op.start_btn, op.save_btn, op.convert_dwg_btn, op.clone_master_btn,
            op.handoff_sheet_btn, op.handoff_resize_btn, op.handoff_delivery_btn,
            op.open_folder_btn, op.view_dxf_btn, op.preview_3d_btn, op.find_similar_btn,
            op.handoff_all_delivery_btn, op.handoff_batch_resize_btn, op.batch_props_btn, op.batch_rename_btn,
            op.prepare_relink_btn, op.apply_relink_btn, op.register_master_btn,
            op.interference_btn, op.diag_asm_btn,
        )
        for geom in ('1000x700', '1280x820'):
            self.root.geometry(geom)
            self.root.update()
            for btn in all_btns:
                row = btn.master
                self.assertTrue(btn.winfo_ismapped(), f'{btn.cget("text")} not mapped at {geom}')
                row_right = row.winfo_rootx() + row.winfo_width()
                btn_right = btn.winfo_rootx() + btn.winfo_width()
                self.assertLessEqual(btn_right, row_right + 1, f'{btn.cget("text")} clipped at {geom}: {btn_right} > {row_right}')

    def test_queue_window_layout_no_clipping(self):
        self.view.show_queue()
        self.root.update()
        qw = self.view.queue_window
        qw.update_idletasks()
        qw.update()
        qw_bottom = qw.winfo_rooty() + qw.winfo_height()
        start_bottom = self.view.start_button.winfo_rooty() + self.view.start_button.winfo_height()
        self.assertLessEqual(start_bottom, qw_bottom + 2, f'start_button clipped: {start_bottom} > {qw_bottom}')
        self.assertTrue(self.view.stop_button.winfo_ismapped())
        self.assertTrue(self.view.clear_button.winfo_ismapped())
        qw.withdraw()

    def test_sheet_responsive_toolbar_and_promote_likely_text_frames(self):
        dxf = Path(self._tmp.name) / 'two_bent_frames.dxf'
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        # Two bent sheet parts that contain text -> detected as text_frame=True by default
        for offset in (0, 320):
            msp.add_lwpolyline([(offset, 0), (offset + 240, 0), (offset + 240, 120), (offset, 120)], close=True)
            msp.add_line((offset + 80, 0), (offset + 80, 120), dxfattribs={'linetype': 'DASHED'})
            msp.add_text('PART FRAME t=4mm', dxfattribs={'insert': (offset + 20, 60)})
        doc.saveas(dxf)

        self.root.geometry('1280x820')
        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        self.assertEqual(len(sp._likely_sheet_text_frames()), 2)

        # Open parts drawer and verify fit_btn stays mapped & unclipped inside rhead
        sp.parts_toggle.invoke()
        self.root.update()
        self.assertTrue(sp.fit_btn.winfo_ismapped())
        rhead = sp.fit_btn.master
        self.assertLessEqual(sp.fit_btn.winfo_rootx() + sp.fit_btn.winfo_width(), rhead.winfo_rootx() + rhead.winfo_width() + 2)

        # One-click promote both likely sheet frames to real parts, then Ctrl+Z reverts both
        promoted = sp.promote_likely_text_frames_to_parts()
        self.assertEqual(promoted, 2)
        self.assertEqual(len(sp._likely_sheet_text_frames()), 0)
        self.assertEqual(len(sp.checked_labels), 2)

        sp.undo_sheet_edit()
        self.assertEqual(len(sp._likely_sheet_text_frames()), 2)
        self.assertEqual(len(sp.checked_labels), 0)

    def test_environment_dialog_status_chips_and_direct_text_contract(self):
        import tkinter as tk
        for mode in ('light', 'dark'):
            self.view.set_theme(mode)
            self.root.update()
            self.view.show_environment()
            self.root.update()
            win = next(w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel) and w.title() == '环境与版本')
            # Direct tk.Text contract
            direct_text = next(w for w in win.winfo_children() if isinstance(w, tk.Text))
            self.assertIn('模拟测试', direct_text.get('1.0', 'end'))
            # Status chips
            self.assertEqual(set(win._env_status_chips.keys()), {'sw', 'dwg', 'tpl', 'worker'})
            win.destroy()


if __name__ == '__main__':
    unittest.main()
