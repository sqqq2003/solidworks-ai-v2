from pathlib import Path
import tempfile
import unittest
import ezdxf
from drawing_understanding import inspect_drawing


class AnnotationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'尺寸线.dxf';self.doc=ezdxf.new();self.doc.units=4;self.s=self.doc.modelspace()

    def inspect(self):
        self.doc.saveas(self.path);before=self.path.read_bytes();report=inspect_drawing(self.path)
        self.assertEqual(self.path.read_bytes(),before)
        return report

    def test_native_dimension_children_keep_source_and_never_become_bend_or_hole(self):
        self.s.add_lwpolyline([(0,0),(100,0),(100,60),(0,60)],close=True)
        dim=self.s.add_linear_dim(base=(0,80),p1=(0,60),p2=(100,60));dim.render()
        result=self.inspect();components=[r for r in result['entities'] if r.get('annotation_parent_id')]
        self.assertTrue(components)
        ids={r['id'] for r in components}
        self.assertTrue(all(not ids.intersection(f['sources']) for f in result['proposed_plan']['features']))
        roles={r['entity_id']:r for r in result['region_analysis']['roles']}
        self.assertTrue(all('dimension_component' in {c['role'] for c in roles[r['id']]['candidates']} for r in components))
        self.assertEqual(result['hole_pattern_analysis']['patterns'],[])

    def test_numeric_text_and_two_extensions_are_candidates_not_geometry_deletion(self):
        line=self.s.add_line((0,0),(40,0))
        self.s.add_line((0,-10),(0,5));self.s.add_line((40,-10),(40,5))
        self.s.add_text('40',dxfattribs={'insert':(18,2),'height':2})
        result=self.inspect();hints=result['annotation_analysis']['numeric_line_candidates']
        self.assertTrue(any(h['basis']=='numeric_text_above_line_with_extensions' for h in hints))
        self.assertTrue(all(not h['automatic_exclusion'] for h in hints))
        self.assertTrue(any(r['source_handle']==line.dxf.handle for r in result['entities']))

    def test_underline_alone_is_low_evidence_and_rotated_text_is_not_assumed_horizontal(self):
        self.s.add_line((0,0),(40,0));text=self.s.add_text('40',dxfattribs={'insert':(18,2),'height':2})
        hints=self.inspect()['annotation_analysis']['numeric_line_candidates']
        self.assertEqual(hints[0]['basis'],'numeric_text_above_line_only')
        text.dxf.rotation=90
        self.assertEqual(self.inspect()['annotation_analysis']['numeric_line_candidates'],[])

    def test_units_unknown_never_uses_millimetre_proximity_rules(self):
        self.doc.units=0;self.s.add_line((0,0),(40,0));self.s.add_text('40',dxfattribs={'insert':(18,2),'height':2})
        self.assertEqual(self.inspect()['annotation_analysis']['numeric_line_candidates'],[])

    def test_unrendered_dimension_keeps_annotation_and_reports_missing_graphics(self):
        dim=self.s.add_linear_dim(base=(0,20),p1=(0,0),p2=(40,0)).dimension
        dim.dxf.text='40';dim.dxf.actual_measurement=40
        result=self.inspect();row=next(r for r in result['entities'] if r['type']=='DIMENSION')
        self.assertEqual(row['geometry']['text'],'40')
        self.assertIn('dimension_rendering_missing',row['flags'])
        self.assertFalse(result['native_write_allowed'])
