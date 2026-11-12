from dataclasses import replace
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from cad_analyzer import analyze_dxf
from drawing_understanding import inspect_drawing
from drawing_notes import line_instruction_intent
from batch_export import discover_sheet_parts,part_bend_indices,export_all_sheet_parts
from sheet_metal_pipeline import build_plan
from line_role_review import make_line_role_review
from export_dialog import list_part_rows


class SheetLinePolicyTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'注记优先.dxf'
        self.doc=ezdxf.new();self.doc.units=4;self.s=self.doc.modelspace()
        self.doc.layers.new('BEND',dxfattribs={'color':1})
        self.s.add_lwpolyline([(0,0),(60,0),(60,40),(0,40)],close=True)
        for x in (20,40):self.s.add_line((x,0),(x,40),dxfattribs={'layer':'BEND'})

    def analysis(self,text='焊接线'):
        if text:self.s.add_text(text,dxfattribs={'insert':(80,50),'height':3})
        self.doc.saveas(self.source)
        return analyze_dxf(self.source)

    def test_explicit_weld_reverse_and_conflicting_text_have_distinct_intents(self):
        self.assertEqual(line_instruction_intent('焊接线'),'non_bend_mark')
        self.assertEqual(line_instruction_intent('此处点焊'),'weld_instruction')
        self.assertEqual(line_instruction_intent('此线反刀折弯'),'reverse_bend')
        self.assertEqual(line_instruction_intent('反刀焊接线'),'ambiguous_mark_note')
        self.assertEqual(line_instruction_intent('非反刀'),'ambiguous_mark_note')

    def test_single_batch_and_p0_preserve_lines_and_require_same_scope_review(self):
        analysis=self.analysis()
        with self.assertRaisesRegex(ValueError,'特殊注记'):part_bend_indices(analysis,0)
        job=discover_sheet_parts(analysis)[0]
        self.assertEqual(job.bend_indices,(0,1));self.assertTrue(job.line_role_pending)
        plan=build_plan(analysis,profile_index=0,thickness_mm=2,radius_mm=1,angle_degrees=90,k_factor=.31,flip_direction=False,bends_confirmed=True)
        self.assertIn('special_line_text_requires_scope_review',plan['pending'])
        row=list_part_rows([job])[0];self.assertFalse(row.default_checked);self.assertIn('待核对',row.size_text)

    def test_reviewed_one_mark_line_gives_same_remaining_bend_everywhere(self):
        analysis=self.analysis();review=make_line_role_review(analysis,0,{0:'mark',1:'bend'},confirmed=True,confirmed_by='SYNTHETIC')
        self.assertEqual(part_bend_indices(analysis,0,line_role_review=review),(1,))
        job=discover_sheet_parts(analysis,line_role_reviews={0:review})[0]
        self.assertEqual(job.bend_indices,(1,));self.assertFalse(job.line_role_pending)
        plan=build_plan(analysis,profile_index=0,thickness_mm=2,radius_mm=1,angle_degrees=90,k_factor=.31,flip_direction=False,line_role_review=review)
        self.assertEqual(plan['bend_indices'],[1]);self.assertEqual(plan['status'],'ready_for_windows')

    def test_pending_batch_and_forged_custom_job_cannot_call_native_generator(self):
        analysis=self.analysis();job=discover_sheet_parts(analysis)[0]
        forged=replace(job,line_role_pending=(),bend_indices=())
        for jobs in (None,[forged]):
            with patch('batch_export.generate_sheet_metal_with_relief_retries') as native:
                result=export_all_sheet_parts(analysis,thickness_mm=2,radius_mm=1,output_dir=self.root/('custom' if jobs else 'batch'),jobs=jobs)
            native.assert_not_called();self.assertFalse(result[0].ok)
            self.assertIn('待核对',result[0].error)

    def test_reverse_label_is_bound_to_line_and_never_silently_uses_normal_direction(self):
        analysis=self.analysis('反刀折弯')
        note=self.s.add_mtext('反刀折弯',dxfattribs={'insert':(80,60),'char_height':3})
        leader=self.s.add_leader([(20,20),(70,50),(80,60)]);leader.dxf.annotation_handle=note.dxf.handle
        self.doc.saveas(self.source);evidence=inspect_drawing(self.source)
        self.assertTrue(any(e['intent']=='reverse_bend' and e['status']=='linked_candidate' for e in evidence['callout_analysis']['entries']))
        analysis=analyze_dxf(self.source)
        review=make_line_role_review(analysis,0,{0:'reverse_bend',1:'bend'},confirmed=True,confirmed_by='SYNTHETIC')
        plan=build_plan(analysis,profile_index=0,thickness_mm=2,radius_mm=1,angle_degrees=90,k_factor=.31,flip_direction=False,line_role_review=review)
        self.assertIn('reverse_bend_reference_requires_native_validation',plan['pending'])
        with self.assertRaises(ValueError):part_bend_indices(analysis,0,line_role_review=review)

    def test_regular_no_note_part_keeps_existing_single_and_batch_bends(self):
        analysis=self.analysis('')
        self.assertEqual(part_bend_indices(analysis,0),(0,1))
        self.assertFalse(discover_sheet_parts(analysis)[0].line_role_pending)
