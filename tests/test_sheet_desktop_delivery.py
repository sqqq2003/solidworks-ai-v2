import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from sheet_desktop_delivery import delivery_directory,delivery_rule,export_sheet_delivery,validate_delivery_receipt,sha,resize_metadata


class SheetDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.part=self.root/'synthetic.SLDPRT';self.part.write_bytes(b'synthetic model, not CAD evidence')
        self.source=self.root/'source.dxf';self.source.write_bytes(b'synthetic source')
        self.calls=[]

    def exporter(self,part,target,*,purpose):
        self.calls.append(purpose);doc=ezdxf.new();doc.units=4;s=doc.modelspace()
        s.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True)
        if purpose=='bend_reference':s.add_line((40,0),(40,40))
        doc.saveas(target)

    def export(self,exporter=None,*,bend_count=1,resize=None):
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=exporter or self.exporter):
            return export_sheet_delivery(self.part,source=self.source,source_sha256=sha(self.source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=bend_count,selection=delivery_rule(3,1,90,deduction=5) if bend_count else None,reopen={'sheet_parameters_verified':True},resize=resize)

    def test_resize_policy_is_recorded_in_notes_and_checked_against_task(self):
        for preserve in (False,True):
            with self.subTest(preserve=preserve):
                self.part=self.root/f'policy-{preserve}.SLDPRT';self.part.write_bytes(b'synthetic model')
                expected=resize_metadata(1.5,preserve);receipt=self.export(resize=expected)
                folder=Path(validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1,resize=expected))
                text=(folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig')
                self.assertIn('1.5 倍',text);self.assertIn('板厚保持 3 mm',text)
                self.assertIn('孔径保持不变' if preserve else '孔径随比例缩放',text)
                if preserve:self.assertIn('槽宽/槽长也保持不变',text)
                with self.assertRaisesRegex(ValueError,'策略'):
                    validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1,resize=resize_metadata(1.5,not preserve))

    def test_invalid_resize_and_scaled_thickness_are_rejected_before_export(self):
        for scale,preserve in ((None,True),(0,False),(float('nan'),False),(1.5,'yes')):
            with self.subTest(scale=scale,preserve=preserve):
                with self.assertRaises(ValueError):resize_metadata(scale,preserve)
        with self.assertRaises(ValueError):self.export(resize={'uniform_scale':1.5,'preserve_circle_holes':False,'thickness_scaled':True})
        self.assertFalse(delivery_directory(self.part).exists())

    def test_legacy_manifest_can_be_read_but_does_not_satisfy_new_task_resize_receipt(self):
        receipt=self.export();path=Path(receipt['directory'])/'manifest.json'
        data=json.loads(path.read_text(encoding='utf-8'));data.pop('resize')
        path.write_text(json.dumps(data),encoding='utf-8');receipt['manifest_sha256']=sha(path)
        validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1)
        with self.assertRaises(ValueError):validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1,resize=resize_metadata())

    def test_complete_bundle_separates_cutting_reference_and_notes(self):
        receipt=self.export();folder=Path(validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1))
        self.assertEqual(self.calls,['cutting','bend_reference'])
        manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        self.assertEqual(set(manifest['artifacts']),{'下料.DXF','折弯参考.DXF','尺寸与工艺说明.txt'})
        self.assertFalse(manifest['production_approved'])
        self.assertIn('BD：5',(folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'))

    def test_existing_directory_is_never_overwritten(self):
        folder=delivery_directory(self.part);folder.mkdir();(folder/'keep.txt').write_bytes(b'keep')
        with self.assertRaises(FileExistsError):self.export()
        self.assertEqual(self.calls,[]);self.assertEqual((folder/'keep.txt').read_bytes(),b'keep')

    def test_flat_delivery_has_no_fake_bend_reference_or_deduction(self):
        receipt=self.export(bend_count=0)
        folder=Path(validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0))
        self.assertEqual(self.calls,['cutting']);self.assertFalse((folder/'折弯参考.DXF').exists())
        self.assertIn('未应用折弯扣除',(folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'))

    def test_unset_dxf_units_cannot_pass_by_matching_numerical_extents(self):
        def unitless(part,target,*,purpose):
            self.exporter(part,target,purpose=purpose)
            doc=ezdxf.readfile(target);doc.units=0;doc.saveas(target)
        with self.assertRaisesRegex(ValueError,'unit_header_unset'):self.export(unitless)
        self.assertFalse((delivery_directory(self.part)/'manifest.json').exists())

    def test_failed_reference_preserves_model_and_marks_partial_bundle(self):
        before=sha(self.part)
        def fail(part,target,*,purpose):
            if purpose=='bend_reference':raise RuntimeError('synthetic reference export failure')
            return self.exporter(part,target,purpose=purpose)
        with self.assertRaises(RuntimeError):self.export(fail)
        folder=delivery_directory(self.part)
        self.assertTrue((folder/'failure.json').exists());self.assertFalse((folder/'manifest.json').exists())
        self.assertEqual(sha(self.part),before)

    def test_tampered_file_or_model_and_wrong_source_are_rejected(self):
        receipt=self.export();folder=Path(receipt['directory']);notes=folder/'尺寸与工艺说明.txt';before=notes.read_bytes()
        notes.write_bytes(before+b'changed')
        with self.assertRaises(ValueError):validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1)
        notes.write_bytes(before);self.part.write_bytes(b'changed model')
        with self.assertRaises(ValueError):validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=1)

    def test_unconfirmed_or_k_or_nonfactory_deduction_cannot_export(self):
        for kwargs in ({'k_factor':.3},{'deduction':4.9}):
            with self.assertRaises(ValueError):delivery_rule(3,1,90,**kwargs)
        with self.assertRaises(ValueError):export_sheet_delivery(self.part,source=self.source,source_sha256=sha(self.source),
            expected_size_mm=[80,40],thickness_mm=3,bend_count=1,selection=None,reopen={})
        self.assertFalse(delivery_directory(self.part).exists())

    def test_cli_rejects_incompatible_delivery_before_any_owned_launch(self):
        import sw_tool_cli
        args=['--mode','sheet','--input',str(self.source),'--out',str(self.root/'new.SLDPRT'),'--sheet-delivery',
            '--verify-reopen','--thickness','3','--radius','1','--angle','90','--k-factor','.3']
        with patch('sw_owned_launch.owned_solidworks') as launch,patch('sw_tool_cli.emit'):
            self.assertEqual(sw_tool_cli.main(args),2)
        launch.assert_not_called()

    def test_option_is_bound_into_confirmed_desktop_job(self):
        from desktop_jobs import build_desktop_job
        from project_workbench import build_command
        exe=self.root/'SLDWORKS.exe';exe.write_bytes(b'fake, never executed')
        values=dict(kind='sheet',source=str(self.source),output=str(self.root/'new.SLDPRT'),sw_exe=str(exe),
            profile='1',thickness='3',radius='1',angle='90',k_factor='')
        job=build_desktop_job(values,'generate',confirmed=True,sheet_delivery=True)
        self.assertIn('--sheet-delivery',build_command(job))
        job['sheet_delivery']=False
        with self.assertRaises(ValueError):build_command(job)

    def test_direct_cli_bootstrap_can_audit_from_foreign_cwd_without_pythonpath(self):
        import subprocess,sys,os
        repo=Path(__file__).resolve().parents[1];drawing=self.root/'units.dxf'
        self.exporter(self.part,drawing,purpose='cutting')
        code='''
import sys,runpy
from pathlib import Path
src=Path(sys.argv[1]);sys.path.insert(0,str(src))
runpy.run_path(str(src/'sw_tool_cli.py'),run_name='entry_import_test')
from sheet_cad_delivery import audit_cutting_dxf
assert audit_cutting_dxf(sys.argv[2],expected_size_mm=[80,40])['numeric_scale_verified']
'''
        env=dict(os.environ);env.pop('PYTHONPATH',None)
        process=subprocess.run([sys.executable,'-X','utf8','-c',code,str(repo/'src'),str(drawing)],cwd=self.root,
            env=env,capture_output=True,text=True,encoding='utf-8',timeout=30)
        self.assertEqual(process.returncode,0,process.stderr)
