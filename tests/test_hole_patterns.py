import math
from pathlib import Path
import tempfile
import unittest
import ezdxf
from hole_patterns import detect_hole_patterns,solve_hole_pattern,resize_pattern_for_plate
from drawing_understanding import inspect_drawing
from ai_assistant.tools import call_readonly_tool


def holes(points,radius=2):
    return [{'id':str(i),'center':p,'radius':radius} for i,p in enumerate(points)]


class HolePatternTests(unittest.TestCase):
    def test_equal_row_becomes_seed_count_pitch_and_retains_sources(self):
        result=detect_hole_patterns(holes([(10,10),(30,10),(50,10),(70,10)]),scope='one-plate')
        p=result['patterns'][0]
        self.assertEqual(p['type'],'linear');self.assertEqual(p['count'],4);self.assertEqual(p['pitch_mm'],20)
        self.assertEqual(p['seed_source'],'0');self.assertEqual(len(p['sources']),4)
        self.assertEqual(solve_hole_pattern(p,{'pitch_mm':25})['centers_xy_mm'][-1],[85,10])
        self.assertFalse(p['native_feature_created'])

    def test_diagonal_equal_row_is_linear_not_axis_guessed(self):
        p=detect_hole_patterns(holes([(0,0),(10,10),(20,20)]),scope='a')['patterns'][0]
        self.assertEqual(p['type'],'linear');self.assertAlmostEqual(p['pitch_mm'],math.sqrt(200))

    def test_four_corners_become_two_by_two_grid(self):
        p=detect_hole_patterns(holes([(10,10),(90,10),(10,50),(90,50)]),scope='a')['patterns'][0]
        self.assertEqual(p['type'],'rectangular');self.assertEqual(p['counts'],[2,2]);self.assertEqual(p['pitch_xy_mm'],[80,40])
        out=resize_pattern_for_plate(p,[0,0,100,60],160,80,policy='preserve_edge_margins')
        self.assertEqual(out['centers_xy_mm'],[[10,10],[150,10],[10,70],[150,70]])
        fixed=resize_pattern_for_plate(p,[0,0,100,60],160,80,policy='fixed_pitch')
        self.assertEqual(fixed['centers_xy_mm'],[[10,10],[90,10],[10,50],[90,50]])

    def test_irregular_four_use_coordinate_pattern_instead_of_false_equal_grid(self):
        p=detect_hole_patterns(holes([(10,10),(50,10),(10,40),(55,45)]),scope='a')['patterns'][0]
        self.assertEqual(p['type'],'sketch_driven')
        self.assertEqual(solve_hole_pattern(p)['instance_count'],4)
        with self.assertRaises(ValueError):resize_pattern_for_plate(p,[0,0,100,60],120,60,policy='preserve_edge_margins')

    def test_mixed_diameters_unequal_row_and_duplicates_are_not_one_array(self):
        data=holes([(0,0),(20,0),(40,0)]);data[1]['radius']=3
        self.assertEqual(detect_hole_patterns(data,scope='a')['patterns'],[])
        self.assertEqual(detect_hole_patterns(holes([(0,0),(20,0),(55,0)]),scope='a')['patterns'],[])
        self.assertIn('overlapping_or_duplicate_holes',detect_hole_patterns(holes([(0,0),(0,0),(20,0)]),scope='a')['issues'])

    def test_invalid_counts_overlap_bounds_and_missing_policy_are_refused(self):
        p=detect_hole_patterns(holes([(10,10),(90,10),(10,50),(90,50)]),scope='a')['patterns'][0]
        for updates in ({'counts':[True,2]},{'counts':[1000,1000]},{'pitch_xy_mm':[1,1]},{'radius_mm':float('nan')}):
            with self.assertRaises(ValueError):solve_hole_pattern(p,updates)
        with self.assertRaises(ValueError):resize_pattern_for_plate(p,[0,0,100,60],15,60,policy='preserve_edge_margins')
        with self.assertRaises(ValueError):resize_pattern_for_plate(p,[0,0,100,60],120,60,policy='auto')

    def test_budget_and_near_equal_spacing_report_no_native_success(self):
        self.assertIn('hole_pattern_budget_exceeded',detect_hole_patterns(holes([(i*10,0) for i in range(257)]),scope='a')['issues'])
        p=detect_hole_patterns(holes([(0,0),(20.01,0),(40,0)]),scope='a')['patterns'][0]
        self.assertFalse(solve_hole_pattern(p)['manufacturing_approved'])

    def test_readonly_dxf_and_ai_preview_share_same_plate_pattern(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'四孔板.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
            s.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
            for point in [(10,10),(90,10),(10,50),(90,50)]:s.add_circle(point,2)
            doc.saveas(path);before=path.read_bytes();report=inspect_drawing(path)
            patterns=report['hole_pattern_analysis']['patterns'];self.assertEqual(len(patterns),1)
            response=call_readonly_tool('preview_selected_hole_pattern',{'pattern_id':patterns[0]['id'],
                'target_width_mm':160,'target_height_mm':80,'policy':'preserve_edge_margins'},selected_drawing=path)
            self.assertEqual(response['preview']['centers_xy_mm'][-1],[150,70])
            self.assertEqual(path.read_bytes(),before);self.assertFalse(response['native_write_allowed'])
            with self.assertRaises(ValueError):call_readonly_tool('preview_selected_hole_pattern',{'pattern_id':'other',
                'target_width_mm':160,'target_height_mm':80,'policy':'fixed_pitch'},selected_drawing=path)

    def test_holes_in_separate_plates_do_not_combine_into_one_pattern(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'two.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
            for x in (0,200):
                s.add_lwpolyline([(x,0),(x+100,0),(x+100,60),(x,60)],close=True)
                s.add_circle((x+10,10),2);s.add_circle((x+90,10),2)
            doc.saveas(path)
            self.assertEqual(inspect_drawing(path)['hole_pattern_analysis']['patterns'],[])
