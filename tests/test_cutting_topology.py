import tempfile
import unittest
from pathlib import Path
import ezdxf
from sheet_cad_delivery import audit_cutting_dxf


class CuttingTopologyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'cut.dxf'
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()

    def rect(self):
        self.m.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True)

    def audit(self,size=(80,40)):
        self.doc.saveas(self.path);before=self.path.read_bytes();r=audit_cutting_dxf(self.path,expected_size_mm=size)
        self.assertEqual(self.path.read_bytes(),before);return r

    def test_closed_outer_and_circle_holes_pass_readonly(self):
        self.rect();self.m.add_circle((20,20),4);self.m.add_circle((60,20),4)
        r=self.audit();self.assertFalse(r['issues']);self.assertEqual(r['topology']['closed_loop_count'],3)
        self.assertFalse(r['topology']['hole_geometry_verified']);self.assertFalse(r['manufacturing_approved'])

    def test_flat_export_pair_keeps_bend_lines_out_of_cutting_file(self):
        from types import SimpleNamespace
        from sheet_cad_delivery import export_sheet_dxf_pair

        self.rect()
        calls = []

        def export(path, source, action, single, alignment, flip_x, flip_y, mask, views):
            calls.append(mask)
            self.doc.saveas(path)
            return True

        reference = self.path.with_name('reference.dxf')
        result = export_sheet_dxf_pair(SimpleNamespace(ExportToDWG2=export), 'part.SLDPRT',
                                       self.path, reference)
        self.assertEqual(calls, [1, 5])
        self.assertTrue(result['cutting_audit']['topology']['verified'])
        self.assertTrue(reference.is_file())
        with self.assertRaises(FileExistsError):
            export_sheet_dxf_pair(SimpleNamespace(ExportToDWG2=export), 'part.SLDPRT',
                                  self.path, self.path)

    def test_gap_rejected_despite_matching_bounds(self):
        for p,q in [((0,0),(80,0)),((80,0),(80,40)),((80,40),(0,40)),((0,40),(0,.0001))]:self.m.add_line(p,q)
        r=self.audit();self.assertTrue(r['numeric_scale_verified']);self.assertIn('open_or_branched_cutting_path',r['issues'])
        self.assertEqual({tuple(row['xy_mm']) for row in r['topology']['issue_locations']},
                         {(0, 0), (0, .0001)})

    def test_stray_marking_line_and_branch_rejected(self):
        self.rect();self.m.add_line((40,0),(40,40))
        self.assertIn('open_or_branched_cutting_path',self.audit()['issues'])

    def test_reversed_duplicate_and_duplicate_circle_rejected(self):
        self.rect();self.m.add_line((80,0),(0,0));self.m.add_circle((20,20),4);self.m.add_circle((20,20),4)
        self.assertIn('duplicate_cutting_primitive',self.audit()['issues'])

    def test_arcs_join_lines_as_closed_obround(self):
        self.m.add_line((10,0),(70,0));self.m.add_arc((70,10),10,270,90)
        self.m.add_line((70,20),(10,20));self.m.add_arc((10,10),10,90,270)
        r=self.audit((80,20));self.assertFalse(r['issues']);self.assertEqual(r['topology']['closed_loop_count'],1)

    def test_bulged_polyline_and_legacy_polyline_pass(self):
        self.m.add_lwpolyline([(10,0,0),(70,0,1),(70,20,0),(10,20,1)],format='xyb',close=True)
        self.assertFalse(self.audit((80,20))['issues'])
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()
        self.m.add_polyline2d([(0,0),(80,0),(80,40),(0,40)],close=True)
        self.assertFalse(self.audit()['issues'])

    def test_width_or_z_geometry_rejected(self):
        self.m.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True,dxfattribs={'const_width':1})
        self.assertIn('unsupported_cutting_polyline_width_or_dimension',self.audit()['issues'])
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace();self.rect();self.m.add_circle((20,20,1),4)
        self.assertIn('non_planar_or_invalid_cutting_geometry',self.audit()['issues'])

    def test_endpoint_join_uses_mm_even_for_inches(self):
        self.doc.units=1
        for p,q in [((0,0),(2,0)),((2,0),(2,1)),((2,1),(0,1)),((0,1),(0,.000001))]:self.m.add_line(p,q)
        r=self.audit((50.8,25.4));self.assertIn('open_or_branched_cutting_path',r['issues'])

    def test_primitive_budget_refuses_without_unbounded_expansion(self):
        from cutting_topology import audit_cutting_topology
        self.rect();r=audit_cutting_topology(list(self.m),1,max_primitives=2)
        self.assertIn('cutting_primitive_budget_exceeded',r['issues'])

    def test_notes_cannot_ignore_open_paths_with_correct_scale(self):
        from shop_notes import write_shop_notes
        self.rect();self.m.add_line((10,10),(20,10));self.audit()
        notes=self.path.with_suffix('.txt')
        with self.assertRaises(ValueError):write_shop_notes(notes,cutting_dxf=self.path,expected_size_mm=[80,40],thickness_mm=3,bend_count=0)
        self.assertFalse(notes.exists())

    def test_partial_collinear_and_arc_overlaps_rejected(self):
        # Split bottom edge into two partially overlapping segments (degree still 2 if loop wraps back, or overlap on edge).
        self.rect();self.m.add_line((10,0),(50,0))
        r=self.audit()
        self.assertIn('overlapping_cutting_primitives',r['issues'])
        # Arc overlapping a circle
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()
        self.rect();self.m.add_circle((20,20),5);self.m.add_arc((20,20),5,0,90)
        self.assertIn('overlapping_cutting_primitives',self.audit()['issues'])

    def test_bowtie_self_intersection_hole_crossing_and_ring_intersection_rejected(self):
        # Bowtie figure-8 with matching 80x40 bounds and degree-2 vertices
        self.m.add_lwpolyline([(0,0),(80,40),(80,0),(0,40)],close=True)
        r=self.audit()
        self.assertTrue(r['numeric_scale_verified'])
        self.assertIn('self_or_ring_intersecting_cutting_path',r['issues'])
        # Hole crossing outer boundary
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()
        self.rect();self.m.add_circle((3,20),5)
        self.assertIn('self_or_ring_intersecting_cutting_path',self.audit((82,40))['issues'])
        # Two internal holes intersecting each other
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()
        self.rect();self.m.add_circle((30,20),6);self.m.add_circle((38,20),6)
        self.assertIn('self_or_ring_intersecting_cutting_path',self.audit()['issues'])

    def test_nested_island_inside_hole_and_disjoint_outer_loops_rejected(self):
        # Island inside a hole (depth 2)
        self.rect();self.m.add_circle((40,20),12);self.m.add_circle((40,20),4)
        self.assertIn('nested_island_or_wrong_contour_hierarchy',self.audit()['issues'])
        # Disjoint loop tucked inside concave notch of an L-plate (same 80x40 bounds)
        self.doc=ezdxf.new();self.doc.units=4;self.m=self.doc.modelspace()
        self.m.add_lwpolyline([(0,0),(80,0),(80,20),(40,20),(40,40),(0,40)],close=True)
        self.m.add_circle((60,30),4)
        self.assertIn('multiple_disjoint_outer_contours',self.audit()['issues'])
