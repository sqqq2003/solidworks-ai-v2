# -*- coding: utf-8 -*-
"""第一优先（保真与防撞车）集成测试：
1A. 工艺参数页单一规则源打通至钣金建模/批量预检/UI联动
1B. 跨页面全局 SolidWorks CAD 执行互斥锁
1C. 协作式安全中止（绝不 proc.terminate 泄漏孤儿 SW）与干净 CLI 子进程启动参数
"""

from __future__ import annotations

import gc
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(_ROOT), str(_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)
if str(_ROOT / 'ui') not in sys.path:
    sys.path.append(str(_ROOT / 'ui'))


def _tk_usable() -> bool:
    if os.name != 'nt' and not os.environ.get('DISPLAY'):
        return False
    if 'conda' in sys.version.lower() or os.path.exists(os.path.join(sys.base_prefix, 'conda-meta')):
        return False
    try:
        import tkinter as tk
        from tkinter import ttk
        r = tk.Tk()
        r.withdraw()
        nb = ttk.Notebook(r)
        nb.destroy()
        r.update()
        r.destroy()
        return True
    except Exception:
        return False


class CraftBendRulesUnityTests(unittest.TestCase):
    def setUp(self):
        import user_settings

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg_path = Path(self._tmp.name) / 'settings.json'
        self._patch = patch.object(user_settings, 'settings_path', return_value=self.cfg_path)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_baseline_sha_and_rejection_without_override(self):
        from factory_bend_rules import shop_bend_spec, shop_bend_table_sha256

        baseline_bytes = (_ROOT / 'config' / 'factory_bend_rules.json').read_bytes()
        expected_sha = hashlib.sha256(baseline_bytes).hexdigest()
        self.assertEqual(shop_bend_table_sha256(), expected_sha)
        with self.assertRaises(ValueError):
            shop_bend_spec(1.5, 1, 90)

    def test_custom_confirmed_rule_flows_to_batch_plan_desktop_job_and_blocks_stale_confirm(self):
        from batch_export import SheetPartJob, batch_process_plan, require_batch_process_ready
        from desktop_jobs import build_desktop_job
        from factory_bend_rules import shop_bend_spec, shop_bend_table_sha256
        from factory_craft_settings import load_craft_config, save_craft_config
        from project_workbench import build_command, confirm_job

        base_sha = shop_bend_table_sha256()
        cfg = load_craft_config()
        cfg['bend_rules'].append({
            'id': 'custom-t15-r1-a90',
            'material': cfg['bend_rules'][0]['material'],
            'process': cfg['bend_rules'][0]['process'],
            'thickness_mm': 1.5,
            'radius_mm': 1.0,
            'angle_degrees': 90.0,
            'deduction_mm': 2.5,
            'direction': 'both',
            'position': 'centerline',
            'per_bend': True,
            'source': '单测自定义规则',
            'confirmed': True,
        })
        cfg['bend_rules'].append({
            'id': 'custom-t5-unconfirmed',
            'material': cfg['bend_rules'][0]['material'],
            'process': cfg['bend_rules'][0]['process'],
            'thickness_mm': 5.0,
            'radius_mm': 1.0,
            'angle_degrees': 90.0,
            'deduction_mm': 8.5,
            'direction': 'both',
            'position': 'centerline',
            'per_bend': True,
            'source': '待确认规则',
            'confirmed': False,
        })
        save_craft_config(cfg)

        custom_sha = shop_bend_table_sha256()
        self.assertNotEqual(custom_sha, base_sha)

        spec, sel = shop_bend_spec(1.5, 1, 90)
        self.assertEqual(spec.bend_deduction_mm, 2.5)
        self.assertEqual(sel['table_file_sha256'], custom_sha)

        # 未确认自定义规则绝不允许自动放行
        with self.assertRaises(ValueError):
            shop_bend_spec(5.0, 1, 90)

        rows = batch_process_plan([SheetPartJob(0, (0,), 100, 'p15', thickness_mm=1.5)], 1.5, 1, 90)
        require_batch_process_ready(rows)
        self.assertEqual(rows[0]['bend_allowance']['bend_deduction_mm'], 2.5)

        root = Path(self._tmp.name)
        dxf = root / 'p15.dxf'
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 40), (0, 40)], close=True)
        msp.add_line((50, 0), (50, 40), dxfattribs={'color': 1})
        doc.saveas(dxf)

        exe = root / 'SLDWORKS.exe'
        exe.write_bytes(b'')
        out = root / 'out.SLDPRT'
        job = build_desktop_job({
            'kind': 'sheet',
            'source': str(dxf),
            'output': str(out),
            'sw_exe': str(exe),
            'profile': '1',
            'thickness': '1.5',
            'radius': '1',
            'angle': '90',
            'k_factor': '',
        }, action='plan')
        self.assertEqual(job['bend_deduction_mm'], 2.5)
        self.assertEqual(job['factory_bend_selection']['table_file_sha256'], custom_sha)

        confirmed = confirm_job({
            'kind': 'sheet',
            'action': 'generate',
            'source': str(dxf),
            'output': str(out),
            'sw_exe': str(exe),
            'profile': 1,
            'thickness': 1.5,
            'radius': 1.0,
            'angle': 90.0,
            'bend_deduction_mm': 2.5,
            'factory_bend_selection': sel,
            'confirmed': True,
        })
        # 确认后如果用户在工艺参数页改了扣除值，执行前必须拦截
        cfg['bend_rules'][-2]['deduction_mm'] = 2.6
        save_craft_config(cfg)
        with self.assertRaisesRegex(ValueError, 'factory table changed'):
            build_command(confirmed)


