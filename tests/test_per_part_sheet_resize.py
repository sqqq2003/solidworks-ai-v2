# -*- coding: utf-8 -*-
"""逐件展开改尺寸、孔位规则、折弯碰撞拦截、下料 DXF 闭环、原图依据与桌面联动测试。"""

from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
from subprocess import CompletedProcess
import sys
import tempfile
from types import SimpleNamespace as NS
import time
import unittest
from unittest.mock import patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


def _two_part_fixture(path: Path) -> None:
    """Part 1: 200x100 with asymmetric corner chamfer (unique frame) & 3 linear Ø10 holes; Part 2: 300x50 with 1 Ø8 hole."""
    doc = ezdxf.new('R2010')
    doc.units = 4
    m = doc.modelspace()
    # Part 1 outer (asymmetric notch so outer_frame_ambiguous does not trigger)
    m.add_lwpolyline([(0, 0), (190, 0), (200, 10), (200, 100), (0, 100)], close=True)
    for hx in (40.0, 100.0, 160.0):
        m.add_circle((hx, 50.0), 5.0)
    # Part 2 outer (also asymmetric chamfer)
    m.add_lwpolyline([(300, 0), (592, 0), (600, 8), (600, 50), (300, 50)], close=True)
    m.add_circle((450.0, 25.0), 4.0)
    doc.saveas(path)


def _write_analysis_profile_dxf(analysis, profile_index: int, out_path: Path) -> None:
    """Synthesize a clean 2D flat cutting DXF directly from the target DrawingAnalysis profile."""
    from cad_analyzer import primitive_bounds
    from profile_selection import contained_hole_indices

    doc = ezdxf.new('R2010')
    doc.units = 4
    m = doc.modelspace()
    outer = analysis.profiles[profile_index]
    b = primitive_bounds(outer)
    ox = (b[0] + b[2]) / 2.0
    oy = (b[1] + b[3]) / 2.0

    def shift(pt):
        return (pt[0] - ox, pt[1] - oy)

    pts = [shift(p) for p in outer.points]
    if len(pts) >= 2 and math.dist(pts[0], pts[-1]) <= 1e-6:
        pts = pts[:-1]
    m.add_lwpolyline(pts, close=True)
    for hi in contained_hole_indices(analysis.profiles, profile_index):
        hole = analysis.profiles[hi]
        if hole.kind.upper() == 'CIRCLE' and hole.circle_center is not None and hole.circle_radius is not None:
            m.add_circle(shift(hole.circle_center), float(hole.circle_radius))
        else:
            hpts = [shift(p) for p in hole.points]
            if len(hpts) >= 2 and math.dist(hpts[0], hpts[-1]) <= 1e-6:
                hpts = hpts[:-1]
            m.add_lwpolyline(hpts, close=True)
    doc.saveas(out_path)


