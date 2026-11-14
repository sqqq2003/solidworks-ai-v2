from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from bend_allowance import resolve_fixed_bend_deduction
from factory_bend_rules import shop_bend_spec,select_factory_bend_rule,load_factory_bend_rules
from sheet_metal_pipeline import build_plan,validate_native
from cad_analyzer import analyze_dxf
from sheet_cad_delivery import sheet_export_options,export_native_flat,audit_cutting_dxf
from solidworks_generator import _build_custom_bend_allowance


class FactoryTests(unittest.TestCase):
    def test_user_table_is_per_bend_deduction_with_informational_k_only(self):
        for thickness,bd,ba in ((2,3.3,2.7),(3,5,3),(4,6.8,3.2)):
            spec,selection=shop_bend_spec(thickness,1,90)
            self.assertEqual(spec.mode,'bend_deduction');self.assertEqual(spec.bend_deduction_mm,bd)
            self.assertAlmostEqual(spec.bend_allowance_mm,ba)
            self.assertTrue(selection['rule']['per_bend']);self.assertEqual(selection['rule']['position'],'centerline')

    def test_no_extrapolation_unknown_geometry_or_unconfirmed_rules(self):
        for t,r,a in ((2.5,1,90),(2,2,90),(2,1,45)):
            with self.assertRaises(ValueError):shop_bend_spec(t,r,a)
        root=Path(__file__).resolve().parents[1]
        table=load_factory_bend_rules(root/'config/factory_bend_rules.json')['table']
        table=deepcopy(table);table['rules'][0]['confirmed']=False
        selected=select_factory_bend_rule(table,material=table['selection_material'],process=table['selection_process'],
            thickness_mm=2,radius_mm=1,angle_degrees=90,direction='normal')
        self.assertEqual(selected['status'],'pending_confirmation')
        table['rules'][0]['id']='copy';table['rules'].append({**table['rules'][0],'id':'second'})
        with self.assertRaises(ValueError):select_factory_bend_rule(table,material=table['selection_material'],process=table['selection_process'],
            thickness_mm=2,radius_mm=1,angle_degrees=90,direction='normal')

    def test_fixed_mode_sets_deduction_metres_and_never_sets_k(self):
        class Data:
            def __setattr__(self,name,value):
                if name=='KFactor':raise AssertionError('deduction is not a production K factor')
                object.__setattr__(self,name,value)
        native=Data();spec,_=shop_bend_spec(2,1,90)
        manager=NS(CreateCustomBendAllowance=lambda:native)
        _build_custom_bend_allowance(manager,spec)
        self.assertEqual(native.Type,4);self.assertEqual(native.BendDeduction,.0033)

    def test_bad_deduction_rejected_without_clamping_or_default_k(self):
        for bd in (True,float('nan'),-1,6):
            with self.assertRaises(ValueError):resolve_fixed_bend_deduction(thickness_mm=2,radius_mm=1,angle_degrees=90,deduction_mm=bd,material_name='synthetic')

    def test_factory_plan_does_not_require_or_verify_unrelated_k(self):
        with tempfile.TemporaryDirectory() as directory:
            source=Path(directory)/'bend.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
            doc.layers.new('BEND',dxfattribs={'color':1})
            s.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True);s.add_line((40,0),(40,40),dxfattribs={'layer':'BEND'})
            doc.saveas(source);analysis=analyze_dxf(source);spec,selection=shop_bend_spec(2,1,90)
            plan=build_plan(analysis,profile_index=0,thickness_mm=2,radius_mm=1,angle_degrees=90,flip_direction=False,
                            bends_confirmed=True,factory_rule=selection)
            self.assertEqual(plan['status'],'ready_for_windows');self.assertIsNone(plan['parameters']['k_factor'])
            self.assertEqual(plan['parameters']['bend_deduction_mm'],3.3)
            self.assertEqual(plan['dimension_basis'],'source_flat_blank_no_second_deduction')
            evidence={'reopened':True,'rebuilt':True,'feature_types':['SheetMetal','FlatPattern','SMBaseFlange'],'editable':True,
                'bend_feature_count':1,'completed_bend_count':1,'thickness_mm':2,'radius_mm':1,'bend_allowance_type':4,
                'bend_deduction_mm':3.3,'sketched_bend_position_types':[4],'bend_position_readback_errors':[],
                'sketched_bend_parameters':[{'radius_mm':1,'angle_degrees':90}]}
            validate_native(plan,evidence)
            for key,value in (('bend_allowance_type',2),('bend_deduction_mm',3),('sketched_bend_position_types',[1])):
                with self.assertRaises(RuntimeError):validate_native(plan,{**evidence,key:value})
            for rows in ([],[{'radius_mm':0,'angle_degrees':90}],[{'radius_mm':1,'angle_degrees':45}]):
                with self.assertRaisesRegex(RuntimeError,'sketched bend radius/angle'):validate_native(plan,{**evidence,'sketched_bend_parameters':rows})
            with self.assertRaises(ValueError):build_plan(analysis,thickness_mm=2,radius_mm=1,angle_degrees=90,k_factor=.36,flip_direction=False,factory_rule=selection)


class DeliveryTests(unittest.TestCase):
    def test_export_profiles_keep_sketches_out_and_cutting_separate_from_bends(self):
        self.assertEqual(sheet_export_options('cutting'),1);self.assertEqual(sheet_export_options('bend_reference'),5)
        calls=[]
        part=NS(ExportToDWG2=lambda *args:calls.append(args) or True)
        export_native_flat(part,'part.SLDPRT','cut.DXF',purpose='cutting',alignment=[0.]*12,empty_views=None)
        self.assertEqual(len(calls[0]),9);self.assertEqual(calls[0][7],1)
        with self.assertRaises(ValueError):sheet_export_options('include_all_sketches')
        with self.assertRaises(RuntimeError):export_native_flat(NS(),'p','d',purpose='cutting',alignment=[],empty_views=None)

    def test_dxf_audit_requires_independent_native_size_and_rejects_wrong_scale(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'cut.dxf';doc=ezdxf.new();doc.units=4
            doc.modelspace().add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True);doc.saveas(path)
            before=path.read_bytes();audit=audit_cutting_dxf(path,expected_size_mm=[80,40])
            self.assertTrue(audit['numeric_scale_verified']);self.assertEqual(path.read_bytes(),before)
            self.assertFalse(audit['manufacturing_approved'])
            self.assertFalse(audit_cutting_dxf(path,expected_size_mm=[800,400])['numeric_scale_verified'])
            self.assertIn('native_flat_size_not_supplied',audit_cutting_dxf(path)['issues'])

    def test_native_array_refuses_unmapped_frame_before_any_write(self):
        from native_hole_patterns import create_seed_cut_pattern
        with patch('sw_session.require_model_write') as guard:
            with self.assertRaises(ValueError):create_seed_cut_pattern(None,None,None,{},model_xy_confirmed=False)
        guard.assert_not_called()