class GlobalCadMutexUnitTests(unittest.TestCase):
    def test_cad_lock_acquire_conflict_and_owner_scoped_release(self):
        from ui.workbench_context import WorkbenchContext

        ctx = WorkbenchContext(root=_ROOT)
        self.assertFalse(ctx.is_cad_busy())
        ok1, msg1 = ctx.acquire_cad_lock('delivery', '整机出图任务')
        self.assertTrue(ok1)
        self.assertEqual(msg1, '')
        self.assertTrue(ctx.is_cad_busy())

        ok2, msg2 = ctx.acquire_cad_lock('desktop', '钣金任务')
        self.assertFalse(ok2)
        self.assertIn('整机出图任务', msg2)

        # 非持有者不可越权释放
        ctx.release_cad_lock('desktop')
        self.assertTrue(ctx.is_cad_busy())

        ctx.release_cad_lock('delivery')
        self.assertFalse(ctx.is_cad_busy())
        self.assertIsNone(ctx.active_cad_job())

        ok3, _ = ctx.acquire_cad_lock('desktop', '钣金任务')
        self.assertTrue(ok3)
        ctx.release_cad_lock()
        self.assertFalse(ctx.is_cad_busy())

    def test_cad_lock_auto_reaps_when_liveness_callback_turns_false(self):
        from ui.workbench_context import WorkbenchContext

        ctx = WorkbenchContext(root=_ROOT)
        alive = {'flag': True}
        ok1, _ = ctx.acquire_cad_lock('order', '断链重链', is_alive=lambda: alive['flag'])
        self.assertTrue(ok1)
        self.assertTrue(ctx.is_cad_busy())
        self.assertNotIn('is_alive', ctx.active_cad_job() or {})

        # 仍在运行时阻止并发
        ok2, _ = ctx.acquire_cad_lock('delivery', '整机出图')
        self.assertFalse(ok2)

        # 持有者状态归零后自动回收，避免残留死锁
        alive['flag'] = False
        self.assertFalse(ctx.is_cad_busy())
        self.assertIsNone(ctx.active_cad_job())
        ok3, _ = ctx.acquire_cad_lock('delivery', '整机出图')
        self.assertTrue(ok3)
        ctx.release_cad_lock('delivery')


