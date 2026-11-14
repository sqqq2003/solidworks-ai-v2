import hashlib,json,os,time
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from line_role_review import read_line_role_snapshot,save_line_role_record,load_line_role_review
from project_workbench import build_command,confirm_job


def fixture(folder):
    path=folder/'line-review.dxf';doc=ezdxf.new();doc.units=4;s=doc.modelspace()
    doc.layers.new('BEND',dxfattribs={'color':1})
    s.add_lwpolyline([(0,0),(60,0),(60,40),(0,40)],close=True)
    for x in (20,40):s.add_line((x,0),(x,40),dxfattribs={'layer':'BEND'})
    doc.saveas(path);return path


class LineRoleDesktopContracts(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.source=fixture(self.root);self.analysis,self.snapshot=read_line_role_snapshot(self.source,0)

    def saved(self,confirmed=True,roles=None):
        path=self.root/'review.json'
        save_line_role_record(self.analysis,self.snapshot,roles or {0:'mark',1:'bend'},path,confirmed=confirmed,confirmed_by='synthetic-operator' if confirmed else '')
        return path

    def job(self,path):
        exe=self.root/'SLDWORKS.exe';exe.write_bytes(b'fake, never executed')
        return confirm_job({'kind':'sheet','action':'generate','source':str(self.source),'profile':1,'thickness':2,'radius':1,'angle':90,'k_factor':.31,
            'output':str(self.root/'part.SLDPRT'),'sw_exe':str(exe),'line_role_review':str(path),'line_role_review_file_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})

    def test_draft_does_not_grant_native_permission_and_cannot_be_enqueued(self):
        path=self.saved(False);record=load_line_role_review(path)
        self.assertFalse(record['confirmed']);self.assertFalse(record['native_write_allowed'])
        with self.assertRaises(ValueError):build_command(self.job(path))

    def test_file_hash_is_bound_into_child_command_and_changes_are_rejected(self):
        path=self.saved();job=self.job(path);command=build_command(job)
        self.assertEqual(command[command.index('--line-role-review-sha256')+1],job['line_role_review_file_sha256'])
        path.write_bytes(path.read_bytes()+b' ')
        with self.assertRaises(ValueError):build_command(job)

    def test_reverse_bend_record_is_preserved_but_native_queue_is_blocked(self):
        path=self.saved(roles={0:'reverse_bend',1:'bend'})
        with self.assertRaisesRegex(ValueError,'反刀'):build_command(self.job(path))

    def test_stale_source_prevents_even_draft_save_and_existing_records_are_preserved(self):
        path=self.saved(False);before=path.read_bytes()
        with self.assertRaises(FileExistsError):save_line_role_record(self.analysis,self.snapshot,{0:'mark',1:'bend'},path)
        self.assertEqual(path.read_bytes(),before)
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        with self.assertRaises(ValueError):save_line_role_record(self.analysis,self.snapshot,{0:'mark',1:'bend'},self.root/'stale.json')
        self.assertFalse((self.root/'stale.json').exists())

    def test_changed_review_is_rejected_before_any_solidworks_launch(self):
        import sw_tool_cli
        path=self.saved();sha=hashlib.sha256(path.read_bytes()).hexdigest();path.write_bytes(path.read_bytes()+b' ')
        args=['--mode','sheet','--input',str(self.source),'--line-role-review',str(path),'--line-role-review-sha256',sha]
        with patch('sw_owned_launch.owned_solidworks') as launch,patch('sw_tool_cli.emit'):
            self.assertEqual(sw_tool_cli.main(args),2)
        launch.assert_not_called()


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class LineRoleFormTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from ui.line_roles import LineRoleWindow
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.folder=Path(self.temp.name)
        self.source=fixture(self.folder);self.root=tk.Tk();self.addCleanup(self.destroy_root);self.applied=[]
        self.form=LineRoleWindow(self.root,lambda data:self.applied.append(data),source=str(self.source),record_dir=self.folder/'records');self.addCleanup(self.form.close)

    def destroy_root(self):
        try:self.root.destroy()
        except self.form.tk.TclError:pass

    def load(self):
        self.form.load();deadline=time.monotonic()+5
        while self.form.busy and time.monotonic()<deadline:self.root.update();time.sleep(.02)
        self.root.update();self.assertIsNotNone(self.form.snapshot,self.form.status.get())

    def assign(self,index,label):
        self.form.tree.selection_set(str(index));self.root.update();self.form.role_choice.set(label);self.form.assign()

    def test_load_and_draft_stay_readonly_and_unconfirmed(self):
        with patch('sw_session.require_model_write') as guard:
            self.load();self.assertEqual(set(self.form.roles.values()),{'unreviewed'});self.assertTrue(self.form.save(False))
        guard.assert_not_called();self.assertFalse(self.applied)
        self.assertFalse(load_line_role_review(self.form.saved_path)['confirmed'])
        self.assertGreater(len(self.form.canvas.find_all()),0)

    def test_all_roles_and_identity_are_required_then_apply_remains_nonexecuting(self):
        self.load();self.assertFalse(self.form.save(True))
        self.assign(0,'焊接 / 打码');self.assign(1,'折弯');self.form.identity.set('synthetic-operator');self.form.approved.set(True)
        with patch('sw_session.require_model_write') as guard:self.assertTrue(self.form.save(True))
        guard.assert_not_called();self.assertEqual(len(self.applied),1)
        self.form.role_choice.set('尺寸 / 参考线');self.form.assign()
        self.assertFalse(self.form.approved.get());self.assertIsNone(self.form.saved_path)

    def test_source_change_invalidates_export_without_overwriting_anything(self):
        self.load();self.source.write_bytes(self.source.read_bytes()+b'\n')
        with patch('tkinter.messagebox.showerror'):self.assertFalse(self.form.save(False))
        self.assertFalse(list((self.folder/'records').glob('*.json')))

    def test_applying_review_updates_editor_but_never_confirms_or_queues_cad(self):
        from desktop_ui import Workbench
        view=Workbench(self.root);self.addCleanup(view.close)
        self.load();self.assign(0,'焊接 / 打码');self.assign(1,'折弯');self.form.identity.set('test-user');self.form.approved.set(True)
        self.form.on_apply=view._apply_line_role_review
        self.assertTrue(self.form.save(True));self.assertFalse(view.confirmed.get());self.assertFalse(view.state['jobs'])
        self.assertTrue(view.values['line_role_review'].get())
        view.values['profile'].set('2');self.assertFalse(view.values['line_role_review'].get())

    def test_saved_draft_can_be_restored_without_confirmation_or_cad(self):
        self.load();self.assign(0,'焊接 / 打码');self.assertTrue(self.form.save(False));path=self.form.saved_path
        self.assign(0,'折弯')
        self.assertTrue(self.form.load_record(path));self.assertEqual(self.form.roles[0],'mark')
        self.assertEqual(self.form.roles[1],'unreviewed');self.assertFalse(self.form.approved.get())
        self.assertFalse(self.form.saved_confirmed);self.assertFalse(self.applied)

    def test_existing_valid_confirmation_keeps_original_author_and_needs_explicit_apply(self):
        self.load();self.assign(0,'焊接 / 打码');self.assign(1,'折弯');self.form.identity.set('original-test-operator');self.form.approved.set(True)
        self.assertTrue(self.form.save(True));path=self.form.saved_path;self.applied.clear()
        self.assertTrue(self.form.load_record(path));self.assertFalse(self.applied);self.assertEqual(self.form.identity.get(),'')
        self.assertTrue(self.form.apply_saved());self.assertEqual(self.applied[0]['record']['confirmed_by'],'original-test-operator')
