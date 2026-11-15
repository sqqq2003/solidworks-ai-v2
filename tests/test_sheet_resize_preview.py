import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import ezdxf
from sheet_resize_preview import preview_sheet_resize


def fixture(path,units=4):
    d=ezdxf.new();d.units=units;m=d.modelspace()
    m.add_lwpolyline([(0,0),(80,0),(80,50),(0,50)],close=True)
    m.add_circle((10,25),5);d.saveas(path)


class DimensionPreviewTests(unittest.TestCase):
    def test_preview_reuses_rules_and_never_allocates_cad_writer(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'part.dxf';fixture(p);before=p.read_bytes()
            values=dict(source=str(p),profile='1',thickness='4',uniform_scale='.75')
            with patch('sw_session.run_on_task_sta') as sta:
                kept=preview_sheet_resize(values,True);scaled=preview_sheet_resize(values,False)
            sta.assert_not_called();self.assertEqual(p.read_bytes(),before)
            self.assertEqual(kept['target_size_mm'],[60,37.5])
            self.assertIn('Φ10 × 1',kept['description']);self.assertIn('Φ7.5 × 1',scaled['description'])
            self.assertEqual(kept['thickness_mm'],4);self.assertFalse(kept['cad_executed'])
            self.assertFalse(kept['production_approved'])

    def test_missing_units_touching_hole_and_inner_selection_do_not_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'part.dxf';fixture(p)
            v=dict(source=str(p),profile='1',thickness='4',uniform_scale='.5')
            with self.assertRaisesRegex(ValueError,'超出或接触'):preview_sheet_resize(v,True)
            with self.assertRaisesRegex(ValueError,'外轮廓'):preview_sheet_resize(dict(v,profile='2'),False)
            fixture(p,0)
            with self.assertRaisesRegex(ValueError,'毫米'):preview_sheet_resize(v,False)

    def test_source_changed_during_analysis_is_refused(self):
        from cad_analyzer import analyze_cad_file
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'part.dxf';fixture(p);analysis=analyze_cad_file(p)
            def changed(*args):
                p.write_bytes(p.read_bytes()+b'\n');return analysis
            with patch('cad_analyzer.analyze_cad_file',side_effect=changed):
                with self.assertRaisesRegex(ValueError,'图纸在预览期间发生变化'):
                    preview_sheet_resize(dict(source=str(p),profile='1',thickness='4',uniform_scale=''),False)


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class DimensionPreviewUITests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench
        self.root=tk.Tk();self.view=Workbench(self.root);self.addCleanup(self.view.close)
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.source=Path(self.temp.name)/'part.dxf';fixture(self.source)
        for key,value in dict(source=str(self.source),profile='1',thickness='4',uniform_scale='.75').items():self.view.values[key].set(value)

    def wait(self):
        deadline=time.monotonic()+10
        while self.view.sheet_preview_running and time.monotonic()<deadline:
            self.root.update();time.sleep(.01)
        self.assertFalse(self.view.sheet_preview_running)

    def test_actual_button_displays_dimensions_without_approval_or_job(self):
        self.view.toggle_settings();self.root.update()
        self.view.preserve_circle_holes.set(True);self.view.confirmed.set(True)
        self.view.sheet_preview_button.invoke();self.wait()
        self.assertIn('60 × 37.5',self.view.sheet_preview_status.get())
        self.assertIn('Φ10',self.view.sheet_preview_status.get())
        self.assertFalse(self.view.confirmed.get());self.assertFalse(self.view.state['jobs'])
        self.root.update()
        label_bottom=self.view.sheet_preview_label.winfo_rooty()+self.view.sheet_preview_label.winfo_height()
        viewport_bottom=self.view.canvas.winfo_rooty()+self.view.canvas.winfo_height()
        self.assertLessEqual(label_bottom,viewport_bottom)
        self.view.values['uniform_scale'].set('.8')
        self.assertNotIn('60 × 37.5',self.view.sheet_preview_status.get())

    def test_parameter_change_discards_slow_result_and_singleflight(self):
        started=threading.Event();release=threading.Event();self.addCleanup(release.set)
        real=preview_sheet_resize
        def slow(*args):
            started.set();release.wait(5);return real(*args)
        with patch('sheet_resize_preview.preview_sheet_resize',side_effect=slow) as run:
            self.view.preview_sheet_dimensions();self.assertTrue(started.wait(2))
            self.view.preview_sheet_dimensions();self.assertEqual(run.call_count,1)
            self.view.values['uniform_scale'].set('.8');release.set();self.wait()
        self.assertNotIn('60 × 37.5',self.view.sheet_preview_status.get())
        self.assertIn('重新预览',self.view.sheet_preview_status.get())

    def test_changed_file_after_worker_result_cannot_display_stale_dimensions(self):
        result=preview_sheet_resize(dict(source=str(self.source),profile='1',thickness='4',uniform_scale='.75'))
        token=self.view.sheet_preview_token
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        self.view.sheet_preview_events.put((token,result,None));self.view._poll_sheet_preview()
        self.assertIn('图纸已变化',self.view.sheet_preview_status.get())
        self.assertFalse(self.view.state['jobs'])

    def test_preview_then_edit_requires_fresh_confirmation_and_source(self):
        from project_workbench import build_command
        root=Path(self.temp.name);exe=root/'SLDWORKS.exe';exe.touch()
        self.view.values['sw_exe'].set(str(exe));self.view.values['output'].set(str(root/'new.SLDPRT'))
        self.view.flat_only.set(True);self.view.action.set('原生生成')
        self.view.preview_sheet_dimensions();self.wait()
        self.view.confirmed.set(True);self.view.values['uniform_scale'].set('.8')
        self.assertFalse(self.view.confirmed.get())
        with patch('tkinter.messagebox.showerror') as error:
            self.assertFalse(self.view.append())
        error.assert_called_once();self.assertFalse(self.view.state['jobs'])
        self.view.confirmed.set(True);self.assertTrue(self.view.append())
        job=self.view.state['jobs'][0];self.assertEqual(job['uniform_scale'],.8)
        self.assertIn('--uniform-scale',build_command(job))
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        with self.assertRaisesRegex(ValueError,'source or options changed'):build_command(job)