class CooperativeCancelAndSubprocessTests(unittest.TestCase):
    def test_cancel_flag_lifecycle_and_parent_dir_detection(self):
        from job_checkpoint import clear_job_cancel, is_cancel_requested, request_job_cancel

        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / 'delivery_out'
            child = parent / '01_整机激光下料'
            child.mkdir(parents=True)
            self.assertFalse(is_cancel_requested(parent))
            self.assertFalse(is_cancel_requested(child))

            request_job_cancel(parent, reason='test_stop')
            self.assertTrue(is_cancel_requested(parent))
            self.assertTrue(is_cancel_requested(child))
            self.assertFalse(is_cancel_requested(child, check_parent=False))

            clear_job_cancel(parent)
            self.assertFalse(is_cancel_requested(parent))
            self.assertFalse(is_cancel_requested(child))

    def test_laser_export_offline_fixture_stops_cleanly_on_cancel(self):
        import assembly_laser_export as ale
        from job_checkpoint import request_job_cancel
        from sheet_cad_delivery import audit_cutting_dxf

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'laser_out'
            fixture = {
                'assembly_path': 'D:/fake/machine.SLDASM',
                'assembly_sha256': 'a' * 64,
                'configuration': '默认',
                'parts': [
                    {'name': 'PartA', 'thickness_mm': 2.0, 'flat_length_mm': 200.0, 'flat_width_mm': 100.0, 'unit_qty': 1, 'bend_count': 0},
                    {'name': 'PartB', 'thickness_mm': 3.0, 'flat_length_mm': 300.0, 'flat_width_mm': 120.0, 'unit_qty': 2, 'bend_count': 0},
                ],
            }
            calls = []

            def audit_and_cancel(path, **kw):
                calls.append(Path(path).name)
                if len(calls) == 1:
                    request_job_cancel(out_dir, reason='stop_after_first_part')
                return audit_cutting_dxf(path, **kw)

            with patch.object(ale, 'audit_cutting_dxf', side_effect=audit_and_cancel):
                manifest = ale.export_assembly_laser_dxfs(
                    None,
                    out_dir,
                    offline_fixture=fixture,
                    generate_excel=False,
                    render_preview=False,
                    run_dfm_preflight=False,
                )

            self.assertTrue(manifest['cancelled'])
            self.assertEqual(manifest['status'], 'cancelled')
            self.assertFalse(manifest['production_approved'])
            self.assertEqual(len(manifest['sheet_parts']), 1)
            self.assertEqual(manifest['stability']['not_run_parts_count'], 1)

    def test_full_delivery_pipeline_stops_between_stages_on_cancel(self):
        import full_delivery_pipeline as fdp
        from job_checkpoint import request_job_cancel
        from test_batch8_checkpoint_watchdog_and_runtime_packaging import _make_synthetic_five_tpl

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tpl_dir = _make_synthetic_five_tpl(root)
            out_dir = root / 'full_cancelled'

            real_five = fdp.generate_five_sheets

            def five_then_cancel(*args, **kwargs):
                res = real_five(*args, **kwargs)
                request_job_cancel(out_dir, reason='stop_after_stage2')
                return res

            with patch.object(fdp, 'generate_five_sheets', side_effect=five_then_cancel):
                res = fdp.run_full_delivery_pipeline(
                    out_dir,
                    template_dir=tpl_dir,
                    machine_name='1.0米无动力滚筒线',
                    thickness_mm=4.0,
                    order='ORD-CANCEL',
                    revision='R01',
                    offline=True,
                    render_preview=False,
                )

            self.assertTrue(res['cancelled'])
            self.assertEqual(res['status'], 'cancelled')
            self.assertFalse(res['production_approved'])
            self.assertFalse(res['passed_deterministic'])
            self.assertFalse((out_dir / '03_采购与下料汇总' / '采购与下料汇总.xlsx').exists())

    def test_resolve_cli_python_and_hidden_kwargs(self):
        from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            pyw = d / 'pythonw.exe'
            pyw.write_bytes(b'')
            self.assertEqual(resolve_cli_python(pyw), str(pyw))

            py = d / 'python.exe'
            py.write_bytes(b'')
            self.assertEqual(resolve_cli_python(pyw), str(py))

        kw = subprocess_hidden_kwargs()
        self.assertIs(kw['stdin'], subprocess.DEVNULL)
        if sys.platform == 'win32':
            self.assertEqual(kw.get('creationflags'), getattr(subprocess, 'CREATE_NO_WINDOW', 0))