class PerPartResizeGeometryTests(unittest.TestCase):
    def test_two_parts_resize_only_target_across_all_rules_and_keeps_editable_pattern(self):
        from cad_analyzer import analyze_cad_file, primitive_bounds
        from batch_export import discover_sheet_parts
        from native_hole_patterns import plan_native_hole_cuts
        from profile_selection import contained_hole_indices
        from sheet_part_resize import apply_part_resize

        with tempfile.TemporaryDirectory() as folder:
            src = Path(folder) / 'two_parts.dxf'
            _two_part_fixture(src)
            base = analyze_cad_file(src)
            jobs = [j for j in discover_sheet_parts(base) if not j.text_frame]
            p1, p2 = jobs[0], jobs[1]
            p2_bounds_orig = primitive_bounds(base.profiles[p2.profile_index])
            p2_holes_orig = [
                (base.profiles[i].circle_center, base.profiles[i].circle_radius)
                for i in contained_hole_indices(base.profiles, p2.profile_index)
            ]

            for mode, preserve, exp_size, exp_hole_xs, exp_r, exp_pitch in (
                ('length_proportional_holes', True, (240.0, 100.0), (28.0, 100.0, 172.0), 5.0, 72.0),
                ('length_keep_holes', True, (240.0, 100.0), (40.0, 100.0, 160.0), 5.0, 60.0),
                ('uniform_scale', True, (240.0, 120.0), (28.0, 100.0, 172.0), 5.0, 72.0),
                ('uniform_scale', False, (240.0, 120.0), (28.0, 100.0, 172.0), 6.0, 72.0),
            ):
                with self.subTest(mode=mode, preserve=preserve):
                    resized, summary = apply_part_resize(
                        base,
                        p1.profile_index,
                        {
                            'label': p1.label,
                            'profile': p1.profile_index + 1,
                            'mode': mode,
                            'target_length_mm': 240.0,
                            'preserve_hole_size': preserve,
                        },
                    )
                    b1 = primitive_bounds(resized.profiles[p1.profile_index])
                    self.assertAlmostEqual(b1[2] - b1[0], exp_size[0], places=4)
                    self.assertAlmostEqual(b1[3] - b1[1], exp_size[1], places=4)
                    # Symmetric from center x=100
                    self.assertAlmostEqual((b1[0] + b1[2]) / 2.0, 100.0, places=4)
                    self.assertFalse(summary['thickness_scaled'])

                    h1_ids = contained_hole_indices(resized.profiles, p1.profile_index)
                    holes_1 = sorted(
                        (resized.profiles[i].circle_center[0], resized.profiles[i].circle_center[1], resized.profiles[i].circle_radius)
                        for i in h1_ids
                    )
                    self.assertEqual(len(holes_1), 3)
                    for (hx, hy, hr), exp_x in zip(holes_1, exp_hole_xs):
                        self.assertAlmostEqual(hx, exp_x, places=4)
                        self.assertAlmostEqual(hy, 50.0, places=4)
                        self.assertAlmostEqual(hr, exp_r, places=4)

                    # Untouched Part 2 retains exact original size and holes
                    b2 = primitive_bounds(resized.profiles[p2.profile_index])
                    self.assertEqual(b2, p2_bounds_orig)
                    h2 = [
                        (resized.profiles[i].circle_center, resized.profiles[i].circle_radius)
                        for i in contained_hole_indices(resized.profiles, p2.profile_index)
                    ]
                    self.assertEqual(h2, p2_holes_orig)

                    # Regular hole group on Part 1 plans as editable native seed-cut linear pattern
                    hole_profiles = [(resized.profiles[i], b1) for i in h1_ids]
                    routing = plan_native_hole_cuts(hole_profiles, rectangular_blank=True, origin_xy_mm=[b1[0], b1[1]])
                    pat_jobs = [job for job in routing['jobs'] if job['pattern'] is not None]
                    self.assertEqual(len(pat_jobs), 1)
                    self.assertEqual(pat_jobs[0]['pattern']['type'], 'linear')
                    self.assertEqual(pat_jobs[0]['pattern']['count'], 3)
                    self.assertAlmostEqual(pat_jobs[0]['pattern']['pitch_mm'], exp_pitch, places=4)

    def test_bent_part_resize_allows_safe_clearance_and_blocks_bend_crossing_before_sw(self):
        from cad_analyzer import analyze_cad_file, primitive_bounds
        from batch_export import discover_sheet_parts
        from profile_selection import contained_hole_indices
        from sheet_part_resize import apply_part_resize
        import sw_tool_cli as cli

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / 'bent_part.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            m = doc.modelspace()
            # 200x100 bracket, bend line asymmetric at x=75, holes at x=40 (left flange) and x=160 (right flange)
            m.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
            m.add_line((75, 0), (75, 100), dxfattribs={'color': 1})
            m.add_circle((40, 50), 5.0)
            m.add_circle((160, 50), 5.0)
            doc.saveas(src)

            base = analyze_cad_file(src)
            jobs = [j for j in discover_sheet_parts(base) if not j.text_frame]
            p1 = jobs[0]

            # Expanding symmetrically under both proportional and keep-position keeps safe clearance
            for mode in ('length_proportional_holes', 'length_keep_holes'):
                resized, _ = apply_part_resize(
                    base,
                    p1.profile_index,
                    {
                        'label': p1.label,
                        'profile': p1.profile_index + 1,
                        'mode': mode,
                        'target_length_mm': 260.0,
                        'preserve_hole_size': True,
                    },
                )
                b = primitive_bounds(resized.profiles[p1.profile_index])
                self.assertAlmostEqual(b[2] - b[0], 260.0, places=4)
                for hi in contained_hole_indices(resized.profiles, p1.profile_index):
                    self.assertAlmostEqual(resized.profiles[hi].circle_radius, 5.0, places=4)

            # Shrinking with keep_position_keep_size from 200 to 120 moves scaled bend x=75 -> 85, still okay,
            # whereas expanding with asymmetric bend x=112 from 200 to 600 moves scaled bend (100 + (112-100)*3 = 136)...
            # Test explicit collision case: hole at x=90 with bend at x=75, shrink to 100 (scaled bend=87.5 -> distance <= 5+tol!)
            bad_src = root / 'bend_collision.dxf'
            doc2 = ezdxf.new('R2010')
            doc2.units = 4
            m2 = doc2.modelspace()
            m2.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
            m2.add_line((75, 0), (75, 100), dxfattribs={'color': 1})
            m2.add_circle((90, 50), 5.0)
            doc2.saveas(bad_src)
            bad_base = analyze_cad_file(bad_src)
            bad_job = [j for j in discover_sheet_parts(bad_base) if not j.text_frame][0]
            bad_spec = {
                'label': bad_job.label,
                'profile': bad_job.profile_index + 1,
                'mode': 'length_keep_holes',
                'target_length_mm': 100.0,
                'preserve_hole_size': True,
            }
            with self.assertRaisesRegex(ValueError, '折弯线冲突'):
                apply_part_resize(bad_base, bad_job.profile_index, bad_spec)

            # CLI preflight must block before starting SolidWorks session
            exe = root / 'SLDWORKS.exe'
            exe.touch()
            with patch('sw_session.run_on_task_sta') as sta, patch.object(cli, 'emit') as emit:
                rc = cli.main([
                    '--mode', 'sheet', '--batch', '--input', str(bad_src),
                    '--batch-out-dir', str(root / 'never'),
                    '--batch-label', bad_job.label,
                    '--thickness', '2', '--radius', '1', '--angle', '90',
                    '--batch-part-resize', json.dumps(bad_spec, ensure_ascii=False),
                    '--sw-exe', str(exe),
                ])
            self.assertEqual(rc, 2)
            sta.assert_not_called()
            self.assertTrue(any(c.kwargs.get('cad_executed') is False for c in emit.call_args_list if c.args[0] == 'error'))


