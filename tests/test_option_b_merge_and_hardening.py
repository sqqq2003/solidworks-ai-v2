# -*- coding: utf-8 -*-
"""方案 B 深度合并与可靠性/安全修复回归测试。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import ezdxf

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


class OptionBBackendTests(unittest.TestCase):
    def test_default_output_root_env_override_and_context_resolve(self):
        from ui.workbench_context import WorkbenchContext, default_output_root
        import user_settings

        with tempfile.TemporaryDirectory() as tmp:
            custom_root = Path(tmp) / 'custom-out'
            with patch.dict(os.environ, {'SOLIDWORKS_AI_OUTPUT_ROOT': str(custom_root)}, clear=False):
                self.assertEqual(default_output_root(), custom_root)
                self.assertEqual(default_output_root('出图测试'), custom_root / '出图测试')
                ctx = WorkbenchContext(root=_ROOT)
                self.assertEqual(ctx.output_parent, str(custom_root))
                self.assertEqual(ctx.resolve_output_dir('图纸转模型'), custom_root / '图纸转模型')

            clean_env = {k: v for k, v in os.environ.items() if k != 'SOLIDWORKS_AI_OUTPUT_ROOT'}
            fake_drive = Path(tmp) / 'fake-d'
            fake_drive.mkdir()
            with patch.dict(os.environ, clean_env, clear=True), patch('workbench_state._preferred_data_drive', return_value=fake_drive):
                self.assertEqual(default_output_root(), fake_drive / 'SolidWorksAI导出')
                self.assertEqual(default_output_root('图纸转模型'), fake_drive / 'SolidWorksAI导出' / '图纸转模型')

            fake_home = Path(tmp) / 'no-desktop-home'
            fake_home.mkdir()
            with patch.dict(os.environ, clean_env, clear=True), \
                    patch('workbench_state._preferred_data_drive', return_value=None), \
                    patch('workbench_state.Path.home', return_value=fake_home):
                self.assertEqual(default_output_root(), fake_home / 'SolidWorksAI-Output')
                (fake_home / 'Desktop').mkdir()
                self.assertEqual(default_output_root('出图测试'), fake_home / 'Desktop' / 'text' / '出图测试')

            # 旧版 Desktop\text 自动迁移至 D 盘，用户主动选择的其他目录保持不变
            legacy_dir = fake_home / 'Desktop' / 'text'
            legacy_dir.mkdir(parents=True, exist_ok=True)
            user_dir = Path(tmp) / 'my-custom-export'
            user_dir.mkdir()
            with patch.dict(os.environ, clean_env, clear=True), \
                    patch('workbench_state._preferred_data_drive', return_value=fake_drive), \
                    patch('ui.workbench_context.Path.home', return_value=fake_home), \
                    patch.object(user_settings, 'load_settings', return_value={'workbench': {'output_parent': str(legacy_dir)}}):
                ctx_migrated = WorkbenchContext(root=_ROOT)
                ctx_migrated.detect_and_load_defaults()
                self.assertEqual(ctx_migrated.output_parent, str(fake_drive / 'SolidWorksAI导出'))
            with patch.dict(os.environ, clean_env, clear=True), \
                    patch('workbench_state._preferred_data_drive', return_value=fake_drive), \
                    patch('ui.workbench_context.Path.home', return_value=fake_home), \
                    patch.object(user_settings, 'load_settings', return_value={'workbench': {'output_parent': str(user_dir)}}):
                ctx_custom = WorkbenchContext(root=_ROOT)
                ctx_custom.detect_and_load_defaults()
                self.assertEqual(ctx_custom.output_parent, str(user_dir.resolve()))

    def test_task_history_persistence_sanitizes_and_marks_interrupted(self):
        from ui.workbench_context import WorkbenchContext
        from workbench_state import load_task_history, save_task_history

        with tempfile.TemporaryDirectory() as tmp:
            hist_path = Path(tmp) / 'task-history.json'
            save_task_history(
                [
                    {
                        'id': 'task-0001',
                        'owner': 'order',
                        'title': '旧运行任务 sk-abcdef1234567890abcdef',
                        'status': 'running',
                        'token': 'secret-should-strip',
                    }
                ],
                hist_path,
            )
            restored = load_task_history(hist_path)
            self.assertEqual(len(restored), 1)
            self.assertEqual(restored[0]['status'], 'interrupted')
            self.assertNotIn('token', restored[0])
            self.assertIn('[REDACTED]', restored[0]['title'])

            ctx = WorkbenchContext(root=_ROOT, task_history_path=hist_path)
            self.assertFalse(ctx.is_cad_busy())
            ok, _ = ctx.acquire_cad_lock('delivery', '重启后新任务')
            self.assertTrue(ok)
            job = ctx.active_cad_job()
            self.assertIsNotNone(job)
            self.assertEqual(job['task_id'], 'task-0002')
            ctx.release_cad_lock('delivery')

            persisted = json.loads(hist_path.read_text(encoding='utf-8'))
            self.assertEqual(len(persisted), 2)
            self.assertEqual(persisted[0]['status'], 'interrupted')
            self.assertEqual(persisted[1]['status'], 'finished')

    def test_is_os_writer_lock_held_tracks_real_writer_lock(self):
        import sw_session

        self.assertFalse(sw_session.is_os_writer_lock_held())
        token = sw_session._WRITER_LOCK.acquire()
        try:
            self.assertTrue(sw_session.is_os_writer_lock_held())
        finally:
            sw_session._WRITER_LOCK.release(token)
        self.assertFalse(sw_session.is_os_writer_lock_held())

    def test_mcp_server_allowed_roots_sandbox(self):
        from sw_mcp_server import MCPServer

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            allowed = tpath / 'workspace'
            outside = tpath / 'outside'
            allowed.mkdir()
            outside.mkdir()

            dxf_ok = allowed / 'ok.dxf'
            dxf_bad = outside / 'bad.dxf'
            for p in (dxf_ok, dxf_bad):
                doc = ezdxf.new('R2010')
                doc.units = 4
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50), (0, 0)])
                msp.add_text('DIM 100', dxfattribs={'height': 4.0, 'insert': (10, 10)})
                doc.saveas(str(p))

            server = MCPServer(allowed_roots=[allowed])

            resp_ok = server.handle_message({
                'jsonrpc': '2.0',
                'id': 1,
                'method': 'tools/call',
                'params': {'name': 'smart_drawing_layout', 'arguments': {'dxf_path': str(dxf_ok)}},
            })
            self.assertFalse(resp_ok['result']['isError'])

            resp_bad = server.handle_message({
                'jsonrpc': '2.0',
                'id': 2,
                'method': 'tools/call',
                'params': {'name': 'smart_drawing_layout', 'arguments': {'dxf_path': str(dxf_bad)}},
            })
            self.assertTrue(resp_bad['result']['isError'])
            self.assertIn('允许工作区范围', resp_bad['result']['content'][0]['text'])

            # sw_exe 位于 Program Files，不应被工作区白名单拦截
            resp_sw = server.handle_message({
                'jsonrpc': '2.0',
                'id': 3,
                'method': 'tools/call',
                'params': {
                    'name': 'batch_custom_properties',
                    'arguments': {
                        'mode': 'read',
                        'source': str(dxf_ok),
                        'sw_exe': r'C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe',
                        'offline_fixture': {'items': [{'name': 'P1', 'properties': {}}]},
                    },
                },
            })
            self.assertNotIn('允许工作区范围', resp_sw['result']['content'][0]['text'])

    def test_redundancy_cleanup_and_archive_invariants(self):
        self.assertFalse((_ROOT / 'magpie_app.py').exists())
        self.assertTrue((_ROOT / 'src' / 'ai_assistant' / 'magpie.py').is_file())
        archive_dir = _ROOT / 'work' / '_archive'
        self.assertTrue((archive_dir / 'evidence').is_dir())
        archived_py = list(archive_dir.glob('*.py'))
        self.assertEqual(len(archived_py), 24)
        for kept in ('project.py', 'prepare_s2_retest.py', 'prepare_test_batch.py', 'probe_writer_lock.py', 'test_review_session_boundaries.py'):
            self.assertTrue((_ROOT / 'work' / kept).is_file(), f'缺少仍被引用的脚本 work/{kept}')

    def test_dxf_dimension_reflow_to_copy_moves_overlapping_dimensions(self):
        from cad_checkpoint import digest_file
        from drawing_smart_layout import apply_dxf_annotation_reflow_to_copy

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            src = tpath / 'dims_overlap.dxf'
            dst = tpath / 'dims_overlap_reflow.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (220, 0), (220, 140), (0, 140), (0, 0)])
            d1 = msp.add_linear_dim(base=(50, 20), p1=(10, 10), p2=(90, 10))
            d1.render()
            d2 = msp.add_linear_dim(base=(50, 21), p1=(10, 10), p2=(90, 10))
            d2.render()
            doc.saveas(str(src))
            before_sha = digest_file(src)

            rep = apply_dxf_annotation_reflow_to_copy(src, dst)
            self.assertGreater(rep['before_overlaps'], 0)
            self.assertGreater(rep['applied_count'], 0)
            self.assertEqual(rep['reopened_overlaps'], 0)
            self.assertTrue(rep['source_unchanged'])
            self.assertEqual(digest_file(src), before_sha)
            self.assertTrue(dst.is_file())

    def test_prune_runtime_logs_retains_recent_and_preserves_active_run(self):
        from app_logging import prune_runtime_logs

        with tempfile.TemporaryDirectory() as tmp:
            log_dir = Path(tmp)
            names = ['active-run-old', 'run-01', 'run-02', 'run-03', 'run-04', 'run-05']
            for idx, stem in enumerate(names):
                ts = 1_700_000_000 + idx * 100
                for suffix in ('.jsonl', '.log'):
                    p = log_dir / f'{stem}{suffix}'
                    p.write_text('log-data\n', encoding='utf-8')
                    os.utime(p, (ts, ts))

            res = prune_runtime_logs(log_dir, keep_runs=2, active_run_id='active-run-old')
            self.assertEqual(res['removed_files'], 6)
            remaining = {p.name for p in log_dir.iterdir()}
            self.assertEqual(
                remaining,
                {'active-run-old.jsonl', 'active-run-old.log', 'run-04.jsonl', 'run-04.log', 'run-05.jsonl', 'run-05.log'},
            )


@unittest.skipUnless(_tk_usable(), '当前环境不支持 Tk GUI 测试')
class OptionBUITests(unittest.TestCase):
    def test_poll_drawing_stops_spin_on_corrupt_manifest_after_exit(self):
        import tkinter as tk
        from ui.pages.drawing_delivery_page import DrawingDeliveryPage
        from ui.workbench_context import WorkbenchContext, get_palette

        root = tk.Tk()
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        page = DrawingDeliveryPage(root, ctx, get_palette('light'))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                out_dir = Path(tmp)
                log_path = out_dir / 'run.log'
                log_path.write_text('', encoding='utf-8')
                (out_dir / 'five_sheets_manifest.json').write_text('{bad json', encoding='utf-8')

                proc = MagicMock()
                proc.poll.return_value = 1
                proc.returncode = 1

                self.assertTrue(page._try_acquire_cad_lock('损坏清单测试'))
                with patch.object(page.frame, 'after'):
                    page._launch_drawing_monitor(out_dir, log_path, out_dir, proc, kind='five_sheets')

                with patch.object(page.frame, 'after') as after_retry1:
                    page._poll_drawing()
                self.assertEqual(after_retry1.call_count, 1)
                self.assertTrue(page.is_busy())

                with patch.object(page.frame, 'after') as after_retry2:
                    page._poll_drawing()
                after_retry2.assert_not_called()
                self.assertFalse(page.is_busy())
                self.assertFalse(ctx.is_cad_busy())
                self.assertIn('清单解析失败', page.draw_status_var.get())
        finally:
            try:
                ctx.release_cad_lock()
                root.destroy()
            except Exception:
                pass

    def test_resize_page_embedded_verify_submode_and_theme_tokens(self):
        import tkinter as tk
        from ui.pages.resize_page import ModelResizePage
        from ui.workbench_context import WorkbenchContext, get_palette

        root = tk.Tk()
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        page = ModelResizePage(root, ctx, get_palette('light'))
        page.frame.pack(fill='both', expand=True)
        try:
            self.assertTrue(hasattr(page, 'mode_verify_btn'))
            page.switch_submode('verify')
            root.update_idletasks()
            self.assertEqual(page.active_mode, 'verify')
            self.assertIsNotNone(page.verify_controls)

            page.verify_controls['load_sample']()
            res = page.verify_controls['run_rules']()
            root.update_idletasks()
            self.assertIsNotNone(res)
            self.assertFalse(res['production_approved'])
            self.assertIn('变更影响分析报告', page.verify_controls['t1_text'].get('1.0', 'end'))
            self.assertFalse(ctx.is_cad_busy())

            page.apply_theme(get_palette('dark'))
            page.apply_theme(get_palette('light'))
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_bom_inline_edit_tab_moves_to_next_cell(self):
        import tkinter as tk
        from ui.pages.drawing_delivery_page import DrawingDeliveryPage
        from ui.workbench_context import WorkbenchContext, get_palette

        root = tk.Tk()
        root.geometry('1100x760')
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        page = DrawingDeliveryPage(root, ctx, get_palette('light'))
        page.frame.pack(fill='both', expand=True)
        try:
            page.switch_delivery_tab('inspect')
            page.load_five_sheets_manifest({
                'kind': 'company_five_sheets',
                'machine_name': '滚筒线',
                'bom': [
                    {'no': 1, 'name': '滚筒', 'spec': 'Ø50-720', 'qty': 10, 'remark': '外购件'},
                    {'no': 2, 'name': '侧板', 'spec': '4mm 碳钢', 'qty': 2, 'remark': '加工件'},
                ],
                'sheets': [],
            })
            root.update()

            ed1 = page.begin_inline_bom_edit(0, 'qty')
            self.assertIsNotNone(ed1)
            ed1._inline_var.set('25')
            ed1._tab_inline()
            root.update_idletasks()

            self.assertEqual(page._editable_bom[0]['qty'], 25)
            ed2 = page._bom_inline_editor
            self.assertIsNotNone(ed2)
            self.assertEqual((ed2._inline_row, ed2._inline_col), (0, 'remark'))

            ed2._tab_inline()
            root.update_idletasks()
            ed3 = page._bom_inline_editor
            self.assertIsNotNone(ed3)
            self.assertEqual((ed3._inline_row, ed3._inline_col), (1, 'name'))
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_assembly_binder_scan_acquires_and_releases_cad_lock(self):
        import time as _time
        import tkinter as tk
        from ui.assembly_mapping_binder import AssemblyMappingBinderWindow
        from ui.workbench_context import WorkbenchContext

        root = tk.Tk()
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        win = AssemblyMappingBinderWindow(root, ctx=ctx, assembly='C:/tmp/Master.SLDASM')
        try:
            fake_snap = {
                'schema_version': 1,
                'kind': 'assembly_master_snapshot',
                'assembly_path': 'C:/tmp/Master.SLDASM',
                'assembly_name': 'Master.SLDASM',
                'source_sha256_before': 'a' * 64,
                'source_sha256_after': 'a' * 64,
                'source_unchanged': True,
                'read_only_mode': True,
                'active_configuration': 'Default',
                'configurations': ['Default'],
                'components': [],
                'equations': [],
                'dimensions': [],
            }

            def _mock_scan(_asm, sw_exe=None):
                self.assertTrue(ctx.is_cad_busy())
                job = ctx.active_cad_job()
                self.assertEqual(job['owner'], 'binder')
                return fake_snap

            # CAD 锁已被占用时拒绝启动
            ok, _ = ctx.acquire_cad_lock('order', '外部测试占用')
            self.assertTrue(ok)
            with patch('assembly_mapping_binder.inspect_assembly_master_readonly', side_effect=_mock_scan) as scanner:
                blocked = win.scan_assembly(async_run=False)
                self.assertIsNone(blocked)
                scanner.assert_not_called()
            ctx.release_cad_lock('order')

            # 空闲时同步扫描释放锁，异步扫描也不阻塞主线程
            with patch('assembly_mapping_binder.inspect_assembly_master_readonly', side_effect=_mock_scan):
                res = win.scan_assembly(async_run=False)
                self.assertEqual(res['assembly_name'], 'Master.SLDASM')
                self.assertFalse(ctx.is_cad_busy())

                win.scan_assembly(async_run=True)
                deadline = _time.monotonic() + 3.0
                while win._scan_busy and _time.monotonic() < deadline:
                    root.update()
                    _time.sleep(0.02)
                self.assertFalse(win._scan_busy)
                self.assertFalse(ctx.is_cad_busy())
        finally:
            try:
                ctx.release_cad_lock()
                if not win.closed:
                    win.close()
                root.destroy()
            except Exception:
                pass

    def test_sheet_page_parameter_edit_ctrl_z_undo_stack(self):
        import tkinter as tk
        from ui.pages.sheet_page import SheetPipelinePage
        from ui.workbench_context import WorkbenchContext, get_palette

        root = tk.Tk()
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        page = SheetPipelinePage(root, ctx, get_palette('light'))
        page.frame.pack(fill='both', expand=True)
        try:
            page._apply_report({
                'source': str(_ROOT / 'dummy.dxf'),
                'source_sha256': 'abc123',
                'candidates': [
                    {
                        'profile': 1,
                        'label': 'P1',
                        'part_no': 'P1',
                        'bounds_mm': [0.0, 0.0, 200.0, 100.0],
                        'size_hint': '200 mm',
                        'thickness_mm': None,
                        'candidate_bend_count': 2,
                        'quantity': 1,
                        'contour_points': [(0.0, 0.0), (200.0, 0.0), (200.0, 100.0), (0.0, 100.0), (0.0, 0.0)],
                    }
                ],
            })
            root.update_idletasks()
            self.assertEqual(str(page.undo_sheet_btn.cget('state')), 'disabled')

            page.selected_profile = 1
            page.editor_profile = 1
            page.set_explicit_thickness('3.0')
            page.length_var.set('320')
            page._confirm_length()
            page.apply_selected_thickness('4.0')

            self.assertEqual(page.thickness_var.get(), '3.0')
            self.assertEqual(page.last_confirmed_length[1], '320')
            self.assertEqual(page.part_thickness_overrides[1], 4.0)
            self.assertEqual(str(page.undo_sheet_btn.cget('state')), 'normal')

            self.assertTrue(page.undo_sheet_edit())
            self.assertNotIn(1, page.part_thickness_overrides)
            self.assertEqual(page.last_confirmed_length[1], '320')

            self.assertTrue(page.undo_sheet_edit())
            self.assertNotIn(1, page.last_confirmed_length)
            self.assertEqual(page.thickness_var.get(), '3.0')

            self.assertTrue(page.undo_sheet_edit())
            self.assertEqual(page.thickness_var.get(), '')
            self.assertEqual(str(page.undo_sheet_btn.cget('state')), 'disabled')
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == '__main__':
    unittest.main()
