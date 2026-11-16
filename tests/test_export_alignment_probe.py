from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
import ezdxf
from export_alignment_probe import run_single_probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source=self.root/'source.SLDPRT';self.source.write_bytes(b'synthetic-not-native')

    def driver(self,fail=False,write=True,cleanup_error=False):
        @contextmanager
        def session(model,exe,result):
            try:
                def export(target,*args):
                    if write:
                        d=ezdxf.new();d.units=4;d.modelspace().add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True);d.saveas(target)
                    if fail:raise RuntimeError('synthetic COM fault')
                    return True
                yield export
                if cleanup_error:raise RuntimeError('synthetic cleanup fault')
            finally:result['session_after_context']={'scope':'fake_session_ended'}
        return session

    def test_output_written_before_fault_is_recorded_but_not_success(self):
        r=run_single_probe(self.source,self.root/'run','xflip','fake.exe',driver_context=self.driver(fail=True))
        self.assertEqual(r['export_calls'],1);self.assertEqual(r['status'],'native_probe_failed')
        self.assertTrue(r['output_exists']);self.assertIn('output_readonly',r)
        self.assertIn('session_after_context',r);self.assertTrue(r['source_unchanged'])
        self.assertNotIn('api_return',r)

    def test_clean_return_and_context_exit_recorded_independently(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver())
        self.assertEqual(r['status'],'api_returned_true');self.assertFalse(r['native_api_transform_verified'])
        self.assertEqual(json.loads((self.root/'run/result.json').read_text(encoding='utf-8'))['session_after_context']['scope'],'fake_session_ended')

    def test_cleanup_failure_is_not_swallowed(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver(cleanup_error=True))
        self.assertTrue(r['api_return']);self.assertEqual(r['status'],'native_probe_failed');self.assertIn('cleanup',r['error'])
        self.assertEqual(r['failure_phase'],'session_cleanup')

    def test_existing_output_and_unknown_variants_refuse_without_calls(self):
        folder=self.root/'run';folder.mkdir();(folder/'keep.txt').write_bytes(b'keep')
        with self.assertRaises(FileExistsError):run_single_probe(self.source,folder,'default','fake.exe',driver_context=self.driver())
        with self.assertRaises(ValueError):run_single_probe(self.source,self.root/'new','unknown','fake.exe',driver_context=self.driver())
        self.assertFalse((self.root/'new').exists());self.assertEqual((folder/'keep.txt').read_bytes(),b'keep')

    def test_fault_without_output_is_distinct(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver(fail=True,write=False))
        self.assertFalse(r['output_exists']);self.assertNotIn('output_readonly',r)

    def test_xy_unit_normal_variant_and_feature_frame_inspection(self):
        from types import SimpleNamespace as NS
        from unittest.mock import patch
        from export_alignment_probe import _inspect_feature_frames
        r=run_single_probe(self.source,self.root/'unit','xy_unit_normal','fake.exe',driver_context=self.driver())
        self.assertEqual(r['status'],'api_returned_true')
        self.assertEqual(r['alignment'][-1],1.0)
        released=[]
        face=NS(Normal=[0.0,0.0,-1.0],GetBox=lambda:[-0.04,-0.02,-0.003,0.04,0.02,-0.003])
        fp_def=NS(AccessSelections=lambda m,c:True,FixedFace2=face,ReleaseSelectionAccess=lambda:released.append(True))
        sk_xf=NS(ArrayData=[1.0]+[0.0]*15)
        sk_obj=NS(ModelToSketchTransform=sk_xf)
        f_flat=NS(Name='平板型式1',GetTypeName2=lambda:'FlatPattern',GetDefinition=lambda:fp_def,GetNextFeature=lambda:None)
        f_sk=NS(Name='草图1',GetTypeName2=lambda:'ProfileFeature',GetSpecificFeature2=lambda:sk_obj,GetNextFeature=lambda:f_flat)
        model_doc=NS(FirstFeature=lambda:f_sk)
        with patch('solidworks_generator._as_interface',side_effect=lambda tlb,obj,name:model_doc if name=='IModelDoc2' else obj):
            frames=_inspect_feature_frames(None,model_doc)
        self.assertEqual(len(frames),2)
        self.assertEqual(frames[1]['fixed_face_normal'],[0.0,0.0,-1.0])
        self.assertEqual(released,[True])
