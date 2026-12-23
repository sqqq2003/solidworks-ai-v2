import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import ezdxf
from cad_analyzer import analyze_dxf
from plate_variant import prepare_plate_variant
from project_workbench import build_command,confirm_job,execute_job,uses_native_session


def fixture(root):
    source=root/'四孔板.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
    for point in [(10,10),(90,10),(10,50),(90,50)]:s.add_circle(point,2)
    doc.saveas(source);exe=root/'SLDWORKS.exe';exe.write_bytes(b'fake; never executed')
    return source,exe


class PlateQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.source,self.exe=fixture(self.root)
        request=prepare_plate_variant(analyze_dxf(self.source),0,2,160,80,'preserve_edge_margins')
        self.job=confirm_job({'kind':'plate_variant','action':'generate','source':str(self.source),'sw_exe':str(self.exe),
            'output':str(self.root/'new-result'),'plate_request':request})

    def test_native_queue_keeps_exact_review_payload_and_argument_array(self):
        command=build_command(self.job)
        self.assertTrue(uses_native_session(self.job));self.assertIn('--live',command)
        self.assertEqual(json.loads(command[command.index('--reviewed-request-json')+1]),self.job['plate_request'])
        changed={**self.job,'output':str(self.root/'different')}
        with self.assertRaises(ValueError):build_command(changed)
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        with self.assertRaises(ValueError):build_command(self.job)

    def payload(self,valid=True):
        folder=Path(self.job['output']);folder.mkdir()
        hashes={}
        for name in ('baseline.SLDPRT','variant.SLDPRT','cutting.DXF','尺寸与工艺说明.txt'):
            path=folder/name;path.write_bytes(b'offline test fixture, not CAD')
            hashes[name]=hashlib.sha256(path.read_bytes()).hexdigest()
        return {'status':'native_variant_verified','production_approved':False,'request':self.job['plate_request'],
            'equations_persisted':valid,'source_and_baseline_unchanged':True,
            'reopened_geometry':{'hole_centers_and_radius_verified':True},'artifact_sha256':hashes}

    def test_zero_exit_without_native_receipts_is_refused(self):
        def runner(*args,**kwargs):return NS(returncode=0,stdout=json.dumps(self.payload(False)),stderr='')
        result=execute_job(self.job,runner=runner)
        self.assertEqual(result['status'],'failed');self.assertFalse(result['cad_verified'])

    def test_product_hashes_and_result_directory_are_verified_in_mock_queue_contract(self):
        def runner(*args,**kwargs):return NS(returncode=0,stdout=json.dumps(self.payload()),stderr='')
        result=execute_job(self.job,runner=runner)
        self.assertEqual(result['status'],'reopen_geometry_verified')
        self.assertEqual(result['output_dir'],self.job['output']);self.assertEqual(result['mechanical_acceptance'],'unverified')

    def test_missing_product_is_refused_despite_success_receipts(self):
        def runner(*args,**kwargs):
            payload=self.payload();(Path(self.job['output'])/'cutting.DXF').unlink()
            return NS(returncode=0,stdout=json.dumps(payload),stderr='')
        self.assertEqual(execute_job(self.job,runner=runner)['status'],'failed')

    def test_reviewed_cli_payload_mismatch_is_rejected_before_starting_solidworks(self):
        import sys
        sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'work'))
        import resize_plate
        request=dict(self.job['plate_request']);request['policy']='fixed_pitch'
        args=['resize_plate',str(self.source),'--thickness','2','--width','160','--height','80',
              '--policy','preserve_edge_margins','--reviewed-request-json',json.dumps(request),'--live',
              '--sw-exe',str(self.exe),'--out',self.job['output']]
        with patch('sys.argv',args),patch('sw_owned_launch.owned_solidworks') as owned,patch('builtins.print'),patch('app_logging.bootstrap'),patch('logging.basicConfig'):
            self.assertEqual(resize_plate.main(),1)
        owned.assert_not_called();self.assertFalse(Path(self.job['output']).exists())


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class PlateFormTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from plate_variant_ui import PlateVariantWindow
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.folder=Path(self.temp.name)
        self.source,self.exe=fixture(self.folder);self.queued=[]
        self.root=tk.Tk();self.addCleanup(self.destroy_root)
        self.panel=PlateVariantWindow(self.root,lambda job:self.queued.append(job),{'source':str(self.source),'thickness':'2','sw_exe':str(self.exe)})
        self.addCleanup(self.panel.close)
        for key,value in [('width','160'),('height','80'),('parent',str(self.folder))]:self.panel.values[key].set(value)

    def destroy_root(self):
        try:self.root.destroy()
        except self.panel.tk.TclError:pass

    def wait_preview(self):
        deadline=time.monotonic()+5
        while self.panel.busy and time.monotonic()<deadline:self.root.update();time.sleep(.02)
        self.root.update();self.assertFalse(self.panel.busy)

    def test_preview_invalidates_on_edit_and_queue_submission_never_runs_cad(self):
        with patch('sw_session.require_model_write') as guard:
            self.panel.preview();self.wait_preview()
            self.assertIsNotNone(self.panel.request);self.assertGreater(len(self.panel.canvas.find_all()),0)
            self.panel.confirmed.set(True);self.assertTrue(self.panel.enqueue())
        guard.assert_not_called();self.assertEqual(len(self.queued),1)
        self.panel.values['width'].set('180')
        self.assertIsNone(self.panel.request);self.assertFalse(self.panel.confirmed.get())
        self.assertEqual(self.queued[0]['plate_request']['target_size_mm'],[160,80])
        self.assertFalse(self.panel.enqueue())

    def test_old_preview_response_is_discarded_after_new_input(self):
        entered=threading.Event();release=threading.Event()
        from plate_variant import prepare_plate_variant as real
        def delayed(*args,**kwargs):entered.set();release.wait(2);return real(*args,**kwargs)
        with patch('plate_variant.prepare_plate_variant',side_effect=delayed):
            self.panel.preview();self.assertTrue(entered.wait(2));self.panel.values['width'].set('200');release.set();self.wait_preview()
        self.assertIsNone(self.panel.request);self.assertFalse(self.panel.confirmed.get())

    def test_submit_controls_remain_visible_at_minimum_size(self):
        self.panel.window.geometry('760x680');self.root.update()
        button=self.panel.queue_button
        self.assertTrue(button.winfo_ismapped())
        self.assertLessEqual(button.winfo_rooty()+button.winfo_height(),self.panel.window.winfo_rooty()+self.panel.window.winfo_height())

    def test_main_parametric_entry_exposes_plate_form_without_switching_job_mode(self):
        from desktop_ui import Workbench
        view=Workbench(self.root);self.addCleanup(view.close)
        panel=view.open_parametric_modeling()
        panel.plate_variant_button.invoke();self.root.update()
        self.assertTrue(any(getattr(w,'title',lambda:'' )()=='平板长宽改型' for w in self.root.winfo_children() if w.winfo_class()=='Toplevel'))
        panel.close()

    def test_fixed_pitch_preview_explains_changed_right_and_top_margins(self):
        from plate_variant_ui import POLICIES
        self.panel.values['policy'].set(next(label for label,value in POLICIES.items() if value=='fixed_pitch'))
        self.panel.preview();self.wait_preview()
        self.assertEqual(self.panel.request['policy'],'fixed_pitch')
        self.assertEqual(self.panel.request['solution']['parameters']['pitch_xy_mm'],[80,40])
        self.assertIn('右70',self.panel.summary.get());self.assertIn('上30',self.panel.summary.get())
        self.assertIn('板厚 2',self.panel.summary.get())

    def test_wide_plate_preview_fits_real_canvas_at_minimum_window(self):
        self.panel.window.geometry('760x680');self.panel.values['width'].set('1600');self.root.update()
        self.panel.preview();self.wait_preview()
        bounds=self.panel.canvas.bbox('all')
        self.assertLessEqual(bounds[2],self.panel.canvas.winfo_width())
        self.assertLessEqual(bounds[3],self.panel.canvas.winfo_height())

    def test_busy_queue_rejection_is_visible_and_requires_fresh_confirmation(self):
        self.panel.on_queue=lambda job:False
        self.panel.preview();self.wait_preview();self.panel.confirmed.set(True)
        self.assertFalse(self.panel.enqueue());self.assertIn('未加入队列',self.panel.status.get())
        self.assertFalse(self.panel.confirmed.get());self.assertIsNotNone(self.panel.request)
        self.assertEqual(str(self.panel.queue_button.cget('state')),'disabled')

    def test_externally_changed_source_clears_old_preview_before_queue(self):
        self.panel.preview();self.wait_preview();self.panel.confirmed.set(True)
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        with patch('tkinter.messagebox.showerror') as message:
            self.assertFalse(self.panel.enqueue())
        message.assert_called_once();self.assertFalse(self.queued)
        self.assertIsNone(self.panel.request);self.assertFalse(self.panel.confirmed.get())
        self.assertIn('旧审核已清除',self.panel.status.get())

    def test_closing_form_during_preview_drops_late_response_without_tk_access(self):
        entered=threading.Event();release=threading.Event();finished=threading.Event()
        from plate_variant import prepare_plate_variant as real
        def delayed(*args,**kwargs):
            entered.set();release.wait(2)
            try:return real(*args,**kwargs)
            finally:finished.set()
        errors=[];self.root.report_callback_exception=lambda *args:errors.append(args)
        with patch('plate_variant.prepare_plate_variant',side_effect=delayed):
            self.panel.preview();self.assertTrue(entered.wait(2));self.panel.close();release.set();self.assertTrue(finished.wait(3));self.root.update()
        self.assertTrue(self.panel.closed);self.assertIsNone(self.panel.request);self.assertFalse(errors);self.assertFalse(self.queued)

    def test_result_card_opens_exact_directory_only_on_user_click(self):
        from desktop_ui import Workbench
        view=Workbench(self.root);self.addCleanup(view.close)
        with patch('desktop_ui.sys.platform','win32'),patch('desktop_ui.os.startfile',create=True) as launch:
            card=view.add_message('执行结果','已完成本次样件',output_dir=str(self.folder))
            launch.assert_not_called()
            button=next(widget for widget in card.winfo_children() if 'text' in widget.keys() and widget.cget('text')=='打开结果文件夹')
            button.invoke();launch.assert_called_once_with(str(self.folder.resolve()))

    def test_preview_outlines_remain_visible_when_theme_changes_and_after_redraw(self):
        import desktop_ui
        view=desktop_ui.Workbench(self.root);self.addCleanup(view.close)
        self.panel.preview();self.wait_preview();original=view.theme
        def luminance(color):
            channels=[value/65535 for value in self.root.winfo_rgb(color)]
            values=[v/12.92 if v<=.04045 else ((v+.055)/1.055)**2.4 for v in channels]
            return sum(a*b for a,b in zip(values,[.2126,.7152,.0722]))
        with patch('desktop_ui.remember_theme'):
            try:
                for theme in ('dark','light'):
                    view.set_theme(theme);self.root.update()
                    for redraw in (False,True):
                        if redraw:self.panel._draw()
                        background=luminance(self.panel.canvas.cget('bg'))
                        for item in self.panel.canvas.find_all():
                            ink=luminance(self.panel.canvas.itemcget(item,'outline'))
                            self.assertGreaterEqual((max(ink,background)+.05)/(min(ink,background)+.05),3)
            finally:view.set_theme(original)

    def test_linear_row_uses_same_form_and_reports_one_spacing(self):
        from test_linear_plate_variant import row_dxf
        row_dxf(self.source)
        self.panel.values['width'].set('1200');self.panel.values['height'].set('140')
        self.panel.preview();self.wait_preview()
        self.assertIsNotNone(self.panel.request)
        self.assertIn('单排孔距',self.panel.summary.get());self.assertIn('孔数 10',self.panel.summary.get())
        self.assertEqual(self.panel.request['solution']['instance_count'],10)
        self.panel.confirmed.set(True);self.assertTrue(self.panel.enqueue())
        self.assertEqual(self.queued[0]['kind'],'plate_variant')

    def test_part_inventory_is_readonly_and_does_not_fill_thickness_or_auto_queue(self):
        self.panel.values['thickness'].set('')
        with patch('sw_session.require_model_write') as guard:
            self.panel.discover();self.wait_preview()
        guard.assert_not_called();self.assertIsNotNone(self.panel.part_assessment)
        self.assertTrue(self.panel.part_rows[0]['geometry_supported']);self.assertIsNone(self.panel.request)
        self.panel.part_box.current(0);self.panel.select_part()
        self.assertEqual(self.panel.values['profile'].get(),str(self.panel.part_rows[0]['profile']))
        self.assertEqual(self.panel.values['thickness'].get(),'');self.assertFalse(self.queued)
        self.panel.values['profile'].set('999');self.assertEqual(self.panel.part_choice.get(),'')

    def test_discovery_cache_is_cleared_when_source_changes_or_disappears(self):
        self.panel.discover();self.wait_preview();self.assertIsNotNone(self.panel.part_assessment)
        self.source.unlink()
        with patch('tkinter.messagebox.showerror') as message:self.panel.preview()
        message.assert_called_once();self.assertIsNone(self.panel.part_assessment);self.assertFalse(self.queued)
