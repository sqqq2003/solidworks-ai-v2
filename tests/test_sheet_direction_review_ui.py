"""Direction-review UI uses fake comparisons; never invokes CAD."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


def preview():
    f={'profile':2,'kind':'circle','center':[10,20],'width_mm':6,'length_mm':6}
    return {'comparison':{'geometry_matches_declared_frame':True,'expected':[f],
                         'actual':[dict(f,profile=3)],'matches':[{'source_profile':2,'cutting_profile':3}]},
            'dimensions':[{'name':'width','expected_mm':80,'actual_mm':80,'deviation_mm':0,'within_tolerance':True}],
            'confirmed':False,'production_approved':False}


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class SheetDirectionReviewUITests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from ui.sheet_direction_review import SheetFrameReviewWindow,CHOICES
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.root=tk.Tk();self.root.withdraw();self.addCleanup(self.root.destroy)
        self.form=SheetFrameReviewWindow(self.root,record_dir=Path(temp.name));self.addCleanup(self.form.close)
        self.form.source.set('source.dxf');self.form.cutting.set('cutting.dxf')
        self.choice=next(iter(CHOICES))

    def load(self):
        self.form.axis.set(self.choice)
        with patch('sheet_direction_review.preview_frame_review',return_value=preview()) as backend:
            self.form.load();deadline=time.monotonic()+4
            while self.form.busy and time.monotonic()<deadline:self.root.update();time.sleep(.01)
            self.root.update()
        self.assertIsNotNone(self.form.preview,self.form.status.get());return backend

    def test_explicit_direction_required_and_nothing_is_preapproved(self):
        with patch('sheet_direction_review.preview_frame_review') as backend:self.form.load()
        backend.assert_not_called();self.assertFalse(self.form.approved.get());self.assertIsNone(self.form.preview)
        self.assertIn('明确选择',self.form.status.get())

    def test_results_show_dimensions_and_holes_without_auto_confirmation(self):
        backend=self.load();backend.assert_called_once()
        self.assertEqual(len(self.form.table.get_children()),2)
        self.assertFalse(self.form.approved.get());self.assertIsNone(self.form.saved_path)
        self.assertEqual(str(self.form.save_button['state']),'disabled')
        self.assertTrue(self.form.canvas.find_all())

    def test_source_or_parameters_invalidate_visible_results(self):
        self.load();self.form.approved.set(True);self.form.scale.set('2')
        self.assertIsNone(self.form.preview);self.assertFalse(self.form.approved.get())
        self.assertEqual(self.form.table.get_children(),());self.assertEqual(self.form.canvas.find_all(),())

    def test_identity_change_requires_confirmation_again(self):
        self.load();self.form.approved.set(True);self.form.identity.set('new reviewer')
        self.assertIsNotNone(self.form.preview);self.assertFalse(self.form.approved.get())
        self.form.approved.set(True);self.form.evidence.set('independent datum')
        self.assertFalse(self.form.approved.get())

    def test_stale_background_result_is_discarded(self):
        version=self.form.version;self.form.busy=True
        self.form.source.set('other.dxf');self.form.events.put((version,preview(),None));self.form.poll()
        self.assertFalse(self.form.busy);self.assertIsNone(self.form.preview)
        self.assertIn('旧结果已丢弃',self.form.status.get())

    def test_explicit_save_uses_backend_revalidation_and_new_record(self):
        self.load();self.form.identity.set('operator');self.form.evidence.set('export X follows marked datum')
        self.assertFalse(self.form.save());self.form.approved.set(True)
        with patch('sheet_direction_review.confirm_frame_review',return_value={'confirmed':True}) as confirm,patch('sheet_direction_review.save_frame_review') as save:
            self.assertTrue(self.form.save())
        confirm.assert_called_once_with(self.form.preview,confirmed_by='operator',evidence_note='export X follows marked datum')
        self.assertEqual(save.call_args.args[1],self.form.saved_path)
        self.assertEqual(self.form.saved_path.parent,self.form.record_dir)

    def test_changed_file_failure_clears_confirmation_and_report(self):
        self.load();self.form.identity.set('operator');self.form.evidence.set('datum');self.form.approved.set(True)
        with patch('sheet_direction_review.confirm_frame_review',side_effect=ValueError('source changed')),patch('sheet_direction_review.save_frame_review') as save:
            self.assertFalse(self.form.save());save.assert_not_called()
        self.assertIsNone(self.form.preview);self.assertFalse(self.form.approved.get());self.assertIsNone(self.form.saved_path)

    def test_closed_window_discards_queued_result(self):
        self.form.close();self.form.events.put((self.form.version,preview(),None));self.form.poll()
        self.assertIsNone(self.form.preview)


if __name__=='__main__':unittest.main()
