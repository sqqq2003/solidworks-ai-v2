"""Operator frame review never chooses a frame by fitting holes."""
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from test_sheet_hole_compare import draw
from test_sheet_export_frame import asymmetric
from sheet_direction_review import preview_frame_review,confirm_frame_review,save_frame_review


class SheetFrameReviewTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name);self.source=self.folder/'source.dxf';self.cutting=self.folder/'cutting.dxf'
        draw(self.source);draw(self.cutting,mirror=True)

    def preview(self,axis='-xy',**kwargs):
        return preview_frame_review(self.source,self.cutting,1,axis_map=axis,**kwargs)

    def confirm(self,preview):
        return confirm_frame_review(preview,confirmed_by='test operator',evidence_note='independent setup datum: source left edge corresponds to export right edge')

    def test_symmetric_outer_requires_explicit_direction_and_keeps_native_unverified(self):
        with self.assertRaises(ValueError):self.preview(None)
        report=self.preview()
        self.assertGreater(len(report['candidate_axis_maps']),1)
        self.assertFalse(report['confirmed']);self.assertTrue(report['geometry_matches_declared_frame'])
        self.assertFalse(report['native_api_transform_verified']);self.assertFalse(report['production_approved'])
        self.assertEqual(len(report['hole_rows']),3)
        for row in report['hole_rows']:
            self.assertEqual(row['status'],'matched');self.assertEqual(row['deviation']['center_dx_mm'],0)
        self.assertEqual([row['expected_mm'] for row in report['dimensions']],[80,40])
        self.assertTrue(all(row['within_tolerance'] for row in report['dimensions']))

    def test_wrong_declared_direction_does_not_get_replaced_by_matching_one(self):
        report=self.preview('xy')
        self.assertEqual(report['request']['axis_map'],'xy')
        self.assertFalse(report['geometry_matches_declared_frame'])
        self.assertTrue(report['unmatched_actual'])
        for row in report['hole_rows']:
            if row['status']=='unmatched':
                self.assertIsNone(row['actual']);self.assertIsNone(row['deviation'])
        record=self.confirm(report)
        self.assertTrue(record['confirmed']);self.assertIn('mismatch',record['status'])
        self.assertFalse(record['production_approved'])

    def test_explicit_evidence_and_operator_required(self):
        preview=self.preview()
        for who,note in (('', 'datum'),('name',''),('name',' '*5)):
            with self.subTest(who=who,note=note),self.assertRaises(ValueError):
                confirm_frame_review(preview,confirmed_by=who,evidence_note=note)

    def test_changed_input_rejects_confirmation_and_save(self):
        preview=self.preview();record=self.confirm(preview)
        self.cutting.write_bytes(self.cutting.read_bytes()+b'\n')
        with self.assertRaises(ValueError):self.confirm(preview)
        destination=self.folder/'record.json'
        with self.assertRaises(ValueError):save_frame_review(record,destination)
        self.assertFalse(destination.exists())

    def test_tampered_preview_or_record_cannot_be_confirmed_or_saved(self):
        preview=self.preview()
        for key,value in (('production_approved',True),('candidate_axis_maps',['xy']),('geometry_matches_declared_frame',False)):
            changed=copy.deepcopy(preview);changed[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):self.confirm(changed)
        record=self.confirm(preview);record['production_approved']=True
        with self.assertRaises(ValueError):save_frame_review(record,self.folder/'record.json')

    def test_backend_code_change_invalidates_preview(self):
        from sheet_direction_review import _code_hashes
        preview=self.preview();changed=_code_hashes();changed['sheet_hole_compare.py']='0'*64
        with patch('sheet_direction_review._code_hashes',return_value=changed),self.assertRaises(ValueError):self.confirm(preview)

    def test_json_roundtrip_saves_new_file_without_changing_inputs(self):
        before=(self.source.read_bytes(),self.cutting.read_bytes())
        preview=json.loads(json.dumps(self.preview()))
        record=json.loads(json.dumps(self.confirm(preview)))
        destination=self.folder/'record.json'
        self.assertEqual(save_frame_review(record,destination),destination)
        self.assertEqual(json.loads(destination.read_text(encoding='utf-8')),record)
        with self.assertRaises(FileExistsError):save_frame_review(record,destination)
        self.assertEqual(before,(self.source.read_bytes(),self.cutting.read_bytes()))

    def test_unrelated_axis_rejected_by_asymmetric_outer(self):
        asymmetric(self.source);asymmetric(self.cutting,mirror=True)
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index
        analysis=analyze_cad_file(self.source)
        profile=next(i+1 for i in range(len(analysis.profiles)) if outermost_containing_profile_index(analysis.profiles,i)==i)
        with self.assertRaises(ValueError):preview_frame_review(self.source,self.cutting,profile,axis_map='xy')
        self.assertTrue(preview_frame_review(self.source,self.cutting,profile,axis_map='-xy')['geometry_matches_declared_frame'])

    def test_same_file_and_hardlink_refused(self):
        with self.assertRaises(ValueError):preview_frame_review(self.source,self.source,1,axis_map='xy')
        link=self.folder/'hardlink.dxf'
        try:os.link(self.source,link)
        except OSError:self.skipTest('hardlinks unavailable')
        with self.assertRaises(ValueError):preview_frame_review(self.source,link,1,axis_map='xy')

    def test_missing_and_wrong_size_holes_are_unmatched_not_guessed(self):
        for kwargs in ({'missing':True},{'diameter_error':.3},{'position_error':1}):
            with self.subTest(kwargs=kwargs):
                draw(self.cutting,mirror=True,**kwargs)
                preview=self.preview();self.assertFalse(preview['geometry_matches_declared_frame'])
                self.assertTrue(any(row['status']=='unmatched' for row in preview['hole_rows']))


if __name__=='__main__':unittest.main()
