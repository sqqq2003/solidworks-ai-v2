import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace as NS
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from batch_export import SheetPartResult,discover_sheet_parts
from batch_line_reviews import load_batch_line_reviews
from batch_sheet_delivery import export_batch_deliveries,validate_batch_delivery_event
from factory_bend_rules import shop_bend_table_sha256
from sheet_desktop_delivery import sha,delivery_directory
from test_batch_line_reviews import fixture


class BatchDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source,self.analysis,refs=fixture(self.root)
        self.jobs=discover_sheet_parts(self.analysis,line_role_reviews=load_batch_line_reviews(self.analysis,refs))
        self.args=NS(thickness=3,radius=1,angle=90,flip=False,k_factor=None,bend_deduction=None,
            batch_source_sha256=sha(self.source),batch_factory_table_sha256=shop_bend_table_sha256())
        self.out=self.root/'out';self.out.mkdir();self.items=[]
        for i,job in enumerate(self.jobs):
            part=self.out/f'part{i}.SLDPRT';part.write_bytes(b'synthetic-not-native')
            self.items.append(SheetPartResult(job,True,path=part,bend_count=1))
        self.job={'source':str(self.source),'source_sha256':sha(self.source),'output_dir':str(self.out),
                  'selected_labels':[job.label for job in self.jobs]}
        self.calls=[]

    def exporter(self,part,target,*,purpose):
        self.calls.append((Path(part).name,purpose));doc=ezdxf.new();doc.units=4
        doc.modelspace().add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True)
        if purpose=='bend_reference':doc.modelspace().add_line((40,0),(40,40))
        doc.saveas(target)

    def run_export(self,verify=None,exporter=None):
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=exporter or self.exporter):
            return export_batch_deliveries(self.items,self.jobs,self.analysis,self.args,
                verify or (lambda *a,**kw:{'sheet_parameters_verified':True}))

    def event(self,rows):
        return {'deliveries':rows,'ok':len(self.items),'failed':0,'not_run':[],
            'parts':[{'label':i.job.label,'profile':i.job.profile_index+1,'path':str(i.path),'status':'passed'} for i in self.items]}

    def test_each_part_reopens_with_own_thickness_and_receipt(self):
        self.jobs=[replace(j,thickness_mm=t) for j,t in zip(self.jobs,(2,4))]
        for item,job in zip(self.items,self.jobs):item.job=job
        verified=[]
        def reopen(item,**kw):
            verified.append((kw['thickness_mm'],kw['allowance'].bend_deduction_mm));return {'sheet_parameters_verified':True}
        rows=self.run_export(reopen)
        self.assertEqual(verified,[(2,3.3),(4,6.8)])
        self.assertEqual(len(validate_batch_delivery_event(self.event(rows),self.job)),2)
        self.assertEqual(len(self.calls),4)
        for row,bd in zip(rows,(3.3,6.8)):
            folder=Path(row['sheet_delivery']['directory'])
            self.assertIn(f'BD：{bd:g}',(folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'))
            self.assertEqual(sha(row['path']),sha(self.items[rows.index(row)].path))
        (Path(rows[0]['sheet_delivery']['directory'])/'下料.DXF').write_bytes(b'changed')
        with self.assertRaises(ValueError):validate_batch_delivery_event(self.event(rows),self.job)

    def test_flat_has_no_deduction_or_fake_reference(self):
        self.jobs=[replace(self.jobs[0],bend_indices=(),thickness_mm=5)]
        self.items=self.items[:1];self.items[0].job=self.jobs[0];self.items[0].bend_count=0
        rows=self.run_export();folder=Path(rows[0]['sheet_delivery']['directory'])
        self.assertEqual(self.calls,[('part0.SLDPRT','cutting')]);self.assertFalse((folder/'折弯参考.DXF').exists())
        self.assertIn('未应用折弯扣除',(folder/'尺寸与工艺说明.txt').read_text(encoding='utf-8-sig'))

    def test_incomplete_models_prevent_all_further_cad(self):
        for reason in ('failed','partial','abandoned','missing'):
            items=list(self.items)
            if reason=='failed':items[1]=replace(items[1],ok=False)
            elif reason=='partial':items[1]=replace(items[1],bend_failed_count=1)
            elif reason=='abandoned':items[1]=replace(items[1],auto_bend_abandoned=True)
            else:items=items[:1]
            with patch('solidworks_generator.export_flat_pattern_dxf') as export:
                verify=unittest.mock.Mock()
                rows=export_batch_deliveries(items,self.jobs,self.analysis,self.args,verify)
            verify.assert_not_called();export.assert_not_called()
            self.assertEqual([r['status'] for r in rows],['not_run','not_run'])

    def test_session_loss_stops_next_part_and_preserves_models(self):
        from sw_session import SessionOwnershipError
        def disconnected(*a,**kw):raise SessionOwnershipError('synthetic lost lease')
        rows=self.run_export(disconnected)
        self.assertEqual([r['status'] for r in rows],['incomplete','not_run'])
        self.assertTrue(all(i.path.read_bytes()==b'synthetic-not-native' for i in self.items));self.assertFalse(self.calls)

    def test_reference_failure_is_partial_and_other_part_can_complete(self):
        def reference_fail(part,target,*,purpose):
            if Path(part)==self.items[0].path and purpose=='bend_reference':raise RuntimeError('synthetic export failure')
            self.exporter(part,target,purpose=purpose)
        rows=self.run_export(exporter=reference_fail)
        self.assertEqual([r['status'] for r in rows],['incomplete','exported_pending_engineering_review'])
        self.assertTrue((delivery_directory(self.items[0].path)/'failure.json').exists())
        self.assertFalse((delivery_directory(self.items[0].path)/'manifest.json').exists())
        self.assertEqual(len(validate_batch_delivery_event(self.event(rows),self.job)),1)
        with self.assertRaises(ValueError):validate_batch_delivery_event(self.event(rows[:1]),self.job)

    def test_command_confirmation_and_cli_preflight_require_explicit_selection(self):
        from project_workbench import confirm_job,build_command
        import sw_tool_cli as cli
        exe=self.root/'SLDWORKS.exe';exe.touch()
        job=confirm_job(dict(self.job,kind='sheet',action='batch',output_dir=str(self.root/'new'),sw_exe=str(exe),
            thickness=3,radius=1,angle=90,sheet_delivery=True))
        cmd=build_command(job);self.assertIn('--sheet-delivery',cmd);self.assertIn('--verify-reopen',cmd)
        job['sheet_delivery']=False
        with self.assertRaises(ValueError):build_command(job)
        for extra in ([],['--batch-label',self.jobs[0].label,'--batch-source-sha256',sha(self.source),'--k-factor','.3']):
            with patch('sw_session.run_on_task_sta') as sta,patch.object(cli,'emit'):
                self.assertEqual(cli.main(['--mode','sheet','--input',str(self.source),'--batch','--batch-out-dir',str(self.root/'new'),
                    '--sheet-delivery','--verify-reopen','--thickness','3','--radius','1','--angle','90',*extra]),2)
            sta.assert_not_called()

    def test_desktop_runner_does_not_accept_missing_batch_delivery_receipts(self):
        from project_workbench import confirm_job,execute_job
        exe=self.root/'SLDWORKS.exe';exe.touch()
        job=confirm_job(dict(self.job,kind='sheet',action='batch',output_dir=str(self.root/'new'),sw_exe=str(exe),
            thickness=3,radius=1,angle=90,sheet_delivery=True))
        result=execute_job(job,runner=lambda *a,**kw:NS(returncode=0,stdout=json.dumps({'event':'done','kind':'sheet_batch','status':'passed'}),stderr=''))
        self.assertEqual(result['status'],'failed');self.assertNotIn('batch_delivery_verified',result)

    @unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
    def test_desktop_selection_carries_delivery_option_to_confirmed_job(self):
        import tkinter as tk
        from desktop_ui import Workbench
        from export_dialog import ExportAllOptions
        exe=self.root/'SLDWORKS.exe';exe.touch();root=tk.Tk();view=Workbench(root);self.addCleanup(view.close)
        view.values['sw_exe'].set(str(exe))
        # Use the existing saved synthetic reviews; no actual CAD is run.
        entries=[{'profile':i+1,'path':str(self.root/f'P{i+1}.json'),'file_sha256':sha(self.root/f'P{i+1}.json')} for i in range(2)]
        view.batch_line_review_binding={'source':str(self.source.resolve()),'entries':entries}
        options=ExportAllOptions(self.root/'new',3,1,90,tuple(self.job['selected_labels']),sheet_delivery=True)
        with patch('export_dialog.ask_export_all_options',return_value=options):view.start_sheet_batch_export(str(self.source))
        self.assertTrue(view.state['jobs'][0]['sheet_delivery'])
        self.assertIn('逐件生成后导出',view.saved_messages[-1]['body'])
