"""Read-only style and exact arrow associations, never whole-part suppression."""
from pathlib import Path
import tempfile
import unittest

import ezdxf
from drawing_understanding import inspect_drawing
from drawing_callouts import associate_mark_callouts


class DrawingCalloutTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'焊接线.dxf'
        self.doc=ezdxf.new()
        self.doc.units=4
        self.space=self.doc.modelspace()

    def inspect(self):
        self.doc.saveas(self.path)
        before=self.path.read_bytes()
        result=inspect_drawing(self.path)
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse(result['native_write_allowed'])
        self.assertFalse(result['callout_analysis']['confirmed'])
        return result

    def note(self, space=None, text='打码焊接线，不用折弯', tip=(5,0), reference=True):
        space=space if space is not None else self.space
        note=space.add_mtext(text,dxfattribs={'insert':(40,30),'char_height':3})
        leader=space.add_leader([tip,(10,20),(40,30)])
        if reference:
            leader.dxf.annotation_handle=note.dxf.handle
        return note,leader

    def entries(self,result):
        return result['callout_analysis']['entries']

    def test_true_color_precedes_aci_and_layer_true_color_is_preserved(self):
        self.doc.layers.new('红色',dxfattribs={'color':5,'true_color':0xFF0000})
        a=self.space.add_line((0,0),(10,0),dxfattribs={'layer':'红色'})
        b=self.space.add_line((0,10),(10,10),dxfattribs={'color':1,'true_color':0x0000FF})
        result=self.inspect()
        by_handle={r['source_handle']:r for r in result['entities']}
        self.assertEqual(by_handle[a.dxf.handle]['effective_rgb'],[255,0,0])
        self.assertEqual(by_handle[b.dxf.handle]['effective_rgb'],[0,0,255])
        roles={r['entity_id']:r for r in result['region_analysis']['roles']}
        self.assertIn('manufacturing_mark',{c['role'] for c in roles[by_handle[a.dxf.handle]['id']]['candidates']})
        self.assertNotIn('bend',{c['role'] for c in roles[by_handle[a.dxf.handle]['id']]['candidates']})

    def test_nested_byblock_and_layer_zero_inherit_insert_style(self):
        inner=self.doc.blocks.new('内块')
        inner.add_line((0,0),(10,0),dxfattribs={'color':0})
        outer=self.doc.blocks.new('外块')
        outer.add_blockref('内块',(0,0),dxfattribs={'color':0})
        self.doc.layers.new('红层',dxfattribs={'color':1})
        self.space.add_blockref('外块',(0,0),dxfattribs={'layer':'红层'})
        line=next(r for r in self.inspect()['entities'] if r['type']=='LINE')
        self.assertEqual(line['effective_rgb'],[255,0,0])
        self.assertEqual(line['effective_layer'],'红层')

    def test_unresolved_top_level_byblock_is_not_assumed_red(self):
        self.space.add_line((0,0),(10,0),dxfattribs={'color':0})
        row=self.inspect()['entities'][0]
        self.assertIsNone(row['effective_rgb'])
        self.assertEqual(row['color_source'],'BYBLOCK_unresolved')

    def test_reference_and_arrow_identify_only_one_line_and_flag_bend_conflict(self):
        first=self.space.add_line((0,0),(10,0),dxfattribs={'layer':'BEND'})
        second=self.space.add_line((0,10),(10,10),dxfattribs={'layer':'BEND'})
        self.note()
        result=self.inspect()
        entry=self.entries(result)[0]
        self.assertEqual(entry['status'],'linked_candidate')
        self.assertEqual(entry['annotation_basis'],'annotation_handle')
        rows={r['source_handle']:r for r in result['entities']}
        self.assertEqual(entry['targets'][0]['entity_id'],rows[first.dxf.handle]['id'])
        roles={r['entity_id']:r for r in result['region_analysis']['roles']}
        self.assertIn('role_conflict',roles[rows[first.dxf.handle]['id']]['pending'])
        self.assertNotIn('non_bend_callout_evidence_requires_review',roles[rows[second.dxf.handle]['id']]['pending'])
        affected=next(f for f in result['proposed_plan']['features'] if rows[first.dxf.handle]['id'] in f['sources'])
        self.assertIn('non_bend_callout_evidence_requires_review',affected['pending_reasons'])
        self.assertEqual(affected['status'],'pending_confirmation')

    def test_missing_handle_uses_unique_annotation_endpoint_candidate(self):
        self.space.add_line((0,0),(10,0))
        self.note(reference=False)
        entry=self.entries(self.inspect())[0]
        self.assertEqual(entry['status'],'linked_candidate')
        self.assertEqual(entry['annotation_basis'],'annotation_endpoint_proximity')

    def test_wrong_explicit_handle_does_not_fall_back_to_nearby_text(self):
        self.space.add_line((0,0),(10,0))
        _,leader=self.note()
        leader.dxf.annotation_handle='ABCD'
        entries=self.entries(self.inspect())
        self.assertFalse(any(e['status']=='linked_candidate' for e in entries))
        self.assertTrue(all(e['leader_id'] is None for e in entries))

    def test_multiple_notes_near_endpoint_stay_ambiguous(self):
        self.space.add_line((0,0),(10,0))
        self.note(reference=False)
        self.space.add_mtext('焊接线，不折弯',dxfattribs={'insert':(41,30),'char_height':3})
        entry=self.entries(self.inspect())[0]
        self.assertEqual(entry['status'],'unresolved')
        self.assertIn('annotation_ambiguous',entry['pending'])
        self.assertEqual(entry['targets'],[])

    def test_arrow_at_intersection_is_ambiguous_and_marks_neither_line(self):
        self.space.add_line((0,0),(10,0))
        self.space.add_line((5,-5),(5,5))
        self.note()
        result=self.inspect()
        entry=self.entries(result)[0]
        self.assertEqual(entry['target_count'],2)
        self.assertEqual(entry['status'],'ambiguous')
        self.assertFalse(any(c['basis']=='leader_annotation' for r in result['region_analysis']['roles'] for c in r['candidates']))

    def test_plain_note_without_leader_does_not_suppress_entire_part(self):
        self.space.add_lwpolyline([(0,0),(60,0),(60,30),(0,30)],close=True)
        self.space.add_line((30,0),(30,30),dxfattribs={'color':1})
        self.space.add_text('打码焊接线，不用折弯',dxfattribs={'insert':(40,40)})
        result=self.inspect()
        self.assertEqual(self.entries(result)[0]['targets'],[])
        self.assertEqual(self.entries(result)[0]['status'],'unresolved')

    def test_two_block_instances_keep_reference_and_target_identity(self):
        block=self.doc.blocks.new('标记试件')
        block.add_line((0,0),(10,0))
        self.note(block)
        self.space.add_blockref('标记试件',(0,0))
        self.space.add_blockref('标记试件',(100,0))
        entries=self.entries(self.inspect())
        self.assertEqual(len(entries),2)
        self.assertTrue(all(e['status']=='linked_candidate' for e in entries))
        self.assertEqual(len({e['targets'][0]['entity_id'] for e in entries}),2)

    def test_cross_layout_line_cannot_be_the_arrow_target(self):
        self.doc.layout().add_line((0,0),(10,0))
        self.note()
        self.assertEqual(self.entries(self.inspect())[0]['target_count'],0)

    def test_hidden_insert_is_retained_but_excluded_from_callout_association(self):
        block=self.doc.blocks.new('隐藏试件')
        block.add_line((0,0),(10,0))
        self.note(block)
        self.space.add_blockref('隐藏试件',(0,0),dxfattribs={'invisible':1})
        result=self.inspect()
        self.assertTrue(all(not r['style_visible'] for r in result['entities']))
        self.assertEqual(result['callout_analysis']['note_count'],0)

    def test_spline_leader_or_disabled_arrow_cannot_claim_direction(self):
        self.space.add_line((0,0),(10,0))
        _,leader=self.note()
        leader.dxf.path_type=1
        self.assertEqual(self.entries(self.inspect())[0]['status'],'unresolved')
        leader.dxf.path_type=0
        leader.dxf.has_arrowhead=0
        self.assertEqual(self.entries(self.inspect())[0]['status'],'unresolved')

    def test_unknown_units_and_exhausted_budget_never_produce_unique_match(self):
        self.space.add_line((0,0),(10,0))
        self.space.add_line((0,10),(10,10))
        self.note()
        result=self.inspect()
        bounded=associate_mark_callouts(result['entities'],units_confirmed=True,max_comparisons=1)
        self.assertEqual(bounded['entries'][0]['status'],'unresolved')
        self.assertIn('callout_comparison_budget_exceeded',bounded['entries'][0]['pending'])
        self.doc.units=0
        self.assertEqual(self.entries(self.inspect())[0]['status'],'unresolved')

    def test_arc_span_and_polyline_segment_index_are_preserved(self):
        self.space.add_arc((0,0),5,0,90)
        _,leader=self.note(tip=(-5,0))
        self.assertEqual(self.entries(self.inspect())[0]['target_count'],0)
        leader.set_vertices([(0,5),(10,20),(40,30)])
        self.assertEqual(self.entries(self.inspect())[0]['status'],'linked_candidate')
        self.space.delete_entity(next(iter(self.space.query('ARC'))))
        self.space.add_lwpolyline([(0,5),(10,5),(10,10)])
        leader.set_vertices([(5,5),(10,20),(40,30)])
        target=self.entries(self.inspect())[0]['targets'][0]
        self.assertEqual(target['segment_index'],0)

    def test_negated_weld_note_is_not_promoted_to_non_bend_mark(self):
        self.space.add_line((0,0),(10,0))
        self.note(text='不是焊接线，不用折弯')
        entry=self.entries(self.inspect())[0]
        self.assertEqual(entry['intent'],'ambiguous_mark_note')
        self.assertEqual(entry['status'],'unresolved')

    def test_ui_and_ai_show_same_review_only_association(self):
        from ai_assistant.tools import call_readonly_tool
        from dxf_overview import inspect_dxf,format_overview
        self.space.add_line((0,0),(10,0))
        self.note()
        self.inspect()
        tool=call_readonly_tool('inspect_selected_dxf_evidence',{},selected_drawing=self.path)
        self.assertEqual(tool['callout_summary']['status_counts']['linked_candidate'],1)
        self.assertEqual(tool['callout_candidates'][0]['target_count'],1)
        self.assertFalse(tool['callout_candidates'][0]['confirmed'])
        self.assertNotIn('entities',tool)
        text=format_overview(inspect_dxf(self.path))
        self.assertIn('引线关联候选 1 组',text)
        self.assertIn('红色仅是制造标记提示',text)


if __name__=='__main__':
    unittest.main()
