"""Regressions from real 720 roller inspection and bendless sheet sample."""
from pathlib import Path
from types import SimpleNamespace as NS
import sys,tempfile,unittest
from unittest.mock import patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'src'),str(Path(__file__).resolve().parents[1])]
import ezdxf
from cad_analyzer import analyze_dxf
from sheet_metal_pipeline import build_plan,validate_native
from parametric_functions.native import FunctionModelPort

class FlatPlateTests(unittest.TestCase):
    def make(self,bend=False):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        path=Path(temp.name)/'plate.dxf';doc=ezdxf.new();doc.units=4
        m=doc.modelspace();m.add_lwpolyline([(0,0),(60,0),(60,35),(0,35)],close=True);m.add_circle((30,17.5),9.5)
        if bend:
            doc.layers.new('BEND',dxfattribs={'color':1});m.add_line((20,0),(20,35),dxfattribs={'layer':'BEND','color':1})
        doc.saveas(path);a=analyze_dxf(path)
        outer=next(i for i,p in enumerate(a.profiles) if p.kind!='CIRCLE')
        return a,outer
    def test_flat_requires_only_thickness_and_explicit_classification(self):
        a,i=self.make();plan=build_plan(a,profile_index=i,thickness_mm=4,bends_confirmed=True)
        self.assertEqual(plan['status'],'ready_for_windows');self.assertEqual(plan['bend_indices'],[])
        self.assertIsNone(plan['parameters']['k_factor']);self.assertIsNone(plan['bend_allowance'])
        self.assertIn('radius_mm',build_plan(a,profile_index=i,thickness_mm=4)['pending'])
        self.assertIn('thickness_mm',build_plan(a,profile_index=i,bends_confirmed=True)['pending'])
    def test_bent_profile_still_requires_all_manufacturing_parameters(self):
        a,i=self.make(True);plan=build_plan(a,profile_index=i,thickness_mm=4,bends_confirmed=True)
        self.assertTrue(plan['bend_indices'])
        for key in ('radius_mm','angle_degrees','k_factor','bend_direction'):self.assertIn(key,plan['pending'])
    def test_flat_readback_rejects_an_unexpected_bend(self):
        a,i=self.make();plan=build_plan(a,profile_index=i,thickness_mm=4,bends_confirmed=True)
        evidence={'reopened':True,'rebuilt':True,'feature_types':['SheetMetal','FlatPattern','SMBaseFlange'],
            'editable':True,'thickness_mm':4,'bend_feature_count':0}
        validate_native(plan,evidence)
        with self.assertRaises(RuntimeError):validate_native(plan,{**evidence,'bend_feature_count':1})

class DrawingErrorVisibilityTests(unittest.TestCase):
    def test_invalid_trial_request_prints_machine_readable_error(self):
        import subprocess,json
        root=Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as folder:
            request=Path(folder)/'request.json';request.write_text('{}',encoding='utf-8')
            result=subprocess.run([sys.executable,'-B','-X','utf8',str(root/'work/drawing_trial.py'),'--request',str(request)],
                cwd=root,capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(result.returncode,1)
        report=json.loads(result.stdout)
        self.assertEqual(report['status'],'failed');self.assertFalse(report['manufacturing_approved'])
        self.assertTrue(report['error'])


class TypedInspectionTests(unittest.TestCase):
    def test_generic_com_objects_cast_before_dimension_traversal(self):
        raw_feature=NS(_oleobj_=object());raw_display=NS(_oleobj_=object());raw_dim=NS(_oleobj_=object())
        dim=NS(FullName='D1@Sketch1',GetType=lambda:0,SystemValue=.72,ReadOnly=False,DrivenState=2)
        display=NS(GetDimension2=lambda _:raw_dim)
        feature=NS(GetFirstDisplayDimension=lambda:raw_display,GetNextDisplayDimension=lambda _:None)
        typed={'IFeature':feature,'IDisplayDimension':display,'IDimension':dim};calls=[]
        port=object.__new__(FunctionModelPort);port.guard=lambda:None
        port.inventory=lambda:{'features':[{'name':'Sketch1'}],'bodies':[]}
        port._part=lambda:NS(FeatureByName=lambda _:raw_feature)
        source=Path('synthetic.SLDPRT').resolve();port.originals={str(source):'synthetic-sha'};port.simulated=True
        def cast(module,raw,name):calls.append(name);return typed[name]
        with patch('solidworks_generator.ensure_solidworks_typelib',return_value=object()),patch('solidworks_generator._as_interface',side_effect=cast):
            result=port.inspect(source,'Default')
        self.assertEqual(calls,['IFeature','IDisplayDimension','IDimension'])
        self.assertEqual(result['dimensions'][0]['value_mm'],720)
        self.assertTrue(result['read_only']);self.assertFalse(result['manufacturing_approved'])

if __name__=='__main__':unittest.main()
