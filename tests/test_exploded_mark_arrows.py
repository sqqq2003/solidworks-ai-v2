import tempfile
from pathlib import Path
import unittest
import ezdxf
from drawing_understanding import inspect_drawing
from drawing_callouts import associate_mark_callouts
from drawing_exploded_leaders import derive_leaders


class ExplodedArrowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'炸开箭头.dxf'
        self.doc=ezdxf.new();self.doc.units=4;self.space=self.doc.modelspace()
        self.space.add_line((0,-10),(0,10),dxfattribs={'color':1})
        self.space.add_line((0,0),(3,1))
        self.space.add_line((0,0),(3,-1))
        self.space.add_line((0,0),(10,0))
        self.space.add_line((10,0),(30,10))
        self.note=self.space.add_mtext('打码焊接线，不用折弯',dxfattribs={'insert':(30,10),'char_height':2})

    def inspect(self):
        self.doc.saveas(self.path);before=self.path.read_bytes()
        result=inspect_drawing(self.path)
        self.assertEqual(self.path.read_bytes(),before)
        return result

    def test_open_v_and_unbranched_chain_bind_only_target_not_arrow_itself(self):
        result=self.inspect();entry=result['callout_analysis']['entries'][0]
        self.assertEqual(entry['leader_origin'],'exploded_open_v_candidate')
        self.assertEqual(entry['status'],'linked_candidate')
        self.assertEqual(entry['target_count'],1)
        self.assertEqual(len(entry['leader_sources']),4)
        self.assertNotIn(entry['targets'][0]['entity_id'],entry['leader_sources'])
        self.assertFalse(result['native_write_allowed'])

    def test_branch_and_loop_in_chain_do_not_guess_annotation_endpoint(self):
        extra=self.space.add_line((10,0),(10,20))
        self.assertFalse(any(e['status']=='linked_candidate' for e in self.inspect()['callout_analysis']['entries']))
        self.space.delete_entity(extra)
        self.space.add_line((30,10),(30,-10));self.space.add_line((30,-10),(10,0))
        self.assertFalse(any(e['status']=='linked_candidate' for e in self.inspect()['callout_analysis']['entries']))

    def test_crossing_targets_are_ambiguous_even_when_arrow_is_exploded(self):
        self.space.add_line((-10,-10),(10,10))
        entry=self.inspect()['callout_analysis']['entries'][0]
        self.assertEqual(entry['status'],'ambiguous');self.assertEqual(entry['target_count'],2)

    def test_missing_wing_never_binds(self):
        self.space.delete_entity(list(self.space.query('LINE'))[1])
        self.assertEqual(self.inspect()['callout_analysis']['status_counts'],{'unresolved':1})

    def test_unknown_units_never_bind_even_with_complete_arrow(self):
        self.doc.units=0
        self.assertEqual(self.inspect()['callout_analysis']['status_counts'],{'unresolved':1})

    def test_note_in_another_layout_cannot_bind_to_model_arrow(self):
        self.space.delete_entity(self.note)
        self.doc.layout().add_mtext('打码焊接线，不用折弯',dxfattribs={'insert':(30,10),'char_height':2})
        entries=self.inspect()['callout_analysis']['entries']
        self.assertFalse(any(e['status']=='linked_candidate' for e in entries))

    def test_budget_or_incomplete_inventory_cannot_claim_unique_target(self):
        result=self.inspect();notes=[r for r in result['entities'] if r['type']=='MTEXT']
        proposals,issues=derive_leaders(result['entities'],notes,max_lines=1)
        self.assertEqual(proposals,[]);self.assertIn('exploded_line_budget_exceeded',issues)
        bounded=associate_mark_callouts(result['entities'],units_confirmed=True,inventory_complete=False)
        self.assertFalse(any(e['status']=='linked_candidate' for e in bounded['entries']))
