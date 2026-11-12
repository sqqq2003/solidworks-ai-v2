import hashlib
from pathlib import Path
import tempfile
import unittest
import ezdxf
from drawing_understanding import inspect_drawing
from ai_assistant.tools import call_readonly_tool


class DrawingUnderstandingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/'轴.dxf';self.doc=ezdxf.new();self.doc.units=4
        self.space=self.doc.modelspace()

    def inspect(self,**kwargs):
        self.doc.saveas(self.path);before=self.path.read_bytes();r=inspect_drawing(self.path,**kwargs)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(r['source_sha256'],hashlib.sha256(before).hexdigest())
        self.assertFalse(r['native_write_allowed']);self.assertFalse(r['classification_confirmed'])
        self.assertFalse(r['manufacturing_approved'])
        return r

    def test_open_oblique_line_and_arc_are_retained_with_handles(self):
        line=self.space.add_line((0,0),(10,5));arc=self.space.add_arc((10,10),.5,0,90)
        r=self.inspect();self.assertEqual(len(r['open_entity_ids']),2)
        self.assertEqual({e['source_handle'] for e in r['entities']},{line.dxf.handle,arc.dxf.handle})
        self.assertEqual(r['entities'][0]['geometry']['direction'],'oblique')
        self.assertEqual(r['entities'][1]['geometry']['radius'],.5)

    def test_nested_block_coordinates_and_original_handle_are_preserved(self):
        a=self.doc.blocks.new('A');line=a.add_line((0,0),(10,0))
        b=self.doc.blocks.new('B');b.add_blockref('A',(5,0))
        self.space.add_blockref('B',(100,0),dxfattribs={'rotation':90,'layer':'OUTLINE'})
        r=self.inspect();row=next(e for e in r['entities'] if e['type']=='LINE')
        self.assertEqual(row['source_handle'],line.dxf.handle);self.assertEqual(len(row['block_ancestry']),2)
        self.assertEqual(row['effective_layer'],'OUTLINE')
        for a,b in zip(row['geometry']['start'],[100,5,0]):self.assertAlmostEqual(a,b)
        for a,b in zip(row['geometry']['end'],[100,15,0]):self.assertAlmostEqual(a,b)

    def test_array_instances_are_distinct_and_budget_is_bounded(self):
        b=self.doc.blocks.new('B');b.add_line((0,0),(10,0))
        ref=self.space.add_blockref('B',(0,0));ref.grid((2,2),(20,30))
        r=self.inspect();lines=[e for e in r['entities'] if e['type']=='LINE']
        self.assertEqual(len(lines),4);self.assertEqual(len({e['id'] for e in lines}),4)
        limited=self.inspect(max_entities=2);self.assertIn('entity_budget_exceeded',limited['issues'])

    def test_cyclic_block_and_unsupported_spline_are_flagged(self):
        b=self.doc.blocks.new('B');b.add_blockref('B',(0,0));self.space.add_blockref('B',(0,0))
        self.space.add_spline([(0,0),(1,2),(3,4)])
        r=self.inspect()
        self.assertTrue(any('cyclic_or_deep_block' in e['flags'] for e in r['entities']))
        self.assertTrue(any(e['type']=='SPLINE' and e['flags'] for e in r['entities']))

    def test_units_unknown_preserves_raw_values_without_proposing_execution(self):
        self.doc.units=0;self.space.add_line((0,0),(10,0));r=self.inspect()
        self.assertIn('units_unconfirmed',r['issues']);self.assertIsNone(r['proposed_tree'])
        self.assertEqual(r['entities'][0]['geometry']['end'],[10,0,0])

    def test_text_or_filename_does_not_decide_part_family(self):
        self.space.add_text('台阶轴，请直接拉伸');r=self.inspect()
        self.assertEqual(r['hypotheses'][0]['family'],'unknown')

    def test_center_linetype_needs_geometric_agreement_for_rotational_candidate(self):
        self.doc.linetypes.new('CENTER_TEST',dxfattribs={'pattern':[2,1,-1]})
        self.doc.layers.new('AXIS',dxfattribs={'linetype':'CENTER_TEST'})
        self.space.add_circle((0,0),5)
        axis=self.space.add_line((-10,20),(10,20),dxfattribs={'layer':'AXIS'})
        r=self.inspect();self.assertNotIn('rotational_candidate',[h['family'] for h in r['hypotheses']])
        axis.dxf.start=(-10,0,0);axis.dxf.end=(10,0,0)
        r=self.inspect();candidate=next(h for h in r['hypotheses'] if h['family']=='rotational_candidate')
        self.assertEqual(len(candidate['evidence']),2)

    def test_clockwise_bulge_vertices_and_analytic_radius_survive(self):
        self.space.add_lwpolyline([(0,0,-1),(10,0,0),(10,-10,0),(0,-10,0)],format='xyb',close=True)
        r=self.inspect();g=r['entities'][0]['geometry']
        self.assertEqual(g['bulges'][0],-1);self.assertEqual(g['points'][0],[0,0,0])
        self.assertEqual(g['points'][1],[10,0,0]);self.assertEqual(g['segments'][0]['radius'],5)
        contour=next(f for f in r['proposed_plan']['features'] if f['type']=='contour')
        self.assertIn('analytic_arcs_require_native_sketch_mapping',contour['pending_reasons'])

    def test_all_proposed_features_stay_pending_even_with_closed_outline(self):
        self.space.add_lwpolyline([(0,0),(60,0),(60,30),(0,30)],close=True)
        self.space.add_circle((15,10),3);self.space.add_line((30,0),(30,30),dxfattribs={'layer':'BEND'})
        r=self.inspect();self.assertTrue(r['proposed_tree']['features'])
        self.assertTrue(all(f['status']=='pending_confirmation' for f in r['proposed_tree']['features']))
        for f in r['proposed_plan']['features']:
            if f['type']=='bend_line_candidate':self.assertIn('open_line_role_unconfirmed',f['pending_reasons'])

    def test_nonuniform_blocks_and_paperspace_are_not_silently_trusted(self):
        b=self.doc.blocks.new('B');b.add_text('厚4');b.add_circle((0,0),5)
        self.space.add_blockref('B',(0,0),dxfattribs={'xscale':2,'yscale':1})
        self.doc.layout().add_line((0,0),(10,0));r=self.inspect()
        self.assertIn('paper_views_not_associated_with_model',r['issues'])
        self.assertTrue(any('nonuniform_block_transform' in e['flags'] for e in r['entities']))

    def test_ai_receives_evidence_summary_without_file_or_cad_execution_tools(self):
        self.space.add_line((0,0),(5,2));self.doc.saveas(self.path)
        r=call_readonly_tool('inspect_selected_dxf_evidence',{},selected_drawing=str(self.path))
        self.assertEqual(r['open_entity_count'],1);self.assertFalse(r['native_write_allowed'])
        self.assertNotIn('entities',r)
        with self.assertRaises(ValueError):call_readonly_tool('inspect_selected_dxf_evidence',{'path':'other.dxf'},selected_drawing=str(self.path))
