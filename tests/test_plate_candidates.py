import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import ezdxf
from cad_analyzer import analyze_dxf
from plate_candidates import assess_plate_candidates


def drawing(path,*,bend=False,note=False):
    doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    s.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
    for point in [(10,10),(90,10),(10,50),(90,50)]:s.add_circle(point,2)
    if bend:
        doc.layers.new('BEND',dxfattribs={'color':1});s.add_line((50,0),(50,60),dxfattribs={'layer':'BEND'})
        s.add_text('此处为焊接线',dxfattribs={'insert':(0,80)})
    if note:s.add_text('工艺说明',dxfattribs={'insert':(20,30)})
    doc.saveas(path);return analyze_dxf(path)


class PlateCandidateTests(unittest.TestCase):
    def test_geometry_candidate_is_readonly_and_not_manufacturing_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'grid.dxf';analysis=drawing(path);before=path.read_bytes()
            with patch('sw_session.require_model_write') as guard:result=assess_plate_candidates(analysis)
            guard.assert_not_called();self.assertTrue(result['parts'][0]['geometry_supported'])
            self.assertFalse(result['manufacturing_approved']);self.assertFalse(result['parts'][0]['thickness_hint']['confirmed'])
            self.assertEqual(path.read_bytes(),before)

    def test_bends_and_unresolved_weld_scope_are_preserved_as_blockers(self):
        with tempfile.TemporaryDirectory() as folder:
            result=assess_plate_candidates(drawing(Path(folder)/'bent.dxf',bend=True))
            part=result['parts'][0]
            self.assertFalse(part['geometry_supported']);self.assertFalse(part['ordinary_flat_candidate'])
            self.assertIn('bends_present',part['blocked_reasons']);self.assertIn('line_roles_pending',part['blocked_reasons'])
            self.assertEqual(part['bend_count'],1)

    def test_text_inside_is_explicitly_unreviewed_not_proof_of_non_part(self):
        with tempfile.TemporaryDirectory() as folder:
            result=assess_plate_candidates(drawing(Path(folder)/'note.dxf',note=True))
            self.assertFalse(result['parts']);self.assertEqual(len(result['excluded']),1)
            self.assertIn('需核对',result['excluded'][0]['reason'])

    def test_source_change_during_inventory_invalidates_results(self):
        with tempfile.TemporaryDirectory() as folder:
            analysis=drawing(Path(folder)/'grid.dxf')
            with patch('sheet_metal_pipeline.file_hash',side_effect=['before','after']):
                with self.assertRaises(ValueError):assess_plate_candidates(analysis)
