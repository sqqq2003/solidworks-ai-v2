"""Region/role evidence on synthetic DXF; no native CAD or customer originals."""
import tempfile
from pathlib import Path
import unittest

import ezdxf
from drawing_understanding import inspect_drawing, summary
from dxf_overview import inspect_dxf, format_overview


class DrawingRegionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name)/'分区试件.dxf'
        self.doc = ezdxf.new()
        self.doc.units = 4
        self.space = self.doc.modelspace()

    def rectangle(self, x=0, y=0, width=60, height=30):
        return self.space.add_lwpolyline([(x,y), (x+width,y), (x+width,y+height), (x,y+height)], close=True)

    def inspect(self):
        self.doc.saveas(self.path)
        before = self.path.read_bytes()
        result = inspect_drawing(self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(result['native_write_allowed'])
        self.assertFalse(result['region_analysis']['confirmed'])
        return result

    def test_legacy_large_headers_supply_separate_pending_thicknesses(self):
        self.rectangle()
        self.rectangle(100)
        for x,value in ((20,'2mm'), (120,'4mm')):
            self.space.add_text(value, dxfattribs={'insert': (x,50), 'height': 8})
        self.space.add_text('普通说明', dxfattribs={'insert': (0,-20), 'height': 2})
        result = self.inspect()
        regions = sorted(result['region_analysis']['regions'], key=lambda r:r['bounds'][0])
        self.assertEqual([r['parameters'][0]['value'] for r in regions], [2,4])
        for region in regions:
            parameter = region['parameters'][0]
            self.assertTrue(parameter['sources'])
            self.assertEqual(parameter['unit'], 'mm')
            self.assertEqual(parameter['range'], [.3,12])
            self.assertFalse(parameter['confirmed'])

    def test_local_conflicting_thickness_is_retained_and_visible(self):
        self.rectangle()
        self.space.add_text('板厚2', dxfattribs={'insert': (10,10), 'height': 2})
        self.space.add_text('板厚4', dxfattribs={'insert': (30,10), 'height': 2})
        result = self.inspect()
        region = result['region_analysis']['regions'][0]
        self.assertEqual({p['value'] for p in region['parameters']}, {2,4})
        self.assertIn('conflicting_thickness_sources', region['pending'])
        self.assertEqual(summary(result)['region_summary']['thickness_conflict_count'], 1)

    def test_small_bare_number_is_not_promoted_to_thickness(self):
        self.rectangle()
        self.space.add_text('4', dxfattribs={'insert': (20,40), 'height': 2})
        self.space.add_text('板厚25', dxfattribs={'insert': (20,10), 'height': 2})
        region = self.inspect()['region_analysis']['regions'][0]
        self.assertEqual(region['parameters'], [])

    def test_explicit_other_units_are_not_silently_labelled_millimetres(self):
        self.rectangle()
        text=self.space.add_text('板厚2cm', dxfattribs={'insert':(20,40),'height':8})
        for unit in ('cm','米','英寸','in','inch','″'):
            text.dxf.text='板厚2'+unit
            region=self.inspect()['region_analysis']['regions'][0]
            self.assertEqual(region['parameters'], [])
            self.assertIn('thickness_unit_unconfirmed',region['pending'])
            self.assertTrue(region['rejected_parameter_sources'])
        text.dxf.text='板厚2mm'
        self.assertEqual(self.inspect()['region_analysis']['regions'][0]['parameters'][0]['value'],2)

    def test_unknown_units_do_not_drive_text_thresholds_or_view_matching(self):
        self.doc.units = 0
        self.rectangle()
        self.rectangle(y=60)
        self.space.add_text('板厚2', dxfattribs={'insert': (20,40), 'height': 8})
        result = self.inspect()
        self.assertEqual(result['region_analysis']['regions'], [])
        self.assertEqual(result['region_analysis']['view_links'], [])

    def test_projected_span_links_are_candidates_and_do_not_merge_parts(self):
        self.rectangle()
        self.rectangle(y=60, height=15)
        result = self.inspect()['region_analysis']
        self.assertEqual(result['region_count'], 2)
        self.assertEqual(len(result['view_links']), 1)
        link = result['view_links'][0]
        self.assertEqual(link['aligned_axis'], 'x')
        self.assertIn('same_part_identity', link['pending'])
        self.assertIn('projection_convention', link['pending'])
        self.assertFalse(link['confirmed'])

    def test_misaligned_views_do_not_get_equal_span_link(self):
        self.rectangle()
        self.rectangle(x=10,y=60)
        self.assertEqual(self.inspect()['region_analysis']['view_links'], [])

    def test_nested_contours_remain_visible_instead_of_becoming_extra_parts(self):
        self.rectangle()
        self.rectangle(10,10,20,10)
        result = self.inspect()['region_analysis']
        self.assertEqual(result['region_count'], 2)
        outer = next(r for r in result['regions'] if r['bounds'][0] == 0)
        self.assertEqual(len(outer['nested_region_candidates']), 1)
        self.assertIn('outline_vs_hole_or_frame', outer['pending'])

    def test_weld_bend_conflict_never_grants_bend_execution(self):
        self.rectangle()
        line = self.space.add_line((30,0),(30,30), dxfattribs={'layer':'WELD_BEND'})
        result = self.inspect()
        row = next(r for r in result['entities'] if r['source_handle'] == line.dxf.handle)
        role = next(r for r in result['region_analysis']['roles'] if r['entity_id'] == row['id'])
        self.assertTrue({'weld_mark','bend'} <= {c['role'] for c in role['candidates']})
        self.assertIn('role_conflict', role['pending'])
        self.assertFalse(role['confirmed'])
        self.assertTrue(all(f['status']=='pending_confirmation' for f in result['proposed_tree']['features']))

    def test_overview_locates_unbound_weld_note_in_its_layout(self):
        self.rectangle()
        layout = self.doc.layouts.new('SW_Model_1')
        note = layout.add_mtext('打码焊接线，不用折弯', dxfattribs={'insert': (80, 12)})
        self.doc.saveas(self.path)
        parsed = inspect_dxf(self.path)
        self.assertEqual(parsed['unresolved_process_note_count'], 1)
        record, = parsed['unresolved_process_notes']
        self.assertEqual(record['layout'], 'SW_Model_1')
        self.assertEqual(record['handle'], note.dxf.handle)
        self.assertIn('打码焊接线，不用折弯', format_overview(parsed))
        self.assertFalse(parsed['production_approved'])

    def test_open_line_without_style_is_not_a_confirmed_bend(self):
        line = self.space.add_line((0,0),(10,0))
        result = self.inspect()
        role = result['region_analysis']['roles'][0]
        self.assertNotIn('bend', {c['role'] for c in role['candidates']})
        self.assertFalse(role['confirmed'])

    def test_paper_geometry_never_joins_model_region(self):
        self.rectangle()
        paper = self.doc.layout().add_line((0,0),(10,0))
        result = self.inspect()
        row = next(r for r in result['entities'] if r['source_handle'] == paper.dxf.handle)
        self.assertNotIn(row['id'], result['region_analysis']['regions'][0]['entity_candidates'])

    def test_sw_model_layout_is_partitioned_without_cross_layout_view_links(self):
        self.rectangle()
        layout = self.doc.layouts.new('SW_Model_1')
        layout.add_lwpolyline([(0,60),(60,60),(60,90),(0,90)], close=True)
        layout.add_text('板厚4', dxfattribs={'insert':(20,100),'height':8})
        result = self.inspect()
        regions = result['region_analysis']['regions']
        self.assertEqual({r['layout'] for r in regions}, {'Model','SW_Model_1'})
        self.assertEqual(len({r['id'] for r in regions}), 2)
        self.assertEqual(result['region_analysis']['view_links'], [])
        model = next(r for r in regions if r['layout']=='Model')
        paper = next(r for r in regions if r['layout']=='SW_Model_1')
        self.assertEqual(model['parameters'], [])
        self.assertEqual(paper['parameters'][0]['value'], 4)
        self.assertIn('layout_scale_and_view_mapping_unconfirmed', paper['pending'])
        self.assertFalse(any(s['model_scale_confirmed'] for s in result['layout_scopes']))

    def test_ai_region_details_are_bounded_and_remain_review_only(self):
        from ai_assistant.tools import call_readonly_tool
        for i in range(25):
            self.rectangle(x=i*100)
        self.inspect()
        result = call_readonly_tool('inspect_selected_dxf_evidence',{},selected_drawing=self.path)
        self.assertEqual(result['region_summary']['region_count'],25)
        self.assertEqual(len(result['region_candidates']),20)
        self.assertFalse(any(r['confirmed'] for r in result['region_candidates']))
        self.assertNotIn('entities',result)

    def test_overview_shows_review_status_and_conflicts_in_user_language(self):
        self.rectangle()
        self.inspect()
        text = format_overview(inspect_dxf(self.path))
        self.assertIn('轮廓区域候选 1 个', text)
        self.assertIn('板件或钣金', text)
        self.assertIn('未经确认不作为生产参数', text)


if __name__ == '__main__':
    unittest.main()
