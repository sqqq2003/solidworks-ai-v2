import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from native_plate_equations import resize_bound_plate


class PlateEquationGateTests(unittest.TestCase):
    def binding(self):
        return {'pattern':{'type':'rectangular','origin_xy_mm':[-40,-20],'radius_mm':2,
                           'counts':[2,2],'pitch_xy_mm':[80,40]},
                'source_bounds_mm':[-50,-30,50,30],'policy':'preserve_edge_margins',
                'equations':['"PlateWidth" = 100mm'],'dimensions':{}}

    def test_invalid_size_or_hole_overlap_never_reaches_native_writer(self):
        for size in [(-1,80),(float('nan'),80),(10,10)]:
            with patch('sw_session.require_model_write') as guard:
                with self.assertRaises(ValueError):resize_bound_plate(None,None,self.binding(),*size)
                guard.assert_not_called()

    def test_changed_equation_baseline_cannot_write_dimensions(self):
        manager=NS(GetCount=lambda:1,Equation=lambda index:'"PlateWidth" = 101mm')
        model=NS(GetEquationMgr=lambda:manager)
        with patch('native_plate_equations._guard_model'),patch('solidworks_generator._as_interface',side_effect=lambda module,obj,interface:obj):
            with self.assertRaises(ValueError):resize_bound_plate(model,None,self.binding(),160,80)
        self.assertFalse(hasattr(manager,'SetEquation'))

    def test_saved_equation_spacing_changes_are_safe_but_quoted_names_are_exact(self):
        from native_plate_equations import canonical_equation
        self.assertEqual(canonical_equation('"PlateWidth" = 100mm'),canonical_equation('"PlateWidth"= 100mm'))
        self.assertNotEqual(canonical_equation('"Plate Width"=100mm'),canonical_equation('"PlateWidth"=100mm'))
        self.assertNotEqual(canonical_equation('"PlateWidth"=100mm'),canonical_equation('"PlateWidth"=101mm'))
        with self.assertRaises(ValueError):canonical_equation('"broken=100mm')

    def test_unknown_document_is_rejected_even_with_an_owned_application(self):
        from native_plate_equations import _guard_model
        from sw_session import SessionOwnershipError
        lease=NS(is_owned_title=lambda title:False)
        with patch('sw_session.require_model_write',return_value=lease):
            with self.assertRaises(SessionOwnershipError):_guard_model(NS(GetTitle=lambda:'foreign'))

    def test_partial_equation_change_restores_original_globals_before_returning_failure(self):
        baseline=['"PlateWidth"=100mm','"PlateHeight"=60mm'];state=list(baseline);writes=[]
        def write(index,line):writes.append((index,line));state[index]=line
        manager=NS(GetCount=lambda:2,Equation=lambda index:state[index],SetEquation=write,EvaluateAll=lambda:0)
        model=NS(GetEquationMgr=lambda:manager,ForceRebuild3=lambda top:True,Parameter=lambda name:NS(SystemValue=.001))
        binding=self.binding();binding['equations']=baseline;binding['dimensions']={'width':'D1@Sketch1'}
        with patch('native_plate_equations._guard_model'),patch('solidworks_generator._as_interface',side_effect=lambda module,obj,interface:obj),patch('native_plate_equations.verify_bound_plate_geometry') as geometry:
            with self.assertRaisesRegex(RuntimeError,'dimension readback mismatch'):resize_bound_plate(model,None,binding,160,80)
        self.assertEqual(state,baseline);self.assertEqual(len(writes),4);geometry.assert_called_once()
