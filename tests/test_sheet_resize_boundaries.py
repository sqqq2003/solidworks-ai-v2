"""Shrinking must fail before acquiring a CAD writer or changing the source."""
import math
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import ezdxf
import sw_tool_cli
from cad_analyzer import Primitive, SketchSegment
from profile_edit import _looks_like_obround, _hole_safe_inside


def slot():
    segments = (
        SketchSegment((20, 20), (40, 20)),
        SketchSegment((40, 20), (40, 30), (40, 25), math.pi),
        SketchSegment((40, 30), (20, 30)),
        SketchSegment((20, 30), (20, 20), (20, 25), math.pi),
    )
    return Primitive(tuple(s.start for s in segments), True, False, '0',
                     'LINE_LOOP', curve_segments=segments)


class PreservedHoleBoundaryTests(unittest.TestCase):
    def test_literal_slot_export_signature_checks_arc_shape(self):
        from work.desktop_flat_delivery_trial import flat_fixture
        from work.native_factory_bend_trial import cutting_signature
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder)/'expected.dxf'
            target = Path(folder)/'changed.dxf'
            flat_fixture(source, factor=1.5, obround=True, keep_slot=True)
            expected = cutting_signature(source)
            self.assertEqual(len(expected['arcs']), 2)
            self.assertEqual([a[:2] for a in expected['arcs']], [(3,180),(3,180)])
            for change in ('radius', 'sweep', 'missing'):
                with self.subTest(change=change):
                    doc = ezdxf.readfile(source); m = doc.modelspace()
                    arc = next(iter(m.query('ARC')))
                    if change == 'radius': arc.dxf.radius = 4
                    elif change == 'sweep': arc.dxf.end_angle += 15
                    else: m.delete_entity(arc)
                    doc.saveas(target)
                    self.assertNotEqual(cutting_signature(target), expected)

    def test_obround_accepts_rotated_and_reversed_slots(self):
        for angle in (0, .37, math.pi/2):
            def rotate(p):
                return (p[0]*math.cos(angle)-p[1]*math.sin(angle),
                        p[0]*math.sin(angle)+p[1]*math.cos(angle))
            source = slot()
            curves = tuple(SketchSegment(rotate(s.start), rotate(s.end),
                           rotate(s.center) if s.center else None, s.sweep_angle)
                           for s in source.curve_segments)
            for reverse in (False, True):
                with self.subTest(angle=angle, reverse=reverse):
                    current = (tuple(SketchSegment(s.end, s.start, s.center, -s.sweep_angle)
                                     for s in reversed(curves)) if reverse else curves)
                    self.assertTrue(_looks_like_obround(replace(source, curve_segments=current)))

    def test_mixed_arcs_are_not_automatically_obround(self):
        source = slot()
        inward = tuple(replace(s, sweep_angle=-s.sweep_angle) if s.center else s
                       for s in source.curve_segments)
        self.assertFalse(_looks_like_obround(replace(source, curve_segments=inward)))
        for change in ({'sweep_angle': math.pi/2}, {'center': (41, 25)},
                       {'sweep_angle': -math.pi}):
            with self.subTest(change=change):
                curves = list(source.curve_segments)
                curves[1] = replace(curves[1], **change)
                self.assertFalse(_looks_like_obround(replace(source, curve_segments=tuple(curves))))

    def test_slot_arc_bulge_outside_outline_is_rejected(self):
        # All four join endpoints are inside, but the left arc reaches x=15.
        outer = Primitive(((18,0),(80,0),(80,50),(18,50),(18,0)),
                          True, False, '0', 'LINE_LOOP')
        self.assertFalse(_hole_safe_inside(slot(), outer))

    def test_shrink_guards_run_before_owned_cad_session(self):
        for name, circles, scale, message in (
            ('outside', [(5,25,4)], '.5', '超出'),
            ('overlap', [(35,25,6),(55,25,6)], '.5', '重叠'),
        ):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as folder:
                root = Path(folder); source = root/'source.dxf'
                doc = ezdxf.new(); doc.units = 4; m = doc.modelspace()
                m.add_lwpolyline([(0,0),(100,0),(100,50),(0,50)], close=True)
                for x,y,r in circles: m.add_circle((x,y),r)
                doc.saveas(source); original = source.read_bytes()
                output = root/'never.SLDPRT'
                args = ['--mode','sheet','--input',str(source),'--out',str(output),
                        '--flat-only','--thickness','1.5','--profile','1',
                        '--uniform-scale',scale,'--preserve-circle-holes',
                        '--sw-exe',str(root/'SLDWORKS.exe')]
                with patch('sw_session.run_on_task_sta') as sta, patch('sw_tool_cli.emit') as emit:
                    self.assertEqual(sw_tool_cli.main(args), 2)
                sta.assert_not_called()
                self.assertEqual(source.read_bytes(), original)
                self.assertFalse(output.exists())
                errors = [c for c in emit.call_args_list if c.args[0] == 'error']
                self.assertTrue(errors)
                self.assertIn(message, str(errors))
                self.assertIs(errors[-1].kwargs['cad_executed'], False)


if __name__ == '__main__':
    unittest.main()
