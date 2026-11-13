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
