import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from hole_patterns import resize_pattern_for_plate
from cad_analyzer import analyze_dxf
from plate_variant import prepare_plate_variant


def pattern():return {'type':'linear','origin_xy_mm':[50,70],'direction_xy':[1,0],'radius_mm':4.5,'count':10,'pitch_mm':100}


def row_dxf(path):
    doc=ezdxf.new();doc.units=4;space=doc.modelspace()
    space.add_lwpolyline([(0,0),(1000,0),(1000,140),(0,140)],close=True)
    for i in range(10):space.add_circle((50+100*i,70),4.5)
    doc.saveas(path)


class LinearPlateTests(unittest.TestCase):
    def test_end_margins_adjust_pitch_without_changing_count_diameter_or_row_offset(self):
        result=resize_pattern_for_plate(pattern(),[0,0,1000,140],1200,140,policy='preserve_edge_margins')
        self.assertEqual(result['instance_count'],10);self.assertEqual(result['radius_mm'],4.5)
        self.assertAlmostEqual(result['parameters']['pitch_mm'],1100/9)
        self.assertEqual(result['centers_xy_mm'][0],[50,70]);self.assertEqual(result['centers_xy_mm'][-1],[1150,70])
        self.assertTrue(result['single_row_width_unchanged'])

    def test_fixed_pitch_holds_left_margin_and_changes_right_remainder(self):
        result=resize_pattern_for_plate(pattern(),[0,0,1000,140],1200,140,policy='fixed_pitch')
        self.assertEqual(result['parameters']['pitch_mm'],100)
        self.assertEqual(result['centers_xy_mm'][-1],[950,70])
        self.assertEqual(1200-result['centers_xy_mm'][-1][0],250)

    def test_unsafe_shrink_width_change_wrong_direction_and_unknown_policy_are_rejected(self):
        for target,policy,p in [((900,140),'fixed_pitch',pattern()),((100,140),'preserve_edge_margins',pattern()),
                               ((1200,160),'preserve_edge_margins',pattern()),((1200,140),'guess',pattern()),
                               ((1200,140),'fixed_pitch',{**pattern(),'direction_xy':[0,1]})]:
            with self.subTest(target=target,policy=policy),self.assertRaises(ValueError):
                resize_pattern_for_plate(p,[0,0,1000,140],*target,policy=policy)

    def test_offset_drawing_bounds_remain_in_drawing_frame(self):
        p={**pattern(),'origin_xy_mm':[1050,2070]}
        result=resize_pattern_for_plate(p,[1000,2000,2000,2140],1200,140,policy='preserve_edge_margins')
        self.assertEqual(result['centers_xy_mm'][0],[1050,2070]);self.assertEqual(result['centers_xy_mm'][-1],[2150,2070])

    def test_real_dxf_prepare_is_readonly_and_requires_no_bend_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'单排十孔.dxf';row_dxf(path);before=path.read_bytes()
            with patch('sw_session.require_model_write') as guard:
                request=prepare_plate_variant(analyze_dxf(path),0,2,1200,140,'preserve_edge_margins')
            guard.assert_not_called();self.assertEqual(request['solution']['instance_count'],10)
            self.assertIsNone(request['source_plan']['bend_allowance']);self.assertEqual(path.read_bytes(),before)
