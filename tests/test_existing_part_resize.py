"""Regression coverage for original-model hole anchoring and itemized deviation checks."""
from copy import deepcopy
import unittest

from existing_part_resize import audit_geometry_items, compare_geometry


def tube(length, bores):
    return {
        'lower': (0, 0, 0), 'upper': (40, 60, length), 'bodies': 1, 'faces': 14,
        'cylinders': [(10, (15, 0, x - 5, 25, 3, x + 5)) for x in bores],
    }


def detailed_hollow_tube(length, bores, *, height=60.0, wall=3.0, end_angle_deg=0.0):
    import math
    nz = math.cos(math.radians(end_angle_deg))
    ny = math.sin(math.radians(end_angle_deg))
    cyl_details = [
        {
            'diameter_mm': 10.0,
            'axis': (0.0, 1.0, 0.0),
            'origin_mm': (20.0, 0.0, float(z)),
            'box_mm': (15.0, 0.0, float(z) - 5.0, 25.0, wall, float(z) + 5.0),
        }
        for z in bores
    ]
    planes = [
        # Outer walls (4)
        {'normal': (-1.0, 0.0, 0.0), 'box_mm': (0.0, 0.0, 0.0, 0.0, height, float(length))},
        {'normal': (1.0, 0.0, 0.0), 'box_mm': (40.0, 0.0, 0.0, 40.0, height, float(length))},
        {'normal': (0.0, -1.0, 0.0), 'box_mm': (0.0, 0.0, 0.0, 40.0, 0.0, float(length))},
        {'normal': (0.0, 1.0, 0.0), 'box_mm': (0.0, height, 0.0, 40.0, height, float(length))},
        # Inner cavity walls (4)
        {'normal': (1.0, 0.0, 0.0), 'box_mm': (wall, wall, 0.0, wall, height - wall, float(length))},
        {'normal': (-1.0, 0.0, 0.0), 'box_mm': (40.0 - wall, wall, 0.0, 40.0 - wall, height - wall, float(length))},
        {'normal': (0.0, 1.0, 0.0), 'box_mm': (wall, wall, 0.0, 40.0 - wall, wall, float(length))},
        {'normal': (0.0, -1.0, 0.0), 'box_mm': (wall, height - wall, 0.0, 40.0 - wall, height - wall, float(length))},
        # End faces (2)
        {'normal': (0.0, 0.0, -1.0), 'box_mm': (0.0, 0.0, 0.0, 40.0, height, 0.0)},
        {'normal': (0.0, ny, nz), 'box_mm': (0.0, 0.0, float(length) - (5.0 if end_angle_deg else 0.0), 40.0, height, float(length))},
    ]
    return {
        'lower': (0.0, 0.0, 0.0),
        'upper': (40.0, height, float(length)),
        'bodies': 1,
        'faces': 14,
        'cylinders': [(c['diameter_mm'], c['box_mm']) for c in cyl_details],
        'cylinder_details': cyl_details,
        'planes': planes,
    }


def detailed_hollow_roller(length, *, journal_d=15.0, barrel_od=50.0, barrel_id=47.6):
    cyl_details = [
        {
            'diameter_mm': journal_d,
            'axis': (1.0, 0.0, 0.0),
            'origin_mm': (0.0, 25.0, 25.0),
            'box_mm': (0.0, 25.0 - journal_d / 2, 25.0 - journal_d / 2, 25.0, 25.0 + journal_d / 2, 25.0 + journal_d / 2),
        },
        {
            'diameter_mm': journal_d,
            'axis': (1.0, 0.0, 0.0),
            'origin_mm': (float(length) - 25.0, 25.0, 25.0),
            'box_mm': (float(length) - 25.0, 25.0 - journal_d / 2, 25.0 - journal_d / 2, float(length), 25.0 + journal_d / 2, 25.0 + journal_d / 2),
        },
        {
            'diameter_mm': barrel_od,
            'axis': (1.0, 0.0, 0.0),
            'origin_mm': (25.0, 25.0, 25.0),
            'box_mm': (25.0, 0.0, 0.0, float(length) - 25.0, barrel_od, barrel_od),
        },
        {
            'diameter_mm': barrel_id,
            'axis': (1.0, 0.0, 0.0),
            'origin_mm': (25.0, 25.0, 25.0),
            'box_mm': (25.0, (barrel_od - barrel_id) / 2, (barrel_od - barrel_id) / 2, float(length) - 25.0, (barrel_od + barrel_id) / 2, (barrel_od + barrel_id) / 2),
        },
    ]
    planes = [
        {'normal': (-1.0, 0.0, 0.0), 'box_mm': (0.0, 17.5, 17.5, 0.0, 32.5, 32.5)},
        {'normal': (1.0, 0.0, 0.0), 'box_mm': (float(length), 17.5, 17.5, float(length), 32.5, 32.5)},
    ]
    return {
        'lower': (0.0, 0.0, 0.0),
        'upper': (float(length), barrel_od, barrel_od),
        'bodies': 1,
        'faces': 10,
        'cylinders': [(c['diameter_mm'], c['box_mm']) for c in cyl_details],
        'cylinder_details': cyl_details,
        'planes': planes,
    }


