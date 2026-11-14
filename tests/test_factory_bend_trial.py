"""Diagnostic fixture must reject a one-bend shape masquerading as a U."""
import copy
import unittest
from work.native_factory_bend_trial import validate_fixture_geometry


def measured():
    return {'completed_bend_count':2,'sketched_bend_position_types':[4],
        'geometry_states':{'folded_bounds':[0,0,0,65,40,32.5],'flat_bounds':[0,0,0,120,40,3]}}


class FactoryTrialGeometryTests(unittest.TestCase):
    def check(self,data):return validate_fixture_geometry(data,width=120,thickness=3,bd=5,bend_count=2)

    def test_reopened_u_reconstructs_blank_with_two_deductions(self):
        result=self.check(measured())
        self.assertEqual(result['cumulative_bd_mm'],10)
        self.assertEqual(result['blank_reconstructed_from_folded_mm'],120)

    def test_generation_count_alone_cannot_hide_unfolded_second_flange(self):
        data=measured();data['geometry_states']['folded_bounds']=[0,0,0,92.5,40,32.5]
        with self.assertRaisesRegex(RuntimeError,'folded size mismatch'):self.check(data)

    def test_wrong_direction_or_double_deducted_blank_is_refused(self):
        for field,bounds in [('folded_bounds',[0,0,0,65,40,62]),('flat_bounds',[0,0,0,110,40,3])]:
            with self.subTest(field=field):
                data=measured();data['geometry_states'][field]=bounds
                with self.assertRaises(RuntimeError):self.check(data)

    def test_partial_count_or_noncenterline_is_refused(self):
        for key,value in [('completed_bend_count',1),('sketched_bend_position_types',[4,1])]:
            with self.subTest(key=key):
                data=copy.deepcopy(measured());data[key]=value
                with self.assertRaises(RuntimeError):self.check(data)
