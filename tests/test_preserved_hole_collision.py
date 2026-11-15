"""Independent circle/capsule examples, including prior false collision reports."""
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from cad_analyzer import Primitive, SketchSegment, analyze_cad_file
from profile_edit import _holes_overlap, _segment_distance, _hole_safe_inside, resize_profile_dimensions


def circle(x, y, radius):
    return Primitive((), True, False, '0', 'CIRCLE', circle_center=(x,y), circle_radius=radius)


def capsule(cx, cy, angle=0, length=10, radius=3):
    def p(x,y):
        return (cx+x*math.cos(angle)-y*math.sin(angle),
                cy+x*math.sin(angle)+y*math.cos(angle))
    h=length/2; r=radius
    curves=(SketchSegment(p(-h,-r),p(h,-r)),
            SketchSegment(p(h,-r),p(h,r),p(h,0),math.pi),
            SketchSegment(p(h,r),p(-h,r)),
            SketchSegment(p(-h,r),p(-h,-r),p(-h,0),math.pi))
    return Primitive(tuple(s.start for s in curves),True,False,'0','LINE_LOOP',curve_segments=curves)


class PreservedCollisionTests(unittest.TestCase):
    def test_oblique_edge_cannot_hide_between_circle_samples(self):
        angle=math.pi/32
        def rotate(x,y):
            return (x*math.cos(angle)-y*math.sin(angle),x*math.sin(angle)+y*math.cos(angle))
        for edge,expected in ((-4.99,False),(-5,False),(-5.01,True)):
            outer=Primitive(tuple(rotate(x,y) for x,y in [(edge,-20),(20,-20),(20,20),(edge,20)]),True,False,'0','LINE_LOOP')
            with self.subTest(edge=edge):
                self.assertEqual(_hole_safe_inside(circle(0,0,5),outer),expected)

    def test_circle_outline_and_slot_tangency_are_rejected(self):
        outer=circle(0,0,10)
        self.assertTrue(_hole_safe_inside(circle(4.99,0,5),outer))
        self.assertFalse(_hole_safe_inside(circle(5,0,5),outer))
        for radius,expected in ((8.01,True),(8,False),(7.99,False)):
            self.assertEqual(_hole_safe_inside(capsule(0,0),circle(0,0,radius)),expected)

    def test_concave_notch_cannot_cross_slot_between_endpoints(self):
        # Both slot caps and sampled endpoints fit, but the narrow notch
        # cuts through the middle of the slot's upper straight side.
        points=((-20,-10),(20,-10),(20,10),(.2,10),(.2,2),
                (-.2,2),(-.2,10),(-20,10))
        outer=Primitive(points,True,False,'0','LINE_LOOP')
        self.assertFalse(_hole_safe_inside(capsule(0,0),outer))

    def test_curved_outer_uses_arc_instead_of_its_endpoint_chord(self):
        outer=capsule(0,0,length=20,radius=10)
        self.assertTrue(_hole_safe_inside(circle(17,0,2),outer))
        self.assertFalse(_hole_safe_inside(circle(18,0,2),outer))

    def test_touching_hole_refused_before_cad_session(self):
        import ezdxf
        import sw_tool_cli
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'touch.dxf';d=ezdxf.new();d.units=4;m=d.modelspace()
            m.add_lwpolyline([(0,0),(80,0),(80,50),(0,50)],close=True)
            m.add_circle((10,25),5);d.saveas(source);before=source.read_bytes()
            args=['--mode','sheet','--input',str(source),'--out',str(root/'never.SLDPRT'),
                  '--profile','1','--flat-only','--thickness','1.5','--uniform-scale','.5',
                  '--preserve-circle-holes','--sw-exe',str(root/'SLDWORKS.exe')]
            with patch('sw_session.run_on_task_sta') as sta,patch('sw_tool_cli.emit') as emit:
                self.assertEqual(sw_tool_cli.main(args),2)
            sta.assert_not_called();self.assertEqual(source.read_bytes(),before)
            self.assertTrue(any(c.args[0]=='error' and c.kwargs.get('cad_executed') is False for c in emit.call_args_list))

    def test_segment_distance_crossing_parallel_and_degenerate(self):
        for points,expected in (
            (((0,0),(10,10),(0,10),(10,0)),0),
            (((0,0),(10,0),(2,3),(7,3)),3),
            (((0,0),(10,0),(2,0),(7,0)),0),
            (((0,0),(1,0),(3,0),(4,0)),2),
            (((0,0),(0,0),(3,4),(3,4)),5),
            (((0,0),(0,0),(-1,2),(1,2)),2),
        ):
            with self.subTest(points=points):
                self.assertAlmostEqual(_segment_distance(*points),expected)

    def test_parallel_diagonal_slots_with_overlapping_boxes_are_separate(self):
        a=capsule(0,0,math.pi/4)
        b=capsule(7.5,-7.5,math.pi/4)
        self.assertFalse(_holes_overlap(a,b))
        self.assertFalse(_holes_overlap(b,a))

    def test_slot_side_end_crossing_and_circle_contacts(self):
        a=capsule(0,0)
        for b,expected in (
            (capsule(0,6.01),False),(capsule(0,6),True),
            (capsule(0,5.9),True),(capsule(16.01,0),False),
            (capsule(16,0),True),(capsule(0,0,math.pi/2),True),
            (circle(0,5.01,2),False),(circle(0,5,2),True),
            (circle(10.01,0,2),False),(circle(10,0,2),True),
        ):
            with self.subTest(b=b):
                self.assertEqual(_holes_overlap(a,b),expected)
                self.assertEqual(_holes_overlap(b,a),expected)

    def test_circles_and_unknown_shapes_keep_safe_behavior(self):
        self.assertFalse(_holes_overlap(circle(0,0,2),circle(4.01,0,2)))
        self.assertTrue(_holes_overlap(circle(0,0,2),circle(4,0,2)))
        unknown=replace(capsule(0,0),curve_segments=())
        self.assertTrue(_holes_overlap(unknown,circle(0,0,2)))

    def test_contact_is_invariant_under_rigid_transform(self):
        # A long capsule and a small round hole near a side: rotate/translate
        # both without changing the known 0.01 mm separation or penetration.
        for angle in (0,.37,math.pi/2,2.7):
            for offset,expected in ((5.01,False),(4.99,True)):
                with self.subTest(angle=angle,offset=offset):
                    hole=circle(123-offset*math.sin(angle),-47+offset*math.cos(angle),2)
                    self.assertEqual(_holes_overlap(capsule(123,-47,angle),hole),expected)

    def test_parsed_parallel_slots_can_shrink_without_changing_slot_sizes(self):
        from work.desktop_flat_delivery_trial import flat_fixture
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'part.dxf';flat_fixture(path,parallel_obrounds=True)
            before=path.read_bytes();analysis=analyze_cad_file(path)
            result=resize_profile_dimensions(analysis,0,width_mm=60,height_mm=37.5,preserve_circle_holes=True)
            slots=[p for p in result.profiles if len(p.curve_segments)==4 and any(s.center for s in p.curve_segments)]
            self.assertEqual(len(slots),2)
            self.assertFalse(_holes_overlap(*slots))
            for part in slots:
                arcs=[s for s in part.curve_segments if s.center is not None]
                self.assertAlmostEqual(math.dist(arcs[0].center,arcs[1].center),10)
                self.assertAlmostEqual(math.dist(arcs[0].start,arcs[0].center),3)
            self.assertEqual(path.read_bytes(),before)


if __name__=='__main__':unittest.main()
