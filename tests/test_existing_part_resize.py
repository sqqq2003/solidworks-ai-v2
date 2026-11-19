"""Regression coverage for the two original-model hole anchoring policies."""
import unittest

from existing_part_resize import compare_geometry


def tube(length, bores):
    return {
        'lower': (0, 0, 0), 'upper': (40, 60, length), 'bodies': 1, 'faces': 14,
        'cylinders': [(10, (15, 0, x - 5, 25, 3, x + 5)) for x in bores],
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
