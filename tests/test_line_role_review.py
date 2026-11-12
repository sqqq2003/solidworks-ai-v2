from contextlib import redirect_stdout
from copy import deepcopy
from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ezdxf
from cad_analyzer import analyze_dxf
from line_role_review import make_line_role_review,resolve_line_role_review,load_line_role_review
from sheet_metal_pipeline import build_plan,run_plan,MockSheetMetalPort
from sheet_metal_windows import WindowsSheetMetalPort
from solidworks_generator import GenerationResult


class LineReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.source=self.root/'逐线审核.dxf'
        doc=ezdxf.new();doc.units=4;space=doc.modelspace()
        doc.layers.new('BEND',dxfattribs={'color':1})
        space.add_lwpolyline([(0,0),(60,0),(60,40),(0,40)],close=True)
        for x in (20,40):space.add_line((x,0),(x,40),dxfattribs={'layer':'BEND','color':1})
        doc.saveas(self.source);self.analysis=analyze_dxf(self.source)
        self.assertEqual(len(self.analysis.bend_lines),2)

    def review(self,confirmed=True):
        return make_line_role_review(self.analysis,0,{0:'mark',1:'bend'},confirmed=confirmed,confirmed_by='synthetic-test-operator' if confirmed else '')

    def plan(self,review):
        return build_plan(self.analysis,profile_index=0,thickness_mm=2,radius_mm=1,
                          angle_degrees=90,k_factor=.31,flip_direction=False,line_role_review=review)

    def test_draft_never_honors_mark_exclusion_or_runs_port(self):
        plan=self.plan(self.review(False))
        self.assertEqual(plan['bend_indices'],[0,1])
        self.assertEqual(plan['excluded_non_bend_indices'],[])
        self.assertIn('line_role_review',plan['pending'])
        port=MockSheetMetalPort()
        with patch.object(port,'generate') as generate:
            result=run_plan(self.analysis,plan,self.root/'not-created',port)
        generate.assert_not_called();self.assertEqual(result['status'],'pending')
        self.assertFalse((self.root/'not-created').exists())

    def test_confirmed_roles_preserve_other_bend_and_reach_native_adapter_exactly(self):
        plan=self.plan(self.review())
        self.assertEqual(plan['status'],'ready_for_windows')
        self.assertEqual(plan['bend_indices'],[1]);self.assertEqual(plan['excluded_non_bend_indices'],[0])
        output=self.root/'simulated-part.SLDPRT'
        fake=GenerationResult(output,0,1,0,(0,0,0,60,40,2),(0,0,0,60,40,2))
        port=WindowsSheetMetalPort()
        with patch.object(port,'guard'),patch('solidworks_generator.generate_sheet_metal_with_relief_retries',return_value=fake) as generate:
            port.generate(self.analysis,plan,output)
        self.assertEqual(generate.call_args.args[2],[1])
        self.assertFalse(output.exists())

    def test_missing_roles_duplicates_unreviewed_and_unknown_roles_are_rejected(self):
        for roles in ({0:'mark'},{0:'mark','00':'bend',1:'bend'},{0:'mark',1:'guess'},{True:'mark',0:'bend'}):
            with self.assertRaises(ValueError):make_line_role_review(self.analysis,0,roles)
        with self.assertRaises(ValueError):make_line_role_review(self.analysis,0,confirmed=True,confirmed_by='test')
        with self.assertRaises(ValueError):make_line_role_review(self.analysis,0,{0:'mark',1:'bend'},confirmed=True)

    def test_changed_source_geometry_code_or_review_invalidates_confirmation(self):
        review=self.review();before=self.source.read_bytes()
        self.source.write_bytes(before+b'\n')
        with self.assertRaises(ValueError):resolve_line_role_review(self.analysis,0,review)
        self.source.write_bytes(before)
        bends=list(self.analysis.bend_lines);bends[0]=replace(bends[0],points=((21,0),(21,40)))
        with self.assertRaises(ValueError):resolve_line_role_review(replace(self.analysis,bend_lines=tuple(bends)),0,review)
        with patch('sheet_metal_pipeline.code_hash',return_value='changed'):
            with self.assertRaises(ValueError):resolve_line_role_review(self.analysis,0,review)
        tampered=deepcopy(review);tampered['lines'][0]['role']='bend'
        with self.assertRaises(ValueError):resolve_line_role_review(self.analysis,0,tampered)

    def test_wrong_profile_extra_lines_and_fake_native_permission_are_refused(self):
        review=self.review()
        for key,value in (('profile_index',1),('native_write_allowed',True),('confirmed',False)):
            tampered=deepcopy(review);tampered[key]=value
            with self.assertRaises(ValueError):resolve_line_role_review(self.analysis,0,tampered)
        tampered=deepcopy(review);tampered['lines'].append(tampered['lines'][0])
        with self.assertRaises(ValueError):resolve_line_role_review(self.analysis,0,tampered)

    def test_all_marks_produce_flat_plan_with_no_manufacturing_bend_defaults(self):
        review=make_line_role_review(self.analysis,0,{0:'mark',1:'annotation'},confirmed=True,confirmed_by='test')
        plan=build_plan(self.analysis,profile_index=0,thickness_mm=2,line_role_review=review)
        self.assertEqual(plan['status'],'ready_for_windows');self.assertEqual(plan['bend_indices'],[])
        self.assertIsNone(plan['bend_allowance'])

    def test_json_roundtrip_and_bounded_loader(self):
        path=self.root/'审核.json';path.write_text(json.dumps(self.review()),encoding='utf-8')
        restored=load_line_role_review(path)
        self.assertEqual(resolve_line_role_review(self.analysis,0,restored)['bend_indices'],(1,))
        path.write_bytes(b' '*(512*1024+1))
        with self.assertRaises(ValueError):load_line_role_review(path)

    def test_pending_live_cli_does_not_start_sta_or_solidworks(self):
        from work import run_sheet_metal
        path=self.root/'draft.json';path.write_text(json.dumps(self.review(False)),encoding='utf-8')
        with patch('sys.argv',['run_sheet_metal.py',str(self.source),'--live','--line-role-review',str(path),'--confirm-bends']), \
                patch('sw_session.run_on_task_sta') as start,redirect_stdout(io.StringIO()):
            result=run_sheet_metal.main()
        self.assertNotEqual(result,0);start.assert_not_called()