class ExistingPartResizeTests(unittest.TestCase):
    def test_centered_holes_preserve_pattern_but_change_end_distance(self):
        original = tube(640, (270, 370))
        resized = tube(660, (280, 380))
        self.assertTrue(all(compare_geometry(original, resized, 2, 660, True).values()))
        self.assertFalse(compare_geometry(original, resized, 2, 660, False)['cylindrical_interfaces'])

    def test_holes_shifted_across_tube_face_fail_even_with_correct_diameter(self):
        original = tube(640, (270, 370))
        resized = tube(660, (280, 380))
        resized['cylinders'][0] = (10, (18, 0, 275, 28, 3, 285))
        self.assertFalse(compare_geometry(original, resized, 2, 660, True)['cylindrical_interfaces'])

    def test_itemized_audit_passes_hollow_tube_and_hollow_roller(self):
        t_before = detailed_hollow_tube(640, (270, 370), wall=3.0)
        t_after = detailed_hollow_tube(660, (280, 380), wall=3.0)
        res_tube = audit_geometry_items(t_before, t_after, 2, 660.0, True)
        self.assertEqual(res_tube['deviations'], [])
        self.assertTrue(res_tube['itemized_checks']['wall_thickness']['passed'])
        self.assertEqual(res_tube['itemized_checks']['wall_thickness']['actual_mm'], [3.0, 3.0, 3.0, 3.0])
        self.assertTrue(res_tube['itemized_checks']['hole_positions']['passed'])
        self.assertTrue(res_tube['itemized_checks']['end_cuts']['passed'])

        r_before = detailed_hollow_roller(700)
        r_after = detailed_hollow_roller(720)
        res_roller = audit_geometry_items(r_before, r_after, 0, 720.0, False)
        self.assertEqual(res_roller['deviations'], [])
        self.assertTrue(res_roller['itemized_checks']['shaft_end_diameters']['passed'])
        self.assertEqual(res_roller['itemized_checks']['wall_thickness']['actual_mm'], [1.2])
        self.assertTrue(res_roller['itemized_checks']['end_cuts']['passed'])

    def test_itemized_audit_pinpoints_each_specific_deviation(self):
        # 1. shaft_end_diameters deviation
        r_before = detailed_hollow_roller(700, journal_d=15.0)
        r_bad_shaft = detailed_hollow_roller(720, journal_d=14.0)
        dev_shaft = audit_geometry_items(r_before, r_bad_shaft, 0, 720.0, False)
        self.assertIn('shaft_end_diameters', {d['item'] for d in dev_shaft['deviations']})
        self.assertFalse(dev_shaft['itemized_checks']['shaft_end_diameters']['passed'])

        # 2. section deviation
        t_before = detailed_hollow_tube(640, (270, 370), height=60.0, wall=3.0)
        t_bad_sec = detailed_hollow_tube(660, (280, 380), height=62.0, wall=3.0)
        dev_sec = audit_geometry_items(t_before, t_bad_sec, 2, 660.0, True)
        self.assertIn('section', {d['item'] for d in dev_sec['deviations']})
        self.assertFalse(dev_sec['itemized_checks']['section']['passed'])

        # 3. wall_thickness deviation
        t_bad_wall = detailed_hollow_tube(660, (280, 380), height=60.0, wall=2.0)
        dev_wall = audit_geometry_items(t_before, t_bad_wall, 2, 660.0, True)
        self.assertIn('wall_thickness', {d['item'] for d in dev_wall['deviations']})
        self.assertFalse(dev_wall['itemized_checks']['wall_thickness']['passed'])

        # 4. hole_positions deviation
        t_bad_hole = detailed_hollow_tube(660, (270, 370), height=60.0, wall=3.0)
        dev_hole = audit_geometry_items(t_before, t_bad_hole, 2, 660.0, True)
        self.assertEqual([d['item'] for d in dev_hole['deviations']], ['hole_positions'])
        self.assertFalse(dev_hole['itemized_checks']['hole_positions']['passed'])

        # 5. end_cuts deviation
        t_bad_cut = detailed_hollow_tube(660, (280, 380), height=60.0, wall=3.0, end_angle_deg=45.0)
        dev_cut = audit_geometry_items(t_before, t_bad_cut, 2, 660.0, True)
        self.assertIn('end_cuts', {d['item'] for d in dev_cut['deviations']})
        self.assertFalse(dev_cut['itemized_checks']['end_cuts']['passed'])

        # Check backward compat with minimal dicts lacking planes/cylinder_details
        legacy_audit = audit_geometry_items(deepcopy(tube(640, (270, 370))), deepcopy(tube(660, (280, 380))), 2, 660.0, True)
        self.assertEqual(legacy_audit['deviations'], [])
        self.assertEqual(legacy_audit['itemized_checks']['wall_thickness']['status'], 'not_applicable')
        self.assertEqual(legacy_audit['itemized_checks']['end_cuts']['status'], 'not_applicable')

    def test_compute_target_dimension_value_exact_and_delta_modes(self):
        from existing_part_resize import compute_target_dimension_value

        exact_preview = {
            'axis': 0,
            'span_mm': [700.0, 50.0, 50.0],
            'candidates': {'D1@拉伸1': 700.0},
            'all_linear_dimensions': {'D1@拉伸1': 700.0, 'D2@草图1': 50.0},
        }
        exact_res = compute_target_dimension_value(exact_preview, 'D1@拉伸1', 720.0)
        self.assertEqual(exact_res['mode'], 'exact_total_length')
        self.assertEqual(exact_res['before_total_mm'], 700.0)
        self.assertEqual(exact_res['target_total_mm'], 720.0)
        self.assertEqual(exact_res['delta_mm'], 20.0)
        self.assertEqual(exact_res['dim_before_mm'], 700.0)
        self.assertEqual(exact_res['dim_target_mm'], 720.0)

        delta_preview = {
            'axis': 0,
            'span_mm': [720.0, 50.0, 50.0],
            'candidates': {},
            'all_linear_dimensions': {'D1@凸台-拉伸1': 660.0, 'D2@基准面1': 30.0},
        }
        delta_res = compute_target_dimension_value(delta_preview, 'D1@凸台-拉伸1', 740.0)
        self.assertEqual(delta_res['mode'], 'manual_delta_dimension')
        self.assertEqual(delta_res['before_total_mm'], 720.0)
        self.assertEqual(delta_res['target_total_mm'], 740.0)
        self.assertEqual(delta_res['delta_mm'], 20.0)
        self.assertEqual(delta_res['dim_before_mm'], 660.0)
        self.assertEqual(delta_res['dim_target_mm'], 680.0)

        with self.assertRaises(ValueError):
            compute_target_dimension_value(delta_preview, 'D2@基准面1', 680.0)

        with self.assertRaises(ValueError):
            compute_target_dimension_value(delta_preview, 'D99@不存在', 740.0)

        with self.assertRaises(ValueError):
            compute_target_dimension_value(delta_preview, 'D1@凸台-拉伸1', 0.0)

    def test_native_session_uses_sheet_batch_session(self):
        import inspect
        import existing_part_resize

        src = inspect.getsource(existing_part_resize._native)
        self.assertIn('sheet_batch_session', src)
        self.assertNotIn('attached_solidworks', src)
