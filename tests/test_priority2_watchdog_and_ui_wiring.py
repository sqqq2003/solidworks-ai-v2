# -*- coding: utf-8 -*-
"""Priority 2 回归测试：通用弹窗看门狗注入 + 订单诊断/3D干涉/智能版面 UI 接线。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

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


class _DummyProc:
    def poll(self):
        return 0


class _DummyLifetime:
    def __init__(self, pid: int = 42424):
        self.pid = pid
        self.executable = r'C:\Program Files\SOLIDWORKS Corp\SOLIDWORKS\SLDWORKS.exe'
        self.process = _DummyProc()


class SwWatchdogIntegrationUnitTests(unittest.TestCase):
    def test_session_watchdog_records_dangerous_dialog_without_autoclick_in_evidence(self):
        import sw_owned_launch as sol
        from sw_popup_watchdog import OwnedSwWatchdog

        binding = sol.OwnedBinding(_DummyLifetime(42424), object(), lambda _a: 42424, lambda _a: [])
        dismissed_hwnds: list[int] = []

        def fake_enum(pid: int):
            return [
                {'hwnd': 101, 'pid': pid, 'class_name': '#32770', 'title': 'SOLIDWORKS', 'body_text': '是否保存更改？Save changes?'},
                {'hwnd': 102, 'pid': pid, 'class_name': '#32770', 'title': '提示', 'body_text': '此文件为只读 read-only'},
            ]

        wd = OwnedSwWatchdog(
            42424,
            auto_dismiss_benign=False,
            enum_windows_fn=fake_enum,
            dismiss_fn=lambda h: (dismissed_hwnds.append(h), True)[1],
        )
        wd.poll_once()
        binding.watchdog = wd
        sol._stop_session_watchdog(binding, wd)

        ev = binding.evidence()
        self.assertTrue(ev['watchdog_enabled'])
        self.assertEqual(ev['dangerous_dialog_count'], 1)
        self.assertEqual(len(ev['popup_events']), 2)
        self.assertEqual(dismissed_hwnds, [])

        # AttachedBinding 同样继承并暴露看门狗证据
        attached = sol.AttachedBinding(_DummyLifetime(51515), object(), lambda _a: 51515, lambda _a: [])
        attached.watchdog = wd
        attached.popup_events = list(wd.events)
        att_ev = attached.evidence()
        self.assertTrue(att_ev['watchdog_enabled'])
        self.assertEqual(att_ev['dangerous_dialog_count'], 1)
        self.assertEqual(len(att_ev['popup_events']), 2)

    def test_select_sw_session_forwards_watchdog_override_and_preserves_default(self):
        import sw_owned_launch as sol

        with patch.object(sol, 'owned_solidworks', return_value='OWNED') as m_owned, \
             patch.object(sol, 'sheet_batch_session', return_value='REUSE') as m_reuse:
            self.assertEqual(sol.select_sw_session('D:/SW/SLDWORKS.exe', reuse_existing=False), 'OWNED')
            m_owned.assert_called_once_with('D:/SW/SLDWORKS.exe')

            self.assertEqual(sol.select_sw_session('D:/SW/SLDWORKS.exe', reuse_existing=True, watch_popups=False), 'REUSE')
            m_reuse.assert_called_once_with(
                'D:/SW/SLDWORKS.exe',
                watch_popups=False,
                auto_dismiss_benign=False,
                part_timeout_s=90.0,
            )

    def test_batch_custom_properties_offline_manifest_includes_popup_events(self):
        from batch_custom_properties import write_batch_custom_properties

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            src = tpath / 'sample.SLDPRT'
            src.write_bytes(b'fake-sldprt-content')
            out_dir = tpath / 'props_out'
            manifest = write_batch_custom_properties(
                [src],
                out_dir,
                {'材料': 'Q235B'},
                offline_fixture={'mass_by_name': {'sample': 1.25}},
            )
            self.assertEqual(manifest['popup_events'], [])
            self.assertFalse(manifest['production_approved'])


@unittest.skipUnless(_tk_usable(), '当前环境不支持 Tk GUI 测试')
class Priority2PageIntegrationUITests(unittest.TestCase):
    def _build_ctx_and_root(self):
        import tkinter as tk
        from ui.workbench_context import WorkbenchContext, get_palette

        root = tk.Tk()
        root.withdraw()
        ctx = WorkbenchContext(root=_ROOT)
        tokens = get_palette('light')
        return root, ctx, tokens

    def test_order_page_diagnostics_and_interference_offline_wiring(self):
        from ui.pages.order_page import OrderPreflightPage

        root, ctx, tokens = self._build_ctx_and_root()
        try:
            page = OrderPreflightPage(root, ctx, tokens)
            asm_path = r'D:\fake\machine.SLDASM'
            report = {
                'order_folder': r'D:\fake',
                'files': [
                    {
                        'relative': 'machine.SLDASM',
                        'path': asm_path,
                        'format': 'assembly',
                        'category': 'assembly',
                        'status': 'needs_review',
                        'issues': ['缺失 1 个外部参考件'],
                        'reference_audit': {
                            'dependency_count': 2,
                            'missing_references': [{'name': '侧板.SLDPRT', 'path': r'D:\old\侧板.SLDPRT'}],
                            'external_references': [],
                        },
                    }
                ],
                'review_count': 1,
                'format_counts': {'assembly': 1},
            }
            page.load_report(report)
            first_iid = page.tree.get_children()[0]
            page.tree.selection_set(first_iid)
            page._on_select()

            self.assertEqual(str(page.diag_asm_btn.cget('state')), 'normal')
            self.assertEqual(str(page.interference_btn.cget('state')), 'normal')

            diag = page.diagnose_selected_assembly_offline()
            self.assertFalse(diag['cad_executed'])
            self.assertFalse(diag['production_approved'])
            self.assertGreaterEqual(diag['error_count'], 1)
            self.assertIn('装配重建因果诊断', page.detail_text.get('1.0', 'end'))

            int_rep = page.run_assembly_interference(offline_fixture={
                'assembly_path': asm_path,
                'interferences': [{'components': ['滚筒-1', '机架-1'], 'volume_mm3': 18.5}],
            })
            self.assertIsNotNone(int_rep)
            self.assertFalse(int_rep['production_approved'])
            self.assertEqual(int_rep['error_count'], 1)
            self.assertIn('3D 干涉预检', page.detail_text.get('1.0', 'end'))
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_resize_page_interference_preflight_updates_kpis_and_tree(self):
        from ui.pages.resize_page import ModelResizePage

        root, ctx, tokens = self._build_ctx_and_root()
        try:
            page = ModelResizePage(root, ctx, tokens)
            page.switch_submode('machine')
            rep = page.run_machine_interference_preflight(offline_fixture={
                'assembly_path': 'D:/fake/QL5050.SLDASM',
                'interferences': [{'components': ['导板A', '支架B'], 'volume_mm3': 12.0}],
                'clearances': [{'components': ['滚筒1', '挡板2'], 'min_distance_mm': 0.2}],
            })
            self.assertIsNotNone(rep)
            self.assertFalse(rep['production_approved'])
            self.assertEqual(page.machine_kpis['conflicts'].get(), '1')
            self.assertGreaterEqual(len(page.machine_tree.get_children()), 2)
            self.assertIn('严重干涉', page.machine_conflict_var.get())
        finally:
            try:
                root.destroy()
            except Exception:
                pass

    def test_delivery_page_smart_layout_and_dxf_collision_audit(self):
        from ui.pages.drawing_delivery_page import DrawingDeliveryPage

        root, ctx, tokens = self._build_ctx_and_root()
        try:
            page = DrawingDeliveryPage(root, ctx, tokens)
            rec = page.recommend_and_apply_layout([1200.0, 600.0, 750.0], preferred_sheet='A3')
            self.assertFalse(rec['cad_executed'])
            self.assertFalse(rec['production_approved'])
            self.assertEqual(page.sheet_var.get(), rec['sheet'])
            self.assertEqual(page.scale_var.get(), rec['scale'])
            self.assertIn('智能版面推荐', page.draw_status_var.get())

            with tempfile.TemporaryDirectory() as tmp:
                dxf_path = Path(tmp) / 'overlap_check.dxf'
                doc = ezdxf.new('R2010')
                doc.units = 4
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100), (0, 0)])
                msp.add_text('DIM_A 100', dxfattribs={'height': 5.0, 'insert': (50, 50)})
                msp.add_text('DIM_B 200', dxfattribs={'height': 5.0, 'insert': (52, 51)})
                doc.saveas(str(dxf_path))

                audit = page.run_dxf_layout_audit_on_file(dxf_path)
                self.assertFalse(audit['cad_executed'])
                self.assertFalse(audit['production_approved'])
                self.assertGreaterEqual(audit['annotation_count'], 2)
                self.assertGreaterEqual(audit['before_overlaps'], 1)
                self.assertEqual(audit['after_overlaps'], 0)
                self.assertIn('DXF 标注碰撞审计', page.draw_status_var.get())
        finally:
            try:
                root.destroy()
            except Exception:
                pass


if __name__ == '__main__':
    unittest.main()
