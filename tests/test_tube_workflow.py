"""Offline request/result boundary tests, distinct from native CAD evidence."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
import tube_workflow as flow
from project_workbench import confirm_job,build_command,execute_job,run_batch,uses_native_session


class TubeWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.spec=dict(outer_width_mm=50,outer_height_mm=50,wall_thickness_mm=3,length_mm=600,
            miter_start_deg=45,miter_end_deg=45,hole_pattern=dict(seed_x_mm=100,diameter_mm=12,count=3,pitch_mm=200))
        self.exe=self.root/'SLDWORKS.exe';self.exe.write_bytes(b'synthetic executable, never run')

    def job(self):
        return confirm_job(dict(kind='tube_parametric',action='generate',tube_request=flow.prepare_request(spec=self.spec),
                                sw_exe=str(self.exe),output=str(self.root/'result')))

    def receipt(self,folder=None):
        folder=folder or self.root
        model=folder/'tube.SLDPRT';model.write_bytes(b'synthetic model, never opened by COM')
        request=flow.prepare_request(spec=self.spec)
        record=dict(schema_version=1,kind='parametric_tube_model',status='reopen_geometry_verified',
            production_approved=False,model_file=model.name,model_sha256=flow.file_hash(model),request=request,
            binding=dict(schema_version=1,model_sha256=flow.file_hash(model),baseline_spec=request['spec'],configuration='测试配置'),
            reopened=dict(comparison={'matched':True},configuration='测试配置',observed={'sketch_constraints':{'section':3}}))
        path=folder/'tube-model.json';path.write_text(json.dumps(record),encoding='utf-8')
        return path,model,record

    def test_preview_contains_no_native_effects_and_rejects_changed_code(self):
        request=flow.prepare_request(spec=self.spec)
        self.assertEqual(flow.validate_request(request),request)
        with patch.object(flow,'code_hash',return_value='changed'),self.assertRaisesRegex(ValueError,'重新预览'):
            flow.validate_request(request)

    def test_receipt_model_and_binding_changes_invalidate_preview(self):
        path,model,record=self.receipt()
        request=flow.prepare_request(receipt_path=path,changes={'length_mm':780,'hole_count':4})
        hp=request['spec']['hole_pattern'];self.assertAlmostEqual(hp['pitch_mm'],580/3,places=5)
        model.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'模型已变化'):flow.validate_request(request)
        model.write_bytes(b'synthetic model, never opened by COM')
        record['binding']['configuration']='other';path.write_text(json.dumps(record),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'重新预览'):flow.validate_request(request)

    def test_receipt_cannot_escape_delivery_folder(self):
        path,_,record=self.receipt();record['model_file']='../outside.SLDPRT'
        path.write_text(json.dumps(record),encoding='utf-8')
        with self.assertRaisesRegex(ValueError,'同一目录'):flow.read_model_receipt(path)

    def test_invalid_count_boolean_and_overlarge_patterns_rejected(self):
        for count in (True,3.8,'4',1,257):
            spec=deepcopy(self.spec);spec['hole_pattern']['count']=count
            with self.subTest(count=count),self.assertRaises(ValueError):flow.prepare_request(spec=spec)
        path,_,_=self.receipt()
        for count in (True,3.8,'4'):
            with self.subTest(count=count),self.assertRaises(ValueError):flow.prepare_request(receipt_path=path,changes={'hole_count':count})

    def test_unavailable_topology_changes_refused_before_com(self):
        path,_,_=self.receipt()
        for changes in ({'miter_start_deg':0},{'miter_end_deg':-30},{'new_hole':1}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):flow.prepare_request(receipt_path=path,changes=changes)
        from square_tube_parametric import compute_resized_parametric_tube_spec,ParametricSquareTubeSpec
        with self.assertRaisesRegex(ValueError,'没有孔阵列'):
            compute_resized_parametric_tube_spec(ParametricSquareTubeSpec(50,50,3,600),hole_count=4)

    def test_queue_confirmation_binds_output_and_request(self):
        job=self.job();cmd=build_command(job)
        self.assertIn('--live',cmd);self.assertTrue(uses_native_session(job))
        for key,value in [('output',str(self.root/'different')),('confirmed',False)]:
            modified=dict(job,**{key:value})
            with self.subTest(key=key),self.assertRaises(ValueError):build_command(modified)
        (self.root/'result').mkdir()
        with self.assertRaisesRegex(ValueError,'新目录'):build_command(job)

    def test_zero_exit_without_receipt_is_failure(self):
        job=self.job()
        event=dict(event='done',kind='tube_parametric',status='reopen_geometry_verified',production_approved=False,
                   request_sha256=job['tube_request']['request_sha256'])
        result=execute_job(job,runner=lambda *a,**k:subprocess.CompletedProcess([],0,json.dumps(event),''))
        self.assertEqual(result['status'],'failed');self.assertFalse(result['cad_verified'])

    def test_forged_geometry_or_constraints_cannot_pass_result_check(self):
        path,model,record=self.receipt()
        self.assertEqual(flow.validate_job_result(record['request'],self.root)['path'],str(model))
        for key,value in [('configuration','wrong'),('observed',{'sketch_constraints':{'section':1}}),('comparison',{'matched':False})]:
            changed=deepcopy(record);changed['reopened'][key]=value
            path.write_text(json.dumps(changed),encoding='utf-8')
            with self.subTest(key=key),self.assertRaises(ValueError):flow.validate_job_result(record['request'],self.root)

    def test_native_failure_blocks_later_queue_entries(self):
        one=self.job();two=confirm_job(dict(one,output=str(self.root/'second')))
        calls=[]
        result=run_batch([one,two],execute=lambda job:(calls.append(job) or {'status':'failed'}))
        self.assertEqual(len(calls),1);self.assertEqual(result['results'][1]['status'],'not_run')

    def test_cli_dry_run_works_without_starting_solidworks(self):
        request=flow.prepare_request(spec=self.spec)
        result=subprocess.run([sys.executable,'-X','utf8',str(ROOT/'work/tube_parametric.py'),
            '--request-json',json.dumps(request)],cwd=ROOT,capture_output=True,text=True,encoding='utf-8',timeout=30)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertFalse(json.loads(result.stdout)['cad_executed'])

    def test_gui_preview_invalidates_and_only_queues_confirmed_values(self):
        import tkinter as tk
        from ui.tube_variant import TubeVariantWindow
        try:root=tk.Tk()
        except tk.TclError:self.skipTest('Tk display unavailable')
        self.addCleanup(root.destroy);root.withdraw();queued=[]
        window=TubeVariantWindow(root,lambda job:(queued.append(job) or True),sw_exe=str(self.exe))
        window.window.withdraw();window.parent_path.set(str(self.root))
        for key in ('outer_width_mm','outer_height_mm','wall_thickness_mm','length_mm'):window.values[key].set(str(self.spec[key]))
        window.preview();self.assertIsNotNone(window.request)
        self.assertFalse(window.enqueue());self.assertEqual(queued,[])
        window.confirmed.set(True);self.assertTrue(window.enqueue());self.assertEqual(len(queued),1)
        window.values['length_mm'].set('700');self.assertIsNone(window.request);self.assertFalse(window.confirmed.get())
        window.close()

    def form(self):
        import tkinter as tk
        from ui.tube_variant import TubeVariantWindow
        try:root=tk.Tk()
        except tk.TclError:self.skipTest('Tk display unavailable')
        root.withdraw();self.addCleanup(root.destroy)
        window=TubeVariantWindow(root,lambda job:True,sw_exe=str(self.exe))
        window.window.withdraw()
        return window

    def load_form(self,window,path):
        with patch('tkinter.filedialog.askopenfilename',return_value=str(path)):
            window.choose_receipt()

    def test_switching_modes_restores_locked_baseline_hole_fields(self):
        path,_,_=self.receipt();window=self.form();self.load_form(window,path)
        window.mode.set('新建方管');window.values['diameter_mm'].set('20');window.face.set('side')
        window.mode.set('修改已有参数化方管');window.preview()
        self.assertIsNotNone(window.request)
        self.assertEqual(float(window.values['diameter_mm'].get()),12)
        self.assertEqual(window.face.get(),'top')

    def test_cleared_modify_hole_count_cannot_silently_keep_old_count(self):
        path,_,_=self.receipt();window=self.form();self.load_form(window,path)
        window.values['count'].set('');window.preview()
        self.assertIsNone(window.request)
        self.assertIn('孔数',window.status.get())

    def test_failed_receipt_load_clears_old_review_and_binding(self):
        path,_,_=self.receipt();window=self.form();self.load_form(window,path)
        window.preview();window.confirmed.set(True)
        broken=self.root/'broken.json';broken.write_text('{}',encoding='utf-8')
        self.load_form(window,broken)
        self.assertIsNone(window.request);self.assertFalse(window.confirmed.get())
        self.assertEqual(window.receipt.get(),'');self.assertIsNone(window.baseline)

    def test_cleared_fixed_pitch_requires_value(self):
        self.spec['hole_pattern']['policy']='fixed_pitch'
        path,_,_=self.receipt();window=self.form();self.load_form(window,path)
        window.values['pitch_mm'].set('');window.preview()
        self.assertIsNone(window.request);self.assertIn('孔距',window.status.get())

    def test_parameter_edit_removes_stale_preview_text(self):
        path,_,_=self.receipt();window=self.form();self.load_form(window,path);window.preview()
        self.assertIn('目标',window.summary.get())
        window.values['length_mm'].set('780')
        self.assertIn('重新预览',window.summary.get())

    def test_cad_tube_conversion_and_form_handoff_preserve_review_gate(self):
        from ui.tube_variant import cad_tube_to_parametric_spec,discover_cad_tube_parametric_spec
        from square_tube_part import SquareTubeHole,SquareTubeSpec
        import ezdxf
        # 1) Uniform 3-hole linear pattern converts cleanly
        cad_spec=SquareTubeSpec(
            outer_width_mm=50.0,outer_height_mm=50.0,wall_thickness_mm=3.0,length_mm=600.0,
            miter_start_deg=45.0,miter_end_deg=45.0,
            holes=(
                SquareTubeHole(shape='circle',x_mm=100.0,offset_mm=0.0,diameter_mm=12.0,face='top',through_both_walls=True),
                SquareTubeHole(shape='circle',x_mm=300.0,offset_mm=0.0,diameter_mm=12.0,face='top',through_both_walls=True),
                SquareTubeHole(shape='circle',x_mm=500.0,offset_mm=0.0,diameter_mm=12.0,face='top',through_both_walls=True),
            ),
        )
        converted=cad_tube_to_parametric_spec(cad_spec)
        self.assertEqual(converted['hole_pattern']['count'],3)
        self.assertAlmostEqual(converted['hole_pattern']['pitch_mm'],200.0)
        window=self.form()
        window.load_cad_spec(cad_spec,source_label='sample.dxf (方管01)')
        self.assertEqual(window.mode.get(),'新建方管')
        self.assertIsNotNone(window.request)
        self.assertFalse(window.confirmed.get())
        self.assertIn('sample.dxf',window.receipt.get())

        # 2) Single, uneven-pitch, and slot holes convert to extra_holes; summary-only hole_count stays refused
        single_hole=SquareTubeSpec(50.0,50.0,3.0,600.0,holes=(cad_spec.holes[0],))
        conv_single=cad_tube_to_parametric_spec(single_hole)
        self.assertIsNone(conv_single['hole_pattern'])
        self.assertEqual(len(conv_single['extra_holes']),1)
        self.assertEqual(conv_single['extra_holes'][0]['x_anchor'],'from_start')
        uneven=SquareTubeSpec(50.0,50.0,3.0,600.0,holes=(
            cad_spec.holes[0],
            SquareTubeHole(shape='circle',x_mm=260.0,offset_mm=0.0,diameter_mm=12.0,face='top',through_both_walls=True),
            cad_spec.holes[2],
        ))
        conv_uneven=cad_tube_to_parametric_spec(uneven)
        self.assertIsNone(conv_uneven['hole_pattern'])
        self.assertEqual(len(conv_uneven['extra_holes']),3)
        self.assertEqual(conv_uneven['extra_holes'][2]['x_anchor'],'from_end')
        self.assertEqual(conv_uneven['extra_holes'][2]['anchor_offset_mm'],100.0)
        slot_hole=SquareTubeSpec(50.0,50.0,3.0,600.0,holes=(
            SquareTubeHole(shape='slot',x_mm=300.0,offset_mm=0.0,diameter_mm=12.0,slot_length_mm=30.0,face='top',through_both_walls=True),
        ))
        conv_slot=cad_tube_to_parametric_spec(slot_hole)
        self.assertEqual(conv_slot['extra_holes'][0]['shape'],'slot')
        self.assertEqual(conv_slot['extra_holes'][0]['slot_length_mm'],30.0)
        with self.assertRaisesRegex(ValueError,'缺少孔位明细'):
            cad_tube_to_parametric_spec({'outer_width_mm':50,'outer_height_mm':50,'wall_thickness_mm':3,'length_mm':600,'hole_count':3})

        # 3) DXF discovery handoff for no-hole cutlist tube
        dxf_path=self.root/'cad_tube.dxf'
        doc=ezdxf.new();msp=doc.modelspace()
        msp.add_text('方管 50x50x3 L=600 两端斜切45°',dxfattribs={'height':10})
        msp.add_lwpolyline([(0,0),(600,0),(550,50),(50,50)],close=True)
        doc.saveas(dxf_path)
        dxf_spec,label=discover_cad_tube_parametric_spec(dxf_path,variant=0)
        self.assertIsNone(dxf_spec['hole_pattern'])
        self.assertEqual(dxf_spec['length_mm'],600.0)
        self.assertTrue(label)


if __name__=='__main__':unittest.main()
