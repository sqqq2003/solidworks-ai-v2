import hashlib,json,os,time,subprocess,sys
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

    def native_args(self,path):
        return ['--mode','sheet','--input',str(self.source),'--profile','1',
            '--out',str(self.root/'part.SLDPRT'),'--thickness','2','--radius','1','--angle','90',
            '--sw-exe',str(self.root/'SLDWORKS.exe'),'--line-role-review',str(path)]

    def assert_prelaunch_rejected(self,args):
        import sw_tool_cli
        with patch('sw_owned_launch.owned_solidworks') as launch, \
                patch('sw_session.run_on_task_sta',return_value=77) as sta,patch('sw_tool_cli.emit') as emit:
            self.assertEqual(sw_tool_cli.main(args),2)
        launch.assert_not_called();sta.assert_not_called()
        self.assertTrue(any(call.args[0]=='error' and call.kwargs.get('cad_executed') is False for call in emit.call_args_list))

    def test_direct_cli_draft_is_rejected_before_owned_sta(self):
        self.assert_prelaunch_rejected(self.native_args(self.saved(False)))

    def test_direct_cli_reverse_is_rejected_before_owned_sta(self):
        self.assert_prelaunch_rejected(self.native_args(self.saved(roles={0:'reverse_bend',1:'bend'})))

    def test_direct_cli_stale_source_is_rejected_before_owned_sta(self):
        path=self.saved();self.source.write_bytes(self.source.read_bytes()+b'\n')
        self.assert_prelaunch_rejected(self.native_args(path))

    def test_direct_cli_tampered_geometry_is_rejected_before_owned_sta(self):
        path=self.saved();record=load_line_role_review(path);record['lines'][0]['start'][0]+=1
        path.write_text(json.dumps(record),encoding='utf-8')
        self.assert_prelaunch_rejected(self.native_args(path))

    def test_direct_cli_review_cannot_clear_bends_in_flat_only_mode(self):
        self.assert_prelaunch_rejected(self.native_args(self.saved())+['--flat-only'])

    def test_direct_cli_valid_review_still_reaches_owned_sta(self):
        import sw_tool_cli
        with patch('sw_session.run_on_task_sta',return_value=77) as sta,patch('sw_tool_cli.emit'):
            self.assertEqual(sw_tool_cli.main(self.native_args(self.saved())),77)
        sta.assert_called_once()

    def test_review_of_filename_inferences_survives_process_hash_randomization(self):
        # Production sheet filenames also produce roller metadata containing
        # frozensets. Those must not make the entire sheet review process-local.
        source=self.root/'1米无动力滚筒线钣金下料图.dxf'
        source.write_bytes(self.source.read_bytes());review=self.root/'cross-process.json'
        script='''
import sys,json
from pathlib import Path
sys.path[:0]=[str(Path.cwd()/'src'),str(Path.cwd())]
from line_role_review import read_line_role_snapshot,save_line_role_record,load_line_role_review,resolve_line_role_review
analysis,snapshot=read_line_role_snapshot(sys.argv[1],0)
assert analysis.roller_variants and analysis.roller_variants[0].inferred_fields
path=Path(sys.argv[2])
if sys.argv[3]=='save':
    save_line_role_record(analysis,snapshot,{0:'mark',1:'bend'},path)
else:
    resolve_line_role_review(analysis,0,load_line_role_review(path),require_confirmed=False)
print(snapshot['analysis_sha256'])
'''
        hashes=[]
        for seed in ('1','2','3'):
            run=subprocess.run([sys.executable,'-X','utf8','-c',script,str(source),str(review),'save' if seed=='1' else 'check'],
                cwd=Path(__file__).resolve().parents[1],env=dict(os.environ,PYTHONHASHSEED=seed),stdin=subprocess.DEVNULL,capture_output=True,text=True,encoding='utf-8',timeout=25)
            self.assertEqual(run.returncode,0,run.stderr);hashes.append(run.stdout.strip())
        self.assertEqual(len(set(hashes)),1)

    def test_digest_canonicalizes_nested_sets_but_preserves_ordered_geometry(self):
        from sheet_metal_pipeline import digest
        value={'fields':frozenset({'length','thickness','diameter'}),'nested':{'roles':{'bend','mark'}}}
        canonical={'fields':['diameter','length','thickness'],'nested':{'roles':['bend','mark']}}
        self.assertEqual(digest(value),digest(canonical))
        self.assertNotEqual(digest({'points':[(0,0),(1,0)]}),digest({'points':[(1,0),(0,0)]}))

    def test_note_context_uses_segment_distance_and_preserves_unlocated_instructions(self):
        from dataclasses import replace
        from cad_analyzer import DrawingText
        from line_role_review import make_line_role_review
        from line_note_context import build_line_note_context,format_line_note_context
        analysis=replace(self.analysis,texts=('打码焊接线，不用折弯',),text_entities=(
            DrawingText('板厚 2mm',20,20,2),DrawingText('反刀折弯',21,60,2),DrawingText('尺寸',80,20,2)))
        snapshot=make_line_role_review(analysis,0);before=json.dumps(snapshot)
        context=build_line_note_context(analysis,snapshot,0,limit=2)
        self.assertEqual(context['positioned_note_count'],3)
        self.assertEqual(context['nearest_notes'][0]['distance_to_line_mm'],0)
        self.assertAlmostEqual(context['nearest_notes'][1]['distance_to_line_mm'],401**.5)
        special={note['text']:note for note in context['special_notes']}
        self.assertEqual(special['打码焊接线，不用折弯']['positions_mm'],[])
        self.assertIn('无有效位置',format_line_note_context(context))
        self.assertFalse(context['scope_confirmed']);self.assertFalse(context['native_write_allowed'])
        self.assertEqual(json.dumps(snapshot),before)

    def test_note_context_refuses_stale_source_and_foreign_line(self):
        from line_note_context import build_line_note_context
        with self.assertRaises(ValueError):build_line_note_context(self.analysis,self.snapshot,999)
        self.source.write_bytes(self.source.read_bytes()+b'\n')
        with self.assertRaises(ValueError):build_line_note_context(self.analysis,self.snapshot,0)

    def test_nonfinite_note_position_is_not_plotted_or_used_as_distance(self):
        from dataclasses import replace
        from cad_analyzer import DrawingText
        from line_role_review import make_line_role_review
        from line_note_context import build_line_note_context
        # Such malformed analysis is itself rejected by the baseline hash;
        # ordinary missing-position notes remain visible via global text.
        analysis=replace(self.analysis,text_entities=(DrawingText('反刀折弯',float('nan'),0,2),))
        with self.assertRaises(ValueError):make_line_role_review(analysis,0)
        context=build_line_note_context(self.analysis,self.snapshot,0)
        self.assertEqual(context['nearest_notes'],[])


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

    def test_note_context_is_readonly_and_closes_when_source_selection_changes(self):
        self.load();self.form.tree.selection_set('0');self.root.update()
        roles=dict(self.form.roles)
        with patch('sw_session.require_model_write') as guard:
            window=self.form.context_button.invoke();self.root.update()
            self.assertIsNotNone(self.form.context_window)
            self.assertTrue(self.form.context_window.winfo_exists())
        guard.assert_not_called();self.assertEqual(self.form.roles,roles)
        self.assertFalse(self.form.approved.get());self.assertFalse(self.applied)
        self.form.profile.set('2');self.root.update()
        self.assertIsNone(self.form.context_window)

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