@unittest.skipUnless(_tk_usable(), 'AppData Tk desktop runtime unavailable')
class Priority1WorkbenchUITests(unittest.TestCase):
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
                    if getattr(delivery, '_busy_flag', False):
                        delivery._end_draw_monitor()
                if hasattr(self.view, 'ctx') and hasattr(self.view.ctx, 'release_cad_lock'):
                    self.view.ctx.release_cad_lock()
                self.view.close()
            self.view = None
            self.root = None
            gc.collect()

        self.addCleanup(_cleanup_tk)

    def _pump_until(self, predicate, timeout=4.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())

    def test_craft_save_updates_sheet_page_reference_and_invalidates_confirm(self):
        sheet_page = self.view.switch_page('sheet')
        craft_page = self.view.switch_page('craft')
        self.root.update()

        sheet_page.confirmed_var.set(True)
        craft_page.upsert_bend_rule(
            rule_id='ui-t15-r1-a90',
            thickness_mm=1.5,
            radius_mm=1.0,
            angle_degrees=90.0,
            deduction_mm=2.5,
            confirmed=True,
        )
        craft_page.save_current_config()
        self.root.update()

        self.assertIn('1.5→2.5', sheet_page.craft_ref_var.get())
        self.assertFalse(sheet_page.confirmed_var.get())

    def test_cross_page_cad_mutex_blocks_concurrent_starts(self):
        resize_page = self.view.switch_page('resize')
        order_page = self.view.switch_page('order')
        self.root.update()

        ok, _ = self.view.ctx.acquire_cad_lock('delivery', '实机出图进行中')
        self.assertTrue(ok)

        self.assertFalse(self.view.start([{'kind': 'sheet', 'source': 'a.dxf'}]))
        self.assertIn('实机出图进行中', self.view.status.get())

        called = []
        resize_page._dispatch_part('preview', 'test', lambda: called.append('resize'))
        self.assertFalse(resize_page.is_busy())
        self.assertIn('实机出图进行中', resize_page.part_info_var.get())
        self.assertEqual(called, [])

        order_page._run_relink_step('prepare', lambda: called.append('order'))
        self.assertFalse(order_page.is_busy())
        self.assertIn('实机出图进行中', order_page.status_var.get())
        self.assertEqual(called, [])

        # 释放全局互斥锁后可正常执行并自动归还锁
        self.view.ctx.release_cad_lock('delivery')
        mock_preview = {
            'source': 'x.SLDPRT',
            'configuration': 'Default',
            'axis': 0,
            'span_mm': [500.0, 50.0, 50.0],
            'candidates': {'D1@Extrude1': 500.0},
            'all_linear_dimensions': {'D1@Extrude1': 500.0},
        }
        resize_page._dispatch_part('preview', '运行测试', lambda: dict(mock_preview))
        self.assertTrue(resize_page.is_busy())
        self.assertTrue(self.view.ctx.is_cad_busy())
        self.assertTrue(self._pump_until(lambda: not resize_page.is_busy()))
        self.assertFalse(self.view.ctx.is_cad_busy())

    def test_drawing_delivery_cancel_never_calls_terminate_and_holds_lock_until_exit(self):
        delivery = self.view.switch_page('delivery')
        self.root.update()

        out_dir = Path(self._tmp.name) / 'draw_job'
        out_dir.mkdir(parents=True)
        log_path = out_dir / 'run.log'
        log_path.write_text('', encoding='utf-8')

        proc = MagicMock()
        proc.poll.return_value = None
        proc.returncode = 0

        self.assertTrue(delivery._try_acquire_cad_lock('批量出图测试'))
        delivery._launch_drawing_monitor(out_dir, log_path, out_dir, proc, kind='sw_native')
        self.root.update()

        with patch.object(delivery.frame, 'after'):
            delivery.cancel_current_drawing()
        self.root.update()

        proc.terminate.assert_not_called()
        self.assertTrue((out_dir / '.cancel_requested').is_file())
        self.assertTrue(delivery.is_busy())
        self.assertTrue(self.view.ctx.is_cad_busy())
        self.assertEqual(delivery.cancel_draw_btn.cget('text'), '正在安全停止…')

        # 仅当后台进程自然退出后才解除占用与全局锁
        proc.poll.return_value = 0
        delivery._poll_drawing()
        self.root.update()

        self.assertFalse(delivery.is_busy())
        self.assertFalse(self.view.ctx.is_cad_busy())
        self.assertIn('已安全中止', delivery.draw_status_var.get())
        self.assertEqual(delivery.cancel_draw_btn.cget('text'), '中止后台任务')


if __name__ == '__main__':
    unittest.main()
