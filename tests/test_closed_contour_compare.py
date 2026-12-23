"""Missing/moved slots and opposite semicircles must not pass an envelope check."""
import tempfile
import unittest
from pathlib import Path
import ezdxf
from cad_analyzer import analyze_dxf
from sheet_dimension_compare import compare_closed_contours


class ClosedContourTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.ref=self.root/'source.dxf';self.got=self.root/'actual.dxf'

    def drawing(self,path,*,missing=False,move=0,reverse_arc=False,shift=0,units=4,semicircle=False):
        d=ezdxf.new();d.units=units;m=d.modelspace()
        m.add_lwpolyline([(shift,0),(120+shift,0),(120+shift,80),(shift,80)],close=True)
        if not missing:
            if semicircle:
                m.add_lwpolyline([(40+shift,40,-1 if reverse_arc else 1),(60+shift,40,0)],format='xyb',close=True)
                # Break whole-part reflection symmetry; only the arc changes.
                m.add_circle((18+shift,13),2)
            else:
                m.add_lwpolyline([(20+shift,20+move,0),(24+shift,20+move,1),
                                 (24+shift,30+move,0),(20+shift,30+move,1)],format='xyb',close=True)
        d.saveas(path)

    def compare(self):
        a=analyze_dxf(self.ref)
        return compare_closed_contours(self.ref,self.got,reference_indices=[i for i,p in enumerate(a.profiles) if p.closed],numerical_tolerance_mm=.01)

    def test_translation_matches_and_never_approves_manufacturing(self):
        self.drawing(self.ref);self.drawing(self.got,shift=400)
        result=self.compare()
        self.assertEqual(result['status'],'contours_match_datum_review_required')
        self.assertEqual(result['actual_contours'],2)
        self.assertFalse(result['manufacturing_approved'])

    def test_missing_and_moved_slots_fail_with_identical_outer_envelope(self):
        self.drawing(self.ref)
        for options in ({'missing':True},{'move':2}):
            self.drawing(self.got,**options)
            result=self.compare();self.assertEqual(result['status'],'contour_mismatch')
            self.assertEqual(result['reference_size_mm'],result['actual_size_mm'])

    def test_opposite_semicircle_is_not_equal_despite_same_endpoints_and_radius(self):
        self.drawing(self.ref,semicircle=True);self.drawing(self.got,semicircle=True,reverse_arc=True)
        self.assertEqual(self.compare()['status'],'contour_mismatch')

    def test_units_and_unbounded_tolerance_refused(self):
        self.drawing(self.ref);self.drawing(self.got,units=1)
        with self.assertRaisesRegex(ValueError,'millimetre'):self.compare()
        with self.assertRaises(ValueError):compare_closed_contours(self.ref,self.got,reference_indices=[0],numerical_tolerance_mm=100)

    def test_duplicate_source_selection_refused(self):
        self.drawing(self.ref);self.drawing(self.got)
        with self.assertRaises(ValueError):compare_closed_contours(self.ref,self.got,reference_indices=[0,0],numerical_tolerance_mm=.01)
