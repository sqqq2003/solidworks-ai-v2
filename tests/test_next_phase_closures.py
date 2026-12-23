# -*- coding: utf-8 -*-
"""下一阶段工程与体验闭环回归测试：DXF重排落盘、BOM行内编辑+Ctrl+Z撤销、全局任务中心与结果辅助模块化。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest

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


class NextPhaseBackendUnitTests(unittest.TestCase):
    def test_dxf_annotation_reflow_to_isolated_copy_preserves_original_and_reopens(self):
        from cad_checkpoint import digest_file
        from drawing_smart_layout import apply_dxf_annotation_reflow_to_copy

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            src = tpath / 'overlapping.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (300, 0), (300, 200), (0, 200), (0, 0)])
            msp.add_text('TEXT_ONE_250', dxfattribs={'height': 6.0, 'insert': (40, 60)})
            msp.add_mtext('MTEXT_TWO_500', dxfattribs={'char_height': 6.0, 'insert': (42, 61)})
            doc.saveas(str(src))
            orig_sha = digest_file(src)

            # 禁止覆盖源图
            with self.assertRaises(ValueError):
                apply_dxf_annotation_reflow_to_copy(src, src)

            dst = tpath / 'overlapping-reflow.dxf'
            rep = apply_dxf_annotation_reflow_to_copy(src, dst, write_report_dir=tpath)
            self.assertEqual(digest_file(src), orig_sha)
            self.assertTrue(rep['source_unchanged'])
            self.assertFalse(rep['cad_executed'])
            self.assertFalse(rep['production_approved'])
            self.assertTrue(dst.is_file())
            self.assertGreaterEqual(rep['before_overlaps'], 1)
            self.assertGreaterEqual(rep['applied_count'], 1)
            self.assertEqual(rep['after_overlaps'], 0)
            self.assertEqual(rep['reopened_overlaps'], 0)
            self.assertTrue(rep['reopened_verified'])
            self.assertTrue(rep['reopened_passed'])
            self.assertTrue((tpath / 'drawing_layout_report.json').is_file())

            # 已存在目标拒绝覆盖
            with self.assertRaises(FileExistsError):
                apply_dxf_annotation_reflow_to_copy(src, dst)

    def test_workbench_context_global_task_history_tracks_locks_and_updates(self):
        from ui.workbench_context import WorkbenchContext

        ctx = WorkbenchContext(root=_ROOT)
        events = []
        ctx.add_task_listener(lambda: events.append(len(ctx.list_task_history())))

        ok, _ = ctx.acquire_cad_lock('delivery', '五张套图出图')
        self.assertTrue(ok)
        job = ctx.active_cad_job()
        self.assertIsNotNone(job)
        tid = job['task_id']

        hist1 = ctx.list_task_history()
        self.assertEqual(len(hist1), 1)
        self.assertEqual(hist1[0]['status'], 'running')

        ctx.release_cad_lock('delivery')
        ctx.record_task_event('delivery', '五张套图出图', 'finished', output_dir='D:/out/pack1', task_id=tid)
        hist2 = ctx.list_task_history()
        self.assertEqual(len(hist2), 1)
        self.assertEqual(hist2[0]['status'], 'finished')
        self.assertEqual(hist2[0]['output_dir'], 'D:/out/pack1')
        self.assertGreaterEqual(len(events), 2)

        # 运行中任务清理时不丢失，已完成任务被清理
        ctx.acquire_cad_lock('order', '断链重链')
        removed = ctx.clear_finished_task_history()
        self.assertEqual(removed, 1)
        self.assertEqual(len(ctx.list_task_history()), 1)
        self.assertEqual(ctx.list_task_history()[0]['owner'], 'order')
        ctx.release_cad_lock('order')

    def test_desktop_result_helpers_reexported_consistently(self):
        import ui.desktop as desktop
        import ui.desktop_result_helpers as helpers

        self.assertIs(desktop.discover_result_entries, helpers.discover_result_entries)
        self.assertIs(desktop.explain_task_result, helpers.explain_task_result)
        self.assertIs(desktop.extract_full_error_detail, helpers.extract_full_error_detail)
        self.assertIsNone(helpers.discover_result_entries({'status': 'analyzed'}))


@unittest.skipUnless(_tk_usable(), '当前环境不支持 Tk GUI 测试')
class NextPhaseUITests(unittest.TestCase):
    def test_bom_inline_edit_undo_and_dxf_reflow_copy_in_delivery_page(self):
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
            self.assertEqual(str(page.undo_bom_btn.cget('state')), 'disabled')

            # 行内编辑并提交；Esc 取消不入栈
            editor = page.begin_inline_bom_edit(0, 'qty')
            self.assertIsNotNone(editor)
            editor._inline_var.set('18')
            editor._commit_inline()
            root.update_idletasks()

            self.assertEqual(page._editable_bom[0]['qty'], 18)
            self.assertEqual(str(page.undo_bom_btn.cget('state')), 'normal')

            editor_esc = page.begin_inline_bom_edit(0, 'name')
            self.assertIsNotNone(editor_esc)
            editor_esc._inline_var.set('不应保留')
            editor_esc._cancel_inline()
            self.assertEqual(page._editable_bom[0]['name'], '滚筒')

            # Ctrl+Z 撤销恢复原值
            undone = page.undo_bom_edit()
            self.assertTrue(undone)
            self.assertEqual(page._editable_bom[0]['qty'], 10)
            self.assertEqual(str(page.undo_bom_btn.cget('state')), 'disabled')

            # UI 端生成无碰撞重排副本 DXF
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / 'overlap_ui.dxf'
                doc = ezdxf.new('R2010')
                doc.units = 4
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (260, 0), (260, 140), (0, 140), (0, 0)])
                msp.add_text('DIM_X 120', dxfattribs={'height': 5.0, 'insert': (40, 40)})
                msp.add_text('DIM_Y 240', dxfattribs={'height': 5.0, 'insert': (41, 41)})
                doc.saveas(str(src))

                rep = page.apply_dxf_layout_reflow_to_copy(src)
                self.assertIs(page.last_layout_reflow, rep)
                self.assertTrue(Path(rep['output_dxf']).is_file())
                self.assertEqual(rep['reopened_overlaps'], 0)
                self.assertIn('标注重排副本', page.draw_status_var.get())
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_workbench_global_task_center_live_and_theme_sync(self):
        import tkinter as tk
        from ui.desktop import Workbench

        root = tk.Tk()
        root.withdraw()
        view = Workbench(root)
        try:
            view.ctx.acquire_cad_lock('order', '实机装配诊断')
            tid = view.ctx.active_cad_job()['task_id']
            view.refresh_task_history()
            self.assertIn('实机装配诊断', view.cad_lock_status_var.get())
            self.assertEqual(len(view.history_tree.get_children()), 1)

            view.ctx.release_cad_lock('order')
            view.ctx.record_task_event('order', '实机装配诊断', 'finished', output_dir='D:/out/diag', task_id=tid)
            view.refresh_task_history()
            self.assertIn('空闲', view.cad_lock_status_var.get())

            # 深浅主题切换不崩溃且刷新任务中心颜色
            view.set_theme('dark')
            view.set_theme('light')
            self.assertEqual(len(view.history_tree.get_children()), 1)
        finally:
            try:
                view.ctx.release_cad_lock()
                view.close()
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass


if __name__ == '__main__':
    unittest.main()
