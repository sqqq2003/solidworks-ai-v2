# -*- coding: utf-8 -*-
"""Batch 8 验证：断点续跑状态机、受控 PID 弹窗看门狗、会话分批回收与运行环境固化自检/便携打包。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
UI = str(ROOT / 'ui')
for p in (str(ROOT), SRC):
    if p not in sys.path:
        sys.path.insert(0, p)
if UI not in sys.path:
    sys.path.append(UI)


def _make_synthetic_five_tpl(root: Path) -> Path:
    tpl_dir = root / 'tpl'
    tpl_dir.mkdir(parents=True, exist_ok=True)
    master = ezdxf.new('R2007')
    master.units = 4
    master.styles.new('SimSun', dxfattribs={'font': 'SimSun'})
    msp = master.modelspace()
    msp.add_lwpolyline([(38800, 3200), (45200, 3200), (45200, 6200), (38800, 6200)], close=True, dxfattribs={'layer': '0'})
    msp.add_mtext('1.0米无动力滚筒', dxfattribs={'insert': (44454.9, 3553.7), 'char_height': 60, 'layer': '细线'})
    msp.add_lwpolyline([(41800, 4200), (42800, 4200), (42800, 4900), (41800, 4900)], close=True, dxfattribs={'layer': '0'})
    msp.add_aligned_dim(p1=(41800, 4200), p2=(42800, 4200), distance=180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(41800, 4200), p2=(41800, 4900), distance=-180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(43200, 4200), p2=(43900, 4200), distance=180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(43200, 4200), p2=(43200, 4900), distance=-180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(41800, 5200), p2=(42800, 5200), distance=120, dxfattribs={'layer': '三视图标注'}).render()
    master.saveas(tpl_dir / 'reference_写全.dxf')

    banjin = ezdxf.new('R2007')
    banjin.units = 4
    bmsp = banjin.modelspace()
    bmsp.add_lwpolyline([(36000, 4000), (37000, 4000), (37000, 4200), (36000, 4200)], close=True, dxfattribs={'layer': '0'})
    bmsp.add_line((36000, 4100), (37000, 4100), dxfattribs={'layer': '0', 'color': 1})
    banjin.saveas(tpl_dir / 'banjin_template.dxf')
    return tpl_dir


class Batch8StabilityAndPackagingTests(unittest.TestCase):
    def test_job_checkpoint_atomic_roundtrip_and_tamper_invalidation(self) -> None:
        from job_checkpoint import JobCheckpoint

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out_file = base / '4T' / '4T-侧板-x2.dxf'
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text('0\nEOF\n', encoding='utf-8')

            ckpt = JobCheckpoint(base, kind='assembly_laser_export', job_fingerprint='fp-123')
            ckpt.record_item(
                '侧板::默认',
                status='done',
                source_sha256='src-abc',
                output_files=[out_file],
                payload={'category': 'sheet', 'row': {'name': '侧板'}},
            )
            stage_manifest = base / 'stage_m.json'
            stage_manifest.write_text('{"ok":true}', encoding='utf-8')
            ckpt.record_stage('five_sheets', status='done', output_manifest=stage_manifest, detail='5张')

            loaded = JobCheckpoint.load(base, expected_kind='assembly_laser_export', expected_fingerprint='fp-123')
            self.assertFalse(loaded.production_approved)
            self.assertEqual(loaded.can_skip_item('侧板::默认', source_sha256='src-abc')['row']['name'], '侧板')
            self.assertIsNone(loaded.can_skip_item('侧板::默认', source_sha256='src-CHANGED'))
            self.assertEqual(loaded.can_skip_stage('five_sheets'), stage_manifest.resolve())

            with self.assertRaises(ValueError):
                JobCheckpoint.load(base, expected_kind='assembly_laser_export', expected_fingerprint='wrong-fp')

            # 输出文件被篡改或删除后，断点自动失效（绝不信任陈旧产物）
            out_file.write_text('MODIFIED', encoding='utf-8')
            self.assertIsNone(loaded.can_skip_item('侧板::默认', source_sha256='src-abc'))
            out_file.unlink()
            self.assertIsNone(loaded.can_skip_item('侧板::默认', source_sha256='src-abc'))

    def test_owned_sw_watchdog_dialog_safety_and_recycle_policy(self) -> None:
        from sw_popup_watchdog import BatchRecyclePolicy, OwnedSwWatchdog, classify_dialog

        self.assertEqual(classify_dialog('SolidWorks', '是否保存对装配体的更改？'), 'dangerous_blocked')
        self.assertEqual(classify_dialog('提示', '文件只读，此旧版本模型在未来版本中将更新字体'), 'benign_auto_dismissable')
        # 哪怕同时含只读和保存，危险词严格压倒温和词
        self.assertEqual(classify_dialog('只读提示', '是否保存覆盖原文件？'), 'dangerous_blocked')
        self.assertEqual(classify_dialog('插件消息', '未知自定义提示'), 'unknown_manual_only')

        dismissed_hwnds: list[int] = []
        fake_dialogs = [
            {'hwnd': 101, 'pid': 4321, 'class_name': '#32770', 'title': 'SOLIDWORKS', 'body_text': '此文件为只读旧版本，正在重建'},
            {'hwnd': 102, 'pid': 4321, 'class_name': '#32770', 'title': 'SOLIDWORKS', 'body_text': '是否保存并覆盖当前零件？'},
            {'hwnd': 103, 'pid': 4321, 'class_name': '#32770', 'title': '提示', 'body_text': '未知阻塞框'},
            {'hwnd': 999, 'pid': 8888, 'class_name': '#32770', 'title': '他人SW窗口', 'body_text': '只读提示'},
        ]
        wd = OwnedSwWatchdog(
            4321,
            auto_dismiss_benign=True,
            part_timeout_s=1.0,
            enum_windows_fn=lambda _pid: fake_dialogs,
            dismiss_fn=lambda h: (dismissed_hwnds.append(h) or True),
        )
        evs = wd.poll_once()
        self.assertEqual(dismissed_hwnds, [101])
        self.assertEqual([e['action'] for e in evs], ['auto_dismissed_benign', 'blocked_dangerous_dialog', 'observed_manual_only'])
        self.assertFalse(any(e['hwnd'] == 999 for e in evs))

        policy = BatchRecyclePolicy(max_parts_per_session=25, max_private_mb=2800.0, memory_mb_fn=lambda _p: 3100.0)
        self.assertTrue(BatchRecyclePolicy(max_parts_per_session=25, max_private_mb=2800.0, memory_mb_fn=lambda _p: 900.0).should_recycle(25, 4321)[0])
        self.assertFalse(BatchRecyclePolicy(max_parts_per_session=25, max_private_mb=2800.0, memory_mb_fn=lambda _p: 900.0).should_recycle(5, 4321)[0])
        self.assertTrue(policy.should_recycle(3, 4321)[0])

    def test_laser_export_checkpoint_resume_reuses_completed_parts(self) -> None:
        from assembly_laser_export import export_assembly_laser_dxfs

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fx_path = base / 'fx.json'
            fx1 = {
                'configuration': '默认',
                'assembly_path': str(base / 'mock.SLDASM'),
                'parts': [
                    {'name': '侧护板', 'is_sheet_metal': True, 'source_sha256': 's1', 'thickness_mm': 4.0, 'flat_length_mm': 650.0, 'flat_width_mm': 120.0, 'bend_count': 1, 'unit_qty': 2},
                    {'name': '托架板', 'is_sheet_metal': True, 'source_sha256': 's2', 'thickness_mm': 3.0, 'flat_length_mm': 320.0, 'flat_width_mm': 90.0, 'bend_count': 2, 'unit_qty': 4, 'simulate_error': '模拟SW弹窗超时'},
                    {'name': '驱动轴', 'is_sheet_metal': False, 'source_sha256': 's3', 'unit_qty': 1, 'material': '45#钢'},
                ],
            }
            fx_path.write_text(json.dumps(fx1, ensure_ascii=False), encoding='utf-8')
            out_dir = base / 'laser_out'
            res1 = export_assembly_laser_dxfs(
                None,
                out_dir,
                sets_qty=2,
                order='ORD-R8',
                revision='R01',
                generate_excel=True,
                render_preview=False,
                offline_fixture=fx_path,
            )
            self.assertEqual(res1['status'], 'failed')
            self.assertEqual(len(res1['sheet_parts']), 1)
            self.assertEqual(len(res1['failed_parts']), 1)
            self.assertTrue((out_dir / 'job_checkpoint.json').is_file())
            part1_dxf = Path(res1['sheet_parts'][0]['dxf_path'])
            part1_mtime = part1_dxf.stat().st_mtime_ns
            part1_sha = res1['sheet_parts'][0]['dxf_sha256']

            # 修正 part 2 后开启断点续跑：part 1 原 DXF mtime/hash 原样保留，仅补跑失败件
            fx2 = json.loads(json.dumps(fx1))
            fx2['parts'][1].pop('simulate_error', None)
            fx_path.write_text(json.dumps(fx2, ensure_ascii=False), encoding='utf-8')
            res2 = export_assembly_laser_dxfs(
                None,
                out_dir,
                sets_qty=2,
                order='ORD-R8',
                revision='R01',
                generate_excel=True,
                render_preview=False,
                offline_fixture=fx_path,
                resume=True,
                retry_failed_only=True,
            )
            self.assertEqual(res2['status'], 'review_required')
            self.assertEqual(res2['failed_parts'], [])
            self.assertEqual(len(res2['sheet_parts']), 2)
            self.assertGreaterEqual(res2['stability']['reused_parts_count'], 2)
            self.assertTrue(res2['stability']['resumed'])
            self.assertFalse(res2['production_approved'])
            self.assertEqual(part1_dxf.stat().st_mtime_ns, part1_mtime)
            self.assertEqual(res2['sheet_parts'][0]['dxf_sha256'], part1_sha)

    def test_full_delivery_resume_and_ui_build_resume_command(self) -> None:
        import desktop as desktop_ui
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline
        import user_settings

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tpl_dir = detect_default_template_dir() or _make_synthetic_five_tpl(base)
            out_dir = base / 'full_resume_pack'
            cache_dir = base / 'cache'
            with patch.dict(os.environ, {'SW_AI_PREVIEW_CACHE_DIR': str(cache_dir)}):
                r1 = run_full_delivery_pipeline(
                    out_dir,
                    template_dir=tpl_dir,
                    machine_name='0.8米无动力滚筒线',
                    thickness_mm=3.0,
                    order='ORD-FD8',
                    revision='R01',
                    sets_qty=1,
                    offline=True,
                    render_preview=True,
                )
                self.assertFalse(r1['production_approved'])
                self.assertTrue((out_dir / 'job_checkpoint.json').is_file())

                r2 = run_full_delivery_pipeline(
                    out_dir,
                    template_dir=tpl_dir,
                    machine_name='0.8米无动力滚筒线',
                    thickness_mm=3.0,
                    order='ORD-FD8',
                    revision='R01',
                    sets_qty=1,
                    offline=True,
                    render_preview=True,
                    resume=True,
                )
                self.assertFalse(r2['production_approved'])
                self.assertIn('five_sheets', r2['resumed_stages'])
                self.assertIn('excel_summary', r2['resumed_stages'])
                self.assertIn('visual_review', r2['resumed_stages'])
                self.assertIn('workshop_package', r2['resumed_stages'])

            with (
                patch.dict(os.environ, {'LOCALAPPDATA': str(base), 'SW_AI_THEME': 'light'}),
                patch.object(user_settings, 'settings_path', lambda: base / 'settings.json'),
                patch.object(desktop_ui, '_THEME_PREFS', base / 'theme'),
                patch.object(desktop_ui, 'remember_theme', lambda _t: None),
            ):
                root = tk.Tk()
                try:
                    view = desktop_ui.Workbench(root)
                    delivery = view.switch_page('delivery')
                    root.update()
                    self.assertTrue(delivery.resume_pack_btn.winfo_ismapped())
                    kind, cmd, _ckpt = delivery.build_resume_command(out_dir)
                    self.assertEqual(kind, 'full_delivery')
                    self.assertIn('full-delivery', cmd)
                    self.assertIn('--resume', cmd)
                finally:
                    try:
                        view.close()
                    except Exception:
                        pass
                    try:
                        if root.winfo_exists():
                            root.destroy()
                    except Exception:
                        pass

    def test_runtime_selector_scoring_portable_doctor_and_build_dry_run(self) -> None:
        from runtime_env_selector import core_modules_for_platform, select_best_python_runtime

        all_core = {m: True for m in core_modules_for_platform()}
        fake_cands = [
            Path(r'C:\fake\conda\python.exe'),
            Path(r'C:\fake\broken\python.exe'),
            Path(r'C:\repo\runtime\python.exe'),
        ]

        def fake_probe(p: Path) -> dict:
            sp = str(p)
            if 'broken' in sp:
                return {'executable': sp, 'bits': 64, 'tk_ok': False, 'tk_zipfs_embedded': False, 'modules': {**all_core, 'ezdxf': False}}
            if 'conda' in sp:
                return {'executable': sp, 'bits': 64, 'tk_ok': True, 'tk_zipfs_embedded': False, 'is_conda': True, 'modules': {**all_core, 'openpyxl': True}}
            return {'executable': sp, 'bits': 64, 'tk_ok': True, 'tk_zipfs_embedded': True, 'is_bundled': True, 'modules': {**all_core}}

        sel = select_best_python_runtime(fake_cands, repo_root=Path(r'C:\repo'), probe_fn=fake_probe)
        self.assertEqual(sel['selected']['executable'], r'C:\repo\runtime\python.exe')
        self.assertGreater(sel['candidates'][0]['score'], sel['candidates'][1]['score'])
        self.assertGreater(sel['candidates'][1]['score'], sel['candidates'][2]['score'])

        doc_proc = subprocess.run(
            [sys.executable, '-X', 'utf8', str(ROOT / 'work' / 'portable_doctor.py')],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )
        self.assertEqual(doc_proc.returncode, 0, doc_proc.stderr + doc_proc.stdout)
        doc_json = json.loads(doc_proc.stdout)
        self.assertFalse(doc_json['cad_executed'])
        self.assertEqual(doc_json['status'], 'pass')
        self.assertIn('tk_zipfs_embedded', doc_json['tk_diagnostics'])
        self.assertTrue((ROOT / 'runtime' / 'doctor-latest.json').is_file())

        bld_proc = subprocess.run(
            [sys.executable, '-X', 'utf8', str(ROOT / 'work' / 'build_portable.py'), '--allow-dirty', '--dry-run'],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            check=False,
        )
        self.assertEqual(bld_proc.returncode, 0, bld_proc.stderr + bld_proc.stdout)
        bld_json = json.loads(bld_proc.stdout)
        self.assertEqual(bld_json['status'], 'dry_run')
        self.assertFalse(bld_json['customer_cad_included'])
        self.assertFalse(bld_json['solidworks_included'])
        self.assertTrue(bld_json['py_tag'].startswith('python'))
        self.assertIn(bld_json['tk_layout'], {'zipfs_embedded', 'conda_library_lib', 'cpython_tcl_dir'})
        self.assertGreater(bld_json['source_count'], 20)


if __name__ == '__main__':
    unittest.main()
