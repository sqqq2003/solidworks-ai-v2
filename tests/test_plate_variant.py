import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import ezdxf
from cad_analyzer import analyze_dxf
from plate_variant import prepare_plate_variant,generate_plate_variant


def source(path,near=False,bend=False,extra=False):
    doc=ezdxf.new();doc.units=4;space=doc.modelspace()
    space.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
    for point in [(10,10),(90,10),(10,50),(90.01 if near else 90,50)]:space.add_circle(point,2)
    if extra:space.add_circle((50,30),3)
    if bend:
        doc.layers.new('BEND',dxfattribs={'color':1});space.add_line((50,0),(50,60),dxfattribs={'layer':'BEND'})
    doc.saveas(path);return analyze_dxf(path)


class PlateVariantPlanTests(unittest.TestCase):
    def test_both_policies_keep_diameters_and_count_without_applying_bend_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'grid.dxf';analysis=source(path);before=path.read_bytes()
            edge=prepare_plate_variant(analysis,0,2,160,80,'preserve_edge_margins')
            fixed=prepare_plate_variant(analysis,0,2,160,80,'fixed_pitch')
            self.assertEqual(edge['solution']['parameters']['pitch_xy_mm'],[140,60])
            self.assertEqual(fixed['solution']['parameters']['pitch_xy_mm'],[80,40])
            self.assertEqual(edge['solution']['radius_mm'],2);self.assertEqual(edge['solution']['instance_count'],4)
            self.assertIsNone(edge['source_plan']['bend_allowance']);self.assertEqual(path.read_bytes(),before)

    def test_unsupported_or_bent_sources_do_not_silently_become_flat_templates(self):
        with tempfile.TemporaryDirectory() as folder:
            for kwargs in ({'near':True},{'bend':True},{'extra':True}):
                analysis=source(Path(folder)/'grid.dxf',**kwargs)
                with self.assertRaises(ValueError):prepare_plate_variant(analysis,0,2,160,80,'preserve_edge_margins')

    def test_tampered_request_fails_before_native_ownership_or_output_creation(self):
        with tempfile.TemporaryDirectory() as folder:
            analysis=source(Path(folder)/'grid.dxf')
            request=prepare_plate_variant(analysis,0,2,160,80,'preserve_edge_margins')
            request['target_size_mm']=[200,80]
            with patch('sw_session.require_model_write') as guard:
                with self.assertRaises(ValueError):generate_plate_variant(analysis,request,Path(folder)/'output')
            guard.assert_not_called();self.assertFalse((Path(folder)/'output').exists())
