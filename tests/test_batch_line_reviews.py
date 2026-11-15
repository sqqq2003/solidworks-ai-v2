import hashlib
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import ezdxf
from batch_export import discover_sheet_parts,selected_sheet_jobs,SheetPartResult
from batch_line_reviews import load_batch_line_reviews
from cad_analyzer import analyze_cad_file
from line_role_review import candidate_indices,make_line_role_review
from project_workbench import confirm_job,build_command
import sw_tool_cli as cli


def fixture(root,*,confirmed=True,reverse=False):
    source=root/'parts.dxf';d=ezdxf.new();d.units=4;m=d.modelspace()
    for x in (0,150):
        m.add_lwpolyline([(x,0),(x+80,0),(x+80,40),(x,40)],close=True)
        for offset in (20,40):m.add_line((x+offset,0),(x+offset,40),dxfattribs={'color':1})
    m.add_text('打码焊接线，不用折弯',dxfattribs={'insert':(0,60),'height':5});d.saveas(source)
    a=analyze_cad_file(source);entries=[]
    for j in discover_sheet_parts(a):
        indices=candidate_indices(a,j.profile_index);assert len(indices)==2
        review=make_line_role_review(a,j.profile_index,{indices[0]:'mark',indices[1]:'reverse_bend' if reverse else 'bend'},
                                    confirmed=confirmed,confirmed_by='synthetic-test' if confirmed else '')
        path=root/f'P{j.profile_index+1}.json';path.write_text(json.dumps(review,ensure_ascii=False),encoding='utf-8')
        entries.append({'profile':j.profile_index+1,'path':str(path),'file_sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    return source,a,entries


class BatchLineReviewTests(unittest.TestCase):
    def test_each_profile_only_uses_its_own_confirmed_lines(self):
        with tempfile.TemporaryDirectory() as folder:
            source,a,entries=fixture(Path(folder));before=source.read_bytes()
            jobs=discover_sheet_parts(a,line_role_reviews=load_batch_line_reviews(a,entries[:1]))
            self.assertEqual(len(jobs[0].bend_indices),1);self.assertFalse(jobs[0].line_role_pending)
            self.assertTrue(jobs[1].line_role_pending)
            with self.assertRaises(ValueError):selected_sheet_jobs(jobs,[jobs[1].label])
            self.assertEqual(source.read_bytes(),before)

    def test_draft_duplicate_wrong_profile_and_changed_file_refuse(self):
        with tempfile.TemporaryDirectory() as folder:
            source,a,entries=fixture(Path(folder))
            for refs in (entries[:1]*2,[dict(entries[0],profile=entries[1]['profile'])]):
                with self.assertRaises(ValueError):load_batch_line_reviews(a,refs)
            p=Path(entries[0]['path']);p.write_bytes(p.read_bytes()+b'\n')
            with self.assertRaises(ValueError):load_batch_line_reviews(a,entries)
        with tempfile.TemporaryDirectory() as folder:
            _,a,entries=fixture(Path(folder),confirmed=False)
            with self.assertRaises(ValueError):load_batch_line_reviews(a,entries)

    def test_reverse_bend_remains_blocked_after_loading_confirmed_review(self):
        with tempfile.TemporaryDirectory() as folder:
            _,a,entries=fixture(Path(folder),reverse=True)
            jobs=discover_sheet_parts(a,line_role_reviews=load_batch_line_reviews(a,entries))
            self.assertTrue(all(j.line_role_pending for j in jobs))
            with self.assertRaises(ValueError):selected_sheet_jobs(jobs,[jobs[0].label])

    def test_bound_job_to_cli_to_export_keeps_independent_review_ids(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source,a,entries=fixture(root);jobs=discover_sheet_parts(a);exe=root/'SLDWORKS.exe';exe.touch()
            job=confirm_job(dict(kind='sheet',action='batch',source=str(source),sw_exe=str(exe),output_dir=str(root/'out'),
                                thickness=3,radius=1,angle=90,selected_labels=[j.label for j in jobs],batch_line_reviews=entries))
            command=build_command(job);args=cli.build_parser().parse_args(command[command.index('--mode'):])
            self.assertEqual(len(args.batch_line_reviews),2)
            def execute(analysis,numbered,*args,**kwargs):
                self.assertTrue(all(len(j.bend_indices)==1 for _,j in numbered))
                self.assertEqual(len({j.line_role_review_sha256 for _,j in numbered}),2)
                return [SheetPartResult(j,True) for _,j in numbered]
            with patch('batch_export._export_jobs',side_effect=execute) as export,patch.object(cli,'emit') as emit:
                self.assertEqual(cli.run_sheet_batch(args),0)
            export.assert_called_once();done=next(c.kwargs for c in emit.call_args_list if c.args[0]=='done')
            self.assertTrue(all(p['line_role_review_sha256'] for p in done['parts']))
            Path(entries[0]['path']).write_bytes(Path(entries[0]['path']).read_bytes()+b'\n')
            with self.assertRaises(ValueError):build_command(job)
            with patch('sw_session.run_on_task_sta') as sta,patch.object(cli,'emit'):
                self.assertEqual(cli.main(command[command.index('--mode'):]),2)
            sta.assert_not_called()

    def test_changed_source_or_code_invalidates_approved_records(self):
        with tempfile.TemporaryDirectory() as folder:
            source,a,entries=fixture(Path(folder))
            with patch('sheet_metal_pipeline.code_hash',return_value='0'*64):
                with self.assertRaises(ValueError):load_batch_line_reviews(a,entries)
            source.write_bytes(source.read_bytes()+b'\n')
            with self.assertRaises(ValueError):load_batch_line_reviews(a,entries)


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class BatchReviewWindowTests(unittest.TestCase):
    def test_saved_review_applies_to_batch_settings_without_running_cad(self):
        import tkinter as tk
        from desktop_ui import Workbench
        from export_dialog import ExportAllOptions
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder);source,a,entries=fixture(p);exe=p/'SLDWORKS.exe';exe.touch()
            root=tk.Tk();view=Workbench(root);self.addCleanup(view.close);view.values['sw_exe'].set(str(exe))
            window=view.open_batch_line_review(str(source));self.addCleanup(window.close)
            deadline=time.monotonic()+10
            while window.busy and time.monotonic()<deadline:root.update();time.sleep(.01)
            self.assertIsNotNone(window.analysis)
            self.assertTrue(all(window.tree.item(i,'values')[3]=='待确认' for i in window.tree.get_children()))
            entry=entries[0];window.bind_review({'profile':entry['profile'],'path':entry['path']})
            self.assertEqual(window.tree.item(str(entry['profile']-1),'values')[3],'1')
            self.assertTrue(window.apply());self.assertEqual(len(view.batch_line_review_binding['entries']),1)
            self.assertFalse(view.state['jobs']);self.assertFalse(view.confirmed.get())
            jobs=discover_sheet_parts(a)
            with patch('export_dialog.ask_export_all_options',return_value=ExportAllOptions(p/'out',3,1,90,(jobs[0].label,))):
                view.start_sheet_batch_export(str(source))
            self.assertEqual(len(view.state['jobs']),1)
            self.assertEqual(view.state['jobs'][0]['batch_line_reviews'],entries[:1])
