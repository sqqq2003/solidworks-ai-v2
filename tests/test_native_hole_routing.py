"""Geometry preservation and saved-feature gates for integrated native arrays."""
import unittest
from types import SimpleNamespace as NS
from native_hole_patterns import plan_native_hole_cuts, validate_pattern_receipts


def circles(points, radius=2):
    return [(NS(kind='CIRCLE',circle_center=p,circle_radius=radius),()) for p in points]


def route(profiles, rectangular=True):
    return plan_native_hole_cuts(profiles,rectangular_blank=rectangular,origin_xy_mm=[50,30])


class NativeHoleRoutingTests(unittest.TestCase):
    def test_grid_seed_and_mixed_cut_do_not_duplicate_or_drop_sources(self):
        profiles=circles([(10,10),(90,10),(10,50),(90,50)])+circles([(50,30)],3)
        profiles.append((NS(kind='POLYLINE'),()))
        result=route(profiles)
        self.assertEqual(result['jobs'][0],{'indices':[4,5],'pattern':None})
        self.assertEqual(result['jobs'][1]['indices'],[0])
        pattern=result['jobs'][1]['pattern']
        self.assertEqual(pattern['counts'],[2,2]);self.assertEqual(pattern['origin_xy_mm'],[-40,-20])
        self.assertFalse(result['decisions'][0]['engineering_edit_policy_confirmed'])

    def test_near_regular_coordinates_and_radii_are_never_snapped(self):
        for profiles in (circles([(10,10),(30.01,10),(50,10)]),
                         circles([(10,10),(30,10)])+circles([(50,10)],2.00001)):
            result=route(profiles)
            self.assertEqual(result['jobs'],[{'indices':[0,1,2],'pattern':None}])
            self.assertEqual(result['decisions'][0]['reason'],'approximate_fit_would_change_source_geometry')

    def test_vertical_row_maps_to_model_without_rotation(self):
        result=route(circles([(10,10),(10,30),(10,50)]))
        pattern=result['jobs'][0]['pattern']
        self.assertEqual(pattern['direction_xy'],[0,1]);self.assertEqual(pattern['origin_xy_mm'],[-40,-20])

    def test_unsupported_edges_and_diagonal_use_original_cuts(self):
        for result in (route(circles([(10,10),(30,10),(50,10)]),False),
                       route(circles([(10,10),(30,30),(50,50)]))):
            self.assertEqual(result['jobs'],[{'indices':[0,1,2],'pattern':None}])
            self.assertEqual(result['decisions'][0]['strategy'],'ordinary_cut')

    def test_irregular_four_are_not_claimed_as_native_sketch_driven(self):
        result=route(circles([(10,10),(50,10),(10,40),(55,45)]))
        self.assertIsNone(result['jobs'][0]['pattern'])
        self.assertEqual(result['decisions'][0]['reason'],'native_pattern_type_not_supported')

    def test_distinct_radii_produce_independent_seed_features(self):
        result=route(circles([(10,10),(30,10),(50,10)])+circles([(10,30),(30,30),(50,30)],3))
        self.assertEqual(len(result['jobs']),2)
        self.assertEqual([j['indices'] for j in result['jobs']],[[0],[3]])
        self.assertEqual([j['pattern']['radius_mm'] for j in result['jobs']],[2,3])

    def test_creation_receipt_cannot_replace_saved_feature_verification(self):
        expected=[{'feature_name':'Array1','created':{'counts':[3,1],'pitch_xy_mm':[20,0]}}]
        valid={'feature_name':'Array1','feature_type':'LPattern','counts':[3,1],'pitch_xy_mm':[20,0]}
        self.assertTrue(validate_pattern_receipts(expected,[valid]))
        for actual in ([],[valid,valid],[{**valid,'counts':[2,1]}],
                       [{**valid,'pitch_xy_mm':[21,0]}],[{**valid,'feature_type':'Sketch'}]):
            with self.assertRaises(RuntimeError):validate_pattern_receipts(expected,actual)