class BatchResizeDeliveryEndToEndTests(unittest.TestCase):
    def test_batch_cli_delivery_verifies_resized_part_and_untouched_sibling(self):
        from batch_sheet_delivery import validate_batch_delivery_event, summarize_batch_delivery
        from cad_analyzer import analyze_cad_file, primitive_bounds
        from desktop_jobs import confirm_sheet_batch, confirm_sheet_retry, read_sheet_batch, retryable_sheet_labels
        from profile_sanitize import densify_closed_profile
        from project_workbench import build_command, execute_job
        import sw_tool_cli as cli

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            src = root / 'batch_resize.dxf'
            _two_part_fixture(src)
            exe = root / 'SLDWORKS.exe'
            exe.touch()

            prepared = read_sheet_batch(src, None)
            parts = [p for p in prepared[2] if not p.text_frame]
            p1, p2 = parts[0], parts[1]
            labels = [p1.label, p2.label]
            resize_p1 = {
                'label': p1.label,
                'profile': p1.profile_index + 1,
                'mode': 'length_keep_holes',
                'target_length_mm': 240.0,
                'preserve_hole_size': True,
            }
            out_dir = root / '交付输出'
            job, plan = confirm_sheet_batch(
                src,
                prepared,
                labels,
                sw_exe=str(exe),
                output_dir=out_dir,
                thickness=3.0,
                radius=1.0,
                angle=90.0,
                delivery=True,
                part_resizes=[resize_p1],
                part_thickness_overrides={p1.label: 2.0},
            )
            self.assertEqual([r['thickness_mm'] for r in plan], [2.0, 3.0])
            cmd = build_command(job)
            self.assertIn('--batch-part-resize', cmd)
            self.assertIn('--batch-part-thickness', cmd)

            # Tampering confirmation digest rejects command build
            tampered = json.loads(json.dumps(job))
            tampered['part_resizes'][0]['target_length_mm'] = 260.0
            with self.assertRaises(ValueError):
                build_command(tampered)
            tampered2 = json.loads(json.dumps(job))
            tampered2['part_thickness_overrides'][p1.label] = 4.0
            with self.assertRaises(ValueError):
                build_command(tampered2)

            # Execute CLI batch runner with mocked native generator + synthetic accurate flat DXF export
            args = cli.build_parser().parse_args(cmd[cmd.index('--mode'):])
            generated_analyses = {}
            part_by_path = {}

            def fake_gen(analysis_arg, prof_idx, bend_idxs, thk_mm, rad_mm, ang_deg, out_path, **kwargs):
                out_path.write_bytes(f'model:{prof_idx}:{thk_mm}'.encode('utf-8'))
                generated_analyses[prof_idx] = (analysis_arg, thk_mm, kwargs.get('cad_import'))
                part_by_path[str(out_path.resolve())] = (analysis_arg, prof_idx)
                return NS(
                    path=out_path, auto_bent=False, auto_bend_abandoned=False, auto_bend_attempts=0,
                    bend_count=0, auto_bend_failed_count=0, cad_imported=False, bend_sketch_line_count=0,
                    k_factor_readback=None, bend_allowance_verified=True, bend_deduction_readback_mm=None,
                )

            def fake_export_dxf(part_path, target_dxf, *, purpose):
                part_analysis, prof_idx = part_by_path[str(Path(part_path).resolve())]
                _write_analysis_profile_dxf(part_analysis, prof_idx, Path(target_dxf))

            emitted = []
            with patch('batch_export._recycle_solidworks_if_heavy'), \
                    patch('batch_export.generate_sheet_metal_with_relief_retries', side_effect=fake_gen), \
                    patch('solidworks_generator.export_flat_pattern_dxf', side_effect=fake_export_dxf), \
                    patch('sw_tool_cli.verify_saved_sheet', return_value={'sheet_parameters_verified': True}), \
                    patch.object(cli, 'emit', side_effect=lambda ev, **kw: emitted.append({'event': ev, **kw})):
                rc = cli.run_sheet_batch(args)

            self.assertEqual(rc, 0)
            # Resized part received cad_import=False and 240x100 geometry; P2 received unmodified 300x50
            a1, t1, cad_imp1 = generated_analyses[p1.profile_index]
            a2, t2, cad_imp2 = generated_analyses[p2.profile_index]
            self.assertIs(cad_imp1, False)
            self.assertIsNone(cad_imp2)
            self.assertEqual(t1, 2.0)
            self.assertEqual(t2, 3.0)
            b1 = primitive_bounds(densify_closed_profile(a1.profiles[p1.profile_index]))
            b2 = primitive_bounds(densify_closed_profile(a2.profiles[p2.profile_index]))
            self.assertAlmostEqual(b1[2] - b1[0], 240.0, places=4)
            self.assertAlmostEqual(b2[2] - b2[0], 300.0, places=4)

            done_ev = next(e for e in emitted if e['event'] == 'done')
            self.assertFalse(done_ev['mechanical_acceptance'] == 'verified')
            verified_paths = validate_batch_delivery_event(done_ev, job)
            self.assertEqual(len(verified_paths), 2)
            summary = summarize_batch_delivery(done_ev, job)
            self.assertTrue(summary['batch_delivery_verified'])
            self.assertEqual(summary['hole_checks_matched'], 2)

            p1_notes = Path(done_ev['deliveries'][0]['sheet_delivery']['directory']) / '尺寸与工艺说明.txt'
            note_text = p1_notes.read_text(encoding='utf-8-sig')
            self.assertIn('保持原孔位坐标与原孔径不变', note_text)
            self.assertIn('板厚保持 2 mm', note_text)

            # Confirm tampering cutting DXF hole fails validate_batch_delivery_event
            p1_dxf = Path(done_ev['deliveries'][0]['sheet_delivery']['directory']) / '下料.DXF'
            d = ezdxf.readfile(p1_dxf)
            next(iter(d.modelspace().query('CIRCLE'))).dxf.radius = 9.0
            d.saveas(p1_dxf)
            with self.assertRaises(ValueError):
                validate_batch_delivery_event(done_ev, job)

            retry_src_dir = root / '重试来源目录'
            kept_model = retry_src_dir / 'kept.SLDPRT'
            job_retry_base, _ = confirm_sheet_batch(
                src,
                prepared,
                labels,
                sw_exe=str(exe),
                output_dir=retry_src_dir,
                thickness=3.0,
                radius=1.0,
                angle=90.0,
                delivery=False,
                part_resizes=[resize_p1],
                part_thickness_overrides={p1.label: 2.0},
            )
            fake_parts = [
                {'label': p1.label, 'profile': p1.profile_index + 1, 'status': 'failed'},
                {'label': p2.label, 'profile': p2.profile_index + 1, 'status': 'passed', 'path': str(kept_model)},
            ]
            from batch_export import SheetPartResult, summarize_sheet_batch_accounting
            acc = summarize_sheet_batch_accounting(parts, [
                SheetPartResult(p1, False, retryable=True, error='synthetic'),
                SheetPartResult(p2, True, path=kept_model),
            ])
            fake_done = dict(
                event='done', kind='sheet_batch', status='degraded', selected_labels=labels,
                ok=1, failed=1, not_run=[], output_dir=str(retry_src_dir), parts=fake_parts, accounting=acc,
            )

            def fake_retry_runner(*a, **kw):
                retry_src_dir.mkdir(parents=True, exist_ok=True)
                kept_model.write_bytes(b'kept model')
                return CompletedProcess([], 3, json.dumps(fake_done), '')

            with patch('project_workbench.uses_native_session', return_value=False):
                fake_row = execute_job(job_retry_base, runner=fake_retry_runner)
            self.assertEqual(retryable_sheet_labels(job_retry_base, fake_row), [p1.label])
            retry = confirm_sheet_retry(job_retry_base, fake_row, [p1.label], root / '重试目录')
            self.assertEqual(retry['part_resizes'], [resize_p1])
            self.assertEqual(retry['part_thickness_overrides'], {p1.label: 2.0})


