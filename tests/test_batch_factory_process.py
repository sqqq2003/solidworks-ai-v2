import tempfile
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch
import ezdxf
from batch_export import SheetPartJob,batch_process_plan,require_batch_process_ready,_export_jobs,discover_sheet_parts
from cad_analyzer import analyze_cad_file
from factory_bend_rules import shop_bend_table_sha256
from project_workbench import confirm_job,build_command
import sw_tool_cli as cli


class BatchFactoryProcessTests(unittest.TestCase):
    def test_each_thickness_gets_own_confirmed_rule_and_flat_has_no_deduction(self):
        jobs=[SheetPartJob(i,(i,),100,str(t),thickness_mm=t) for i,t in enumerate((2,3,4))]
        jobs.append(SheetPartJob(3,(),100,'flat',thickness_mm=1.5))
        rows=batch_process_plan(jobs,9,1,90);require_batch_process_ready(rows)
        self.assertEqual([r['bend_allowance']['bend_deduction_mm'] for r in rows[:3]],[3.3,5,6.8])
        self.assertTrue(all(r['factory_selection']['table_file_sha256']==shop_bend_table_sha256() for r in rows[:3]))
        self.assertIsNone(rows[3]['bend_allowance']);self.assertIsNone(rows[3]['factory_selection'])
        self.assertTrue(all(r['production_approved'] is False for r in rows))

    def test_missing_thickness_or_geometry_rule_cannot_pass_preflight(self):
        for thickness,radius,angle in ((1.5,1,90),(3,1.2,90),(3,1,45)):
            with self.subTest(thickness=thickness,radius=radius,angle=angle):
                rows=batch_process_plan([SheetPartJob(0,(0,),100,'part')],thickness,radius,angle)
                with self.assertRaisesRegex(ValueError,'工艺待确认'):require_batch_process_ready(rows)

    def test_generation_receives_per_part_deductions_and_retains_rule_evidence(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'fixture.dxf';source.write_bytes(b'offline fixture')
            analysis=NS(path=source,primitives=(),profiles=(),bend_lines=())
            numbered=[(i+1,SheetPartJob(i,(i,),100,str(t),thickness_mm=t)) for i,t in enumerate((2,3,4))]
            calls=[]
            def generate(*args,**kwargs):
                output=args[6];output.write_bytes(b'simulated, not native evidence')
                spec=kwargs['bend_allowance'];calls.append((args[3],spec.bend_deduction_mm))
                return NS(path=output,auto_bent=True,auto_bend_abandoned=False,auto_bend_attempts=1,
                          bend_count=1,auto_bend_failed_count=0,cad_imported=False,bend_sketch_line_count=1,
                          k_factor_readback=None,bend_allowance_verified=True,bend_deduction_readback_mm=spec.bend_deduction_mm)
            with patch('batch_export._recycle_solidworks_if_heavy'),patch('batch_export.generate_sheet_metal_with_relief_retries',side_effect=generate):
                results=_export_jobs(analysis,numbered,root,3,1,90,False,None,True,None,
                                     expected_factory_table_sha256=shop_bend_table_sha256())
            self.assertEqual(calls,[(2,3.3),(3,5),(4,6.8)])
            self.assertTrue(all(r.ok for r in results))
            self.assertEqual([r.process_parameters['factory_selection']['deduction_mm'] for r in results],[3.3,5,6.8])

    def test_table_changed_during_batch_refuses_before_part_write(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);analysis=NS(path=root/'fixture.dxf')
            with patch('batch_export.generate_sheet_metal_with_relief_retries') as generate:
                results=_export_jobs(analysis,[(1,SheetPartJob(0,(0,),100,'part'))],root,3,1,90,False,None,True,None,
                                     expected_factory_table_sha256='0'*64)
            generate.assert_not_called();self.assertFalse(results[0].ok);self.assertIn('扣除表',results[0].error)

    def test_unsupported_selected_bend_and_wrong_table_refuse_before_session(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'part.dxf';d=ezdxf.new();d.units=4;m=d.modelspace()
            m.add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True)
            m.add_line((40,0),(40,40),dxfattribs={'color':1});d.saveas(source)
            label=discover_sheet_parts(analyze_cad_file(source))[0].label
            for thickness,extra in (('1.5',[]),('3',['--batch-factory-table-sha256','0'*64])):
                with patch('sw_session.run_on_task_sta') as sta,patch.object(cli,'emit'):
                    self.assertEqual(cli.main(['--mode','sheet','--batch','--input',str(source),'--batch-label',label,
                        '--batch-out-dir',str(root/'never'),'--thickness',thickness,'--radius','1','--angle','90',*extra]),2)
                sta.assert_not_called()
            exe=root/'SLDWORKS.exe';exe.touch()
            job=confirm_job(dict(kind='sheet',action='batch',source=str(source),output_dir=str(root/'never'),
                                sw_exe=str(exe),thickness=3,radius=1,angle=90,selected_labels=[label],factory_bend_table_sha256='0'*64))
            with self.assertRaisesRegex(ValueError,'factory bend table changed'):build_command(job)
