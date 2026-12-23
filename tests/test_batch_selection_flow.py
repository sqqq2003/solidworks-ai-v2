import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from subprocess import CompletedProcess
from dataclasses import replace
from unittest.mock import patch
import ezdxf
import sw_tool_cli as cli
from batch_export import discover_sheet_parts,selected_sheet_jobs,SheetPartResult
from cad_analyzer import analyze_cad_file
from project_workbench import build_command,confirm_job
from export_dialog import ExportAllOptions,_parse_positive


def fixture(path):
    d=ezdxf.new();d.units=4;m=d.modelspace()
    for x in (0,150):m.add_lwpolyline([(x,0),(x+80,0),(x+80,50),(x,50)],close=True)
    d.saveas(path)


class BatchSelectionFlowTests(unittest.TestCase):
    def test_retry_binds_original_drawing_and_excludes_pending_or_disconnected_parts(self):
        from copy import deepcopy
        from batch_export import summarize_sheet_batch_accounting
        from desktop_jobs import confirm_sheet_batch, read_sheet_batch, retryable_sheet_labels, confirm_sheet_retry
        from project_workbench import execute_job, run_batch

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / '原始图.dxf'
            fixture(source)
            exe = root / 'SLDWORKS.exe'
            exe.touch()
            prepared = read_sheet_batch(source, None)
            parts = [p for p in prepared[2] if not p.text_frame]
            labels = [p.label for p in parts]
            first, second = parts
            out = root / '原批次'
            job, _ = confirm_sheet_batch(source, prepared, labels, sw_exe=str(exe), output_dir=out,
                                         thickness=3, radius=1, angle=90, delivery=False)
            model = out / '已完成.SLDPRT'
            success = SheetPartResult(first, True, path=model)
            failure = SheetPartResult(second, False, retryable=True, error='synthetic model failure')
            done = dict(event='done', kind='sheet_batch', status='degraded', selected_labels=labels,
                        ok=1, failed=1, not_run=[], output_dir=str(out), parts=[
                            dict(label=first.label, profile=first.profile_index+1, status='passed', path=str(model)),
                            dict(label=second.label, profile=second.profile_index+1, status='failed')])

            def runner(*args, **kwargs):
                out.mkdir()
                model.write_bytes(b'synthetic completed fixture')
                done['accounting'] = summarize_sheet_batch_accounting(parts, [success, failure])
                return CompletedProcess([], 3, json.dumps(done), '')

            with patch('project_workbench.uses_native_session', return_value=False):
                row = execute_job(job, runner=runner)
            self.assertEqual(row['sheet_batch_digest'], job['confirmation_digest'])
            self.assertEqual(retryable_sheet_labels(job, row), [second.label])
            retry = confirm_sheet_retry(job, row, [second.label], root/'新目录')
            self.assertEqual(retry['selected_profiles'], {second.label: second.profile_index+1})
            self.assertEqual(retry['source_sha256'], job['source_sha256'])
            self.assertEqual(retry['thickness'], 3)
            self.assertNotEqual(retry['confirmation_digest'], job['confirmation_digest'])
            with self.assertRaises(ValueError):
                confirm_sheet_retry(job, row, labels, root/'新目录')
            self.assertEqual(retryable_sheet_labels(retry, row), [])
            self.assertEqual(retryable_sheet_labels(job, dict(row, status='timed_out')), [])
            for altered in (replace(failure, session_disconnected=True), replace(failure, outcome_category='pending_confirmation')):
                edited = deepcopy(row)
                edited['events'][0]['accounting'] = summarize_sheet_batch_accounting(parts, [success, altered])
                self.assertEqual(retryable_sheet_labels(job, edited), [])
            forged = deepcopy(row)
            forged['events'][0]['parts'][1]['profile'] = first.profile_index+1
            self.assertEqual(retryable_sheet_labels(job, forged), [])

            disconnected = dict(done, accounting=summarize_sheet_batch_accounting(parts, [success, replace(failure, session_disconnected=True)]))
            with patch('project_workbench.build_command', return_value=[]), patch('project_workbench.uses_native_session', return_value=False):
                def offline_execute(j):
                    return execute_job(j, runner=lambda *a, **kw: CompletedProcess([], 3, json.dumps(disconnected), ''))
                results = run_batch([job, retry], execute=offline_execute)['results']
            self.assertTrue(results[0]['native_session_disconnected'])
            self.assertEqual(results[1]['status'], 'not_run')
            source.write_bytes(source.read_bytes() + b'\n')
            with self.assertRaisesRegex(ValueError, '原图已变化'):
                confirm_sheet_retry(job, row, [second.label], root/'新目录')

    @unittest.skipUnless(os.name == 'nt', 'workbench runs native batch on Windows')
    def test_model_only_batch_result_exposes_actual_output(self):
        from project_workbench import execute_job
        from ui.desktop import discover_result_entries, explain_task_result

        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)
            model = output / '01×1 4mm.SLDPRT'
            model.write_bytes(b'nonempty fixture')
            done = dict(event='done', kind='sheet_batch', status='passed', ok=1,
                        selected_labels=['first'], excluded_labels=['second'],
                        parts=[dict(status='passed', path=str(model))])
            job = dict(kind='sheet', action='batch', output_dir=folder)
            receipt = CompletedProcess([], 0, json.dumps(done), '')
            with patch('project_workbench.build_command', return_value=[]):
                row = execute_job(job, runner=lambda *args, **kwargs: receipt)
            self.assertEqual(row['output_dir'], str(output.resolve()))
            self.assertEqual(discover_result_entries(row)['model'], str(model.resolve()))
            self.assertIn('已生成 1/1 件', explain_task_result(row))
            self.assertIn('另有 1 件未选择', explain_task_result(row))

    def test_selection_reaches_cli_export_and_exclusions_are_not_failures(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'parts.dxf';fixture(source);exe=root/'SLDWORKS.exe';exe.touch()
            jobs=discover_sheet_parts(analyze_cad_file(source));label=jobs[1].label
            job=confirm_job(dict(kind='sheet',action='batch',source=str(source),output_dir=str(root/'out'),
                                sw_exe=str(exe),thickness=4,radius=1,angle=90,selected_labels=[label]))
            command=build_command(job);args=cli.build_parser().parse_args(command[command.index('--mode'):])
            self.assertEqual(args.batch_labels,[label]);self.assertEqual(args.batch_source_sha256,hashlib.sha256(source.read_bytes()).hexdigest())
            def execute(analysis,numbered,*args,**kwargs):
                self.assertEqual([(n,j.label) for n,j in numbered],[(2,label)])
                return [SheetPartResult(j,True) for _,j in numbered]
            with patch('batch_export._export_jobs',side_effect=execute) as native,patch.object(cli,'emit') as emit:
                self.assertEqual(cli.run_sheet_batch(args),0)
            native.assert_called_once();done=next(c.kwargs for c in emit.call_args_list if c.args[0]=='done')
            self.assertEqual(done['selected_labels'],[label]);self.assertEqual(done['excluded_labels'],[jobs[0].label])
            self.assertEqual(done['not_run'],[]);self.assertEqual(done['failed'],0)
            job['selected_labels']=[jobs[0].label]
            with self.assertRaisesRegex(ValueError,'source or options changed'):build_command(job)

    def test_invalid_selection_rejected_before_owned_session(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'parts.dxf';fixture(source)
            for extra in (['--batch-label','missing'],['--batch-source-sha256','0'*64]):
                with self.subTest(extra=extra),patch('sw_session.run_on_task_sta') as sta,patch.object(cli,'emit') as emit:
                    rc=cli.main(['--mode','sheet','--batch','--input',str(source),'--batch-out-dir',str(root/'never'),
                                '--thickness','4','--radius','1','--angle','90','--sw-exe',str(root/'SLDWORKS.exe'),*extra])
                    self.assertEqual(rc,2);sta.assert_not_called()
                    self.assertTrue(any(c.kwargs.get('cad_executed') is False for c in emit.call_args_list))
            self.assertFalse((root/'never').exists())

    def test_special_notes_and_nonfinite_parameters_do_not_pass(self):
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/'p.dxf';fixture(p);jobs=discover_sheet_parts(analyze_cad_file(p))
            pending=replace(jobs[0],line_role_pending=('范围未确认',))
            with self.assertRaisesRegex(ValueError,'线段用途'):selected_sheet_jobs([pending],[pending.label])
            self.assertEqual(selected_sheet_jobs(jobs,[]),())
            with self.assertRaises(ValueError):selected_sheet_jobs(jobs,[jobs[0].label]*2)
        for value in ('nan','inf','-inf'):
            with self.assertRaises(ValueError):_parse_positive(value,'板厚')


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class BatchSelectionUITests(unittest.TestCase):
    def test_quick_dialog_uses_each_banner_thickness_and_only_prompts_for_selected_missing_rows(self):
        import tkinter as tk
        from tkinter import ttk
        from batch_export import batch_process_plan
        from export_dialog import ask_export_all_options, list_part_rows

        root = tk.Tk()
        self.addCleanup(root.destroy)

        def check_dialog(dialog):
            def descendants(widget):
                for child in widget.winfo_children():
                    yield child
                    yield from descendants(child)

            widgets = list(descendants(dialog))
            labels = [widget for widget in widgets if isinstance(widget, ttk.Label)]
            summary = next(widget for widget in labels if '找到 3 件' in widget['text'])
            fallback = next(widget for widget in labels if widget['text'] == '未识别件板厚')
            self.assertIn('图顶分区大字', summary['text'])
            self.assertIn('已识别 2 件', summary['text'])
            self.assertIn('有 1 件需要补填板厚', summary['text'])
            self.assertIn('2 mm（2）', [widget['text'] for widget in labels])
            self.assertIn('4 mm（碳钢板4mm）', [widget['text'] for widget in labels])
            self.assertEqual(fallback.winfo_manager(), 'grid')

            missing = next(row for row in rows if row.thickness_mm is None)
            row_label = next(widget for widget in labels if widget['text'] == missing.label)
            checkbox = next(child for child in row_label.master.winfo_children() if isinstance(child, ttk.Checkbutton))
            checkbox.invoke()
            self.assertNotIn('需要补填板厚', summary['text'])
            self.assertEqual(fallback.winfo_manager(), '')
            next(widget for widget in widgets if isinstance(widget, ttk.Button) and widget['text'] == '生成模型').invoke()

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'headers.dxf'
            document = ezdxf.new()
            document.units = 4
            model = document.modelspace()
            for x, y in ((0, 0), (150, 0), (300, 350)):
                model.add_lwpolyline([(x, y), (x+80, y), (x+80, y+50), (x, y+50)], close=True)
            model.add_text('2', dxfattribs={'insert': (40, 100), 'height': 20})
            model.add_text('碳钢板4mm', dxfattribs={'insert': (190, 100), 'height': 20})
            document.saveas(path)
            jobs = discover_sheet_parts(analyze_cad_file(path))
            rows = list_part_rows(jobs)

            with patch.object(tk.Toplevel, 'wait_window', check_dialog):
                options = ask_export_all_options(root, part_count=3, bent_count=0, labeled_count=2,
                    initial_dir=folder, thickness='', radius='1', angle='90', parts=rows, quick=True)

        selected = selected_sheet_jobs(jobs, options.selected_labels)
        plan = batch_process_plan(selected, options.thickness_mm, options.radius_mm, options.angle_degrees)
        self.assertEqual([part['thickness_mm'] for part in plan], [2, 4])

    def test_rows_beyond_visible_limit_are_not_implicitly_selected(self):
        import tkinter as tk
        from export_dialog import ask_export_all_options,PartRow
        root=tk.Tk();self.addCleanup(root.destroy)
        def confirm():
            def visit(widget):
                for child in widget.winfo_children():
                    if 'text' in child.keys() and child.cget('text')=='开始导出':child.invoke();return True
                    if visit(child):return True
                return False
            if not visit(root):root.after(20,confirm)
        root.after(30,confirm)
        with tempfile.TemporaryDirectory() as folder,patch('export_dialog.MAX_LISTED_PARTS',1):
            options=ask_export_all_options(root,part_count=2,bent_count=0,labeled_count=0,
                initial_dir=folder,thickness='4',radius='1',angle='90',
                parts=[PartRow('first','80x50','4',0,1),PartRow('hidden','80x50','4',0,1)])
        self.assertEqual(options.selected_labels,('first',));self.assertFalse(options.select_hidden)

    def test_dialog_selection_is_bound_and_empty_selection_never_queues(self):
        import tkinter as tk
        from desktop_ui import Workbench
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'parts.dxf';fixture(path);jobs=discover_sheet_parts(analyze_cad_file(path));exe=Path(folder)/'SLDWORKS.exe';exe.touch()
            root=tk.Tk();view=Workbench(root);self.addCleanup(view.close);view.values['sw_exe'].set(str(exe))
            for labels in ((),(jobs[1].label,)):
                options=ExportAllOptions(Path(folder)/'out',4,1,90,labels)
                with patch('export_dialog.ask_export_all_options',return_value=options),patch('tkinter.messagebox.showinfo'):
                    view.start_sheet_batch_export(str(path))
                if not labels:self.assertFalse(view.state['jobs'])
            self.assertEqual(view.state['jobs'][0]['selected_labels'],[jobs[1].label])
            self.assertIn('--batch-label',build_command(view.state['jobs'][0]))

    def test_source_changed_during_dialog_requires_new_preflight(self):
        import tkinter as tk
        from desktop_ui import Workbench
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'parts.dxf';fixture(path);jobs=discover_sheet_parts(analyze_cad_file(path));root=tk.Tk();view=Workbench(root);self.addCleanup(view.close)
            view.values['sw_exe'].set('not launched')
            def select(*args,**kwargs):
                path.write_bytes(path.read_bytes()+b'\n')
                return ExportAllOptions(Path(folder)/'out',4,1,90,(jobs[0].label,))
            with patch('export_dialog.ask_export_all_options',side_effect=select),patch('tkinter.messagebox.showerror') as error:
                view.start_sheet_batch_export(str(path))
            error.assert_called_once();self.assertFalse(view.state['jobs'])
