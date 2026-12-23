"""Diagnostic fixture must reject a one-bend shape masquerading as a U."""
import copy
import unittest
from work.native_factory_bend_trial import validate_fixture_geometry,verify_bend_arcs,cutting_signature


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

    def test_bend_topology_requires_both_inner_and_outer_quarter_arcs(self):
        import math
        arcs=[(1,math.sqrt(2))]*6+[(4,4*math.sqrt(2))]*6+[(2,0)]*4
        self.assertEqual(verify_bend_arcs(arcs,3,3),{'inner':6,'outer':6})
        with self.assertRaises(RuntimeError):verify_bend_arcs(arcs[:4]+arcs[6:],3,3)
        with self.assertRaises(RuntimeError):verify_bend_arcs(arcs,4,3)

    def test_three_bend_bounds_do_not_claim_unmeasured_outside_dimension_chain(self):
        data=measured();data['completed_bend_count']=3;data['geometry_states']['flat_bounds']=[0,0,0,180,40,3]
        result=validate_fixture_geometry(data,width=180,thickness=3,bd=5,bend_count=3)
        self.assertFalse(result['outside_dimension_chain_verified'])
        self.assertNotIn('blank_reconstructed_from_folded_mm',result)

    def test_cutting_comparison_preserves_holes_and_slot_beyond_outer_extents(self):
        import tempfile
        from pathlib import Path
        import ezdxf
        with tempfile.TemporaryDirectory() as folder:
            source=Path(folder)/'source.dxf';target=Path(folder)/'export.dxf'
            def drawing(path,*,offset=0,slot_height=5,second_hole=True,bends=False):
                doc=ezdxf.new();s=doc.modelspace()
                s.add_lwpolyline([(offset,0),(180+offset,0),(180+offset,40),(offset,40)],close=True)
                s.add_lwpolyline([(100+offset,8),(116+offset,8),(116+offset,8+slot_height),(100+offset,8+slot_height)],close=True)
                s.add_circle((60+offset,12),2)
                if second_hole:s.add_circle((115+offset,28),2)
                if bends:s.add_line((30+offset,0),(30+offset,40),dxfattribs={'layer':'BEND'})
                doc.saveas(path)
            drawing(source,bends=True);expected=cutting_signature(source,source=True)
            drawing(target,offset=-90);self.assertEqual(cutting_signature(target),expected)
            drawing(target,slot_height=6);self.assertNotEqual(cutting_signature(target),expected)
            drawing(target,second_hole=False);self.assertNotEqual(cutting_signature(target),expected)