class DrawingEvidenceAndInstructionTests(unittest.TestCase):
    def test_mixed_drawing_evidence_and_sheet_instruction_parser(self):
        from design_instruction import parse_existing_part_resize, parse_sheet_part_resize
        from sheet_batch_review import inspect_sheet_batch

        with tempfile.TemporaryDirectory() as folder:
            dxf = Path(folder) / 'mixed_evidence.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            m = doc.modelspace()
            m.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
            m.add_line((100, 0), (100, 100), dxfattribs={'color': 1})
            for hx in (40.0, 100.0, 160.0):
                m.add_circle((hx, 50.0), 5.0)
            m.add_text('3', dxfattribs={'insert': (100, 130), 'height': 20})
            m.add_text('×2件', dxfattribs={'insert': (100, 112), 'height': 10})
            m.add_text('打码线', dxfattribs={'insert': (208, 70), 'height': 5})
            doc.saveas(dxf)

            rep = inspect_sheet_batch(dxf)
            cand = rep['candidates'][0]
            self.assertEqual(cand['part_type'], '钣金折弯件')
            self.assertEqual(len(cand['holes']), 3)
            self.assertEqual(cand['hole_pattern_hints'][0]['count'], 3)
            self.assertAlmostEqual(cand['hole_pattern_hints'][0]['diameter_mm'], 10.0)
            self.assertIsNotNone(cand['evidence']['thickness']['source_xy'])
            self.assertIsNotNone(cand['evidence']['quantity']['source_xy'])
            self.assertTrue(cand['evidence']['special_notes'])

        # Instruction parser discrimination
        self.assertIsNone(parse_sheet_part_resize('把这根滚筒加长 20 mm'))
        self.assertEqual(parse_existing_part_resize('把这根滚筒加长 20 mm'), 20.0)
        self.assertEqual(
            parse_sheet_part_resize('把这件加长 20 mm，保持孔位'),
            {'delta_mm': 20.0, 'target_length_mm': None, 'mode': 'length_keep_holes', 'preserve_hole_size': True},
        )
        self.assertEqual(
            parse_sheet_part_resize('当前零件长度改为 240 mm 等比缩放'),
            {'delta_mm': None, 'target_length_mm': 240.0, 'mode': 'uniform_scale', 'preserve_hole_size': True},
        )
        self.assertIsNone(parse_sheet_part_resize('加长 10 mm 还是 20 mm'))


@unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'desktop display unavailable')
class SheetResizeAndAIDrawerUITests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench
        import user_settings

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        cfg = Path(self._tmp.name) / 'settings.json'
        self._patch = patch.object(user_settings, 'settings_path', return_value=cfg)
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

    def test_canvas_per_part_resize_inspector_evidence_and_ai_drawer_flow(self):
        import tkinter as tk

        dxf = Path(self._tmp.name) / 'ui_two_parts.dxf'
        _two_part_fixture(dxf)
        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        # AI drawer starts collapsed and creates zero Toplevel popups
        self.assertFalse(self.view.ai_drawer_open)
        toplevels_before = {w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}

        sheet_page = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sheet_page.report is not None and not sheet_page.is_busy()))

        # Holes drawn + inspector updated for Part 1
        ovals = [i for i in sheet_page.canvas.find_all() if sheet_page.canvas.type(i) == 'oval']
        self.assertGreaterEqual(len(ovals), 4)
        self.assertIn('P01', sheet_page.insp_title_var.get())
        self.assertIn('可编辑阵列', sheet_page.insp_diff_var.get())
        self.assertIn('3×Ø10', sheet_page.insp_diff_var.get())

        # Toggle AI drawer on-demand (still zero Toplevel popups)
        self.view.ai_drawer_btn.invoke()
        self.root.update()
        self.assertTrue(self.view.ai_drawer_open)
        self.assertTrue(self.view.ai_drawer.winfo_ismapped())
        self.assertEqual({w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)}, toplevels_before)
        self.assertIn('P01', self.view.ai_context_var.get())

        # Ask AI drawer to resize selected part -> fills draft without confirming or running CAD
        self.view.ai_drawer_input.insert('1.0', '把这件加长 40 mm，保持孔位')
        self.view._send_drawer_ai()
        self.root.update()
        first_prof = sheet_page.selected_profile
        self.assertEqual(sheet_page.length_var.get(), '240')
        self.assertEqual(sheet_page.part_resize_modes[first_prof], ('length_keep_holes', True))
        self.assertNotIn(first_prof, sheet_page.confirmed_lengths)
        self.assertEqual(self.view.state['jobs'], [])
        self.assertIn('240 mm', self.view.ai_drawer_log.get('1.0', 'end'))

        # Confirm length & apply per-part thickness in-place, then submit generation
        sheet_page._confirm_length()
        sheet_page.apply_selected_thickness('2.0')
        sheet_page.thickness_var.set('3.0')
        sheet_page.confirmed_var.set(True)

        captured = []
        with patch.dict(sheet_page.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sheet_page.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(len(captured), 1)
        job = captured[0]
        self.assertEqual(len(job['part_resizes']), 1)
        self.assertEqual(job['part_resizes'][0]['profile'], first_prof)
        self.assertEqual(job['part_resizes'][0]['mode'], 'length_keep_holes')
        self.assertEqual(job['part_resizes'][0]['target_length_mm'], 240.0)
        p1_label = sheet_page._by_profile[first_prof]['label']
        self.assertEqual(job['part_thickness_overrides'], {p1_label: 2.0})


if __name__ == '__main__':
    unittest.main()
