"""Desktop flat-only opt-in, confirmation binding and real DXF classification."""
from pathlib import Path
import json,os,sys,tempfile,unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path[:0]=[str(ROOT/'src'),str(ROOT)]
import ezdxf
from cad_analyzer import analyze_dxf
from desktop_jobs import build_desktop_job
from project_workbench import build_command
import sw_tool_cli as cli

class FlatDesktopFlowTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        self.source=self.root/'plate.dxf';self.make(False)
        self.values={'kind':'sheet','source':str(self.source),'output':str(self.root/'plate.SLDPRT'),
            'sw_exe':'','profile':str(self.outer+1),'variant':'0','thickness':'4','radius':'','angle':'','k_factor':''}
    def make(self,bend):
        d=ezdxf.new();d.units=4;m=d.modelspace()
        m.add_lwpolyline([(0,0),(60,0),(60,35),(0,35)],close=True);m.add_circle((30,17.5),9.5)
        if bend:
            d.layers.new('BEND',dxfattribs={'color':1});m.add_line((20,0),(20,35),dxfattribs={'layer':'BEND','color':1})
        d.saveas(self.source);a=analyze_dxf(self.source)
        self.outer=next(i for i,p in enumerate(a.profiles) if p.kind!='CIRCLE')
    def arguments(self,*flags):
        return cli.build_parser().parse_args(['--mode','sheet','--input',str(self.source),'--profile',str(self.outer+1),
            '--flat-only','--thickness','4',*flags])
    def test_job_needs_opt_in_and_omits_unused_fields(self):
        with self.assertRaises(ValueError):build_desktop_job(self.values,'plan')
        job=build_desktop_job(self.values,'plan',flat_only=True)
        cmd=build_command(job)
        self.assertIn('--flat-only',cmd)
        for name in ('radius','angle','k_factor'):self.assertNotIn(name,job)
        self.assertNotIn('--k-factor',cmd)
    def test_native_review_is_bound_to_the_flat_option(self):
        exe=self.root/'SLDWORKS.exe';exe.touch();self.values['sw_exe']=str(exe)
        with self.assertRaises(ValueError):build_desktop_job(self.values,'generate',flat_only=True)
        job=build_desktop_job(self.values,'generate',flat_only=True,confirmed=True)
        self.assertIn('--verify-reopen',build_command(job))
        with self.assertRaises(ValueError):build_command({**job,'flat_only':False})
    def test_flat_plan_is_ready_without_bend_parameters(self):
        with patch.object(cli,'emit') as emit,patch.object(cli,'generate_sheet_metal') as native:
            code=cli.run_sheet(self.arguments('--plan-only'))
        native.assert_not_called();self.assertEqual(code,0)
        plan=emit.call_args.kwargs['plan'];self.assertEqual(plan['pending'],[])
        self.assertIsNone(plan['parameters']['k_factor'])
    def test_bent_part_refused_before_any_generation(self):
        self.make(True)
        with patch.object(cli,'emit') as emit,patch.object(cli,'generate_sheet_metal') as flat,patch.object(cli,'generate_sheet_metal_with_relief_retries') as bent:
            code=cli.run_sheet(self.arguments('--out',str(self.root/'new.SLDPRT')))
        self.assertEqual(code,2);flat.assert_not_called();bent.assert_not_called()
        self.assertFalse(emit.call_args.kwargs['cad_executed'])
    def test_flat_generator_does_not_assign_a_manufacturing_k(self):
        result=NS(path=self.root/'flat.SLDPRT',auto_bend_abandoned=False,auto_bend_attempts=0,
            bend_allowance_verified=False,k_factor_readback=None,relief_step_used=0,bend_attempts=[],auto_bend_failed_count=0,bend_count=0)
        with patch.object(cli,'emit') as emit,patch.object(cli,'generate_sheet_metal',return_value=result) as native:
            code=cli.run_sheet(self.arguments('--out',str(result.path)))
        self.assertEqual(code,0);self.assertIsNone(native.call_args.kwargs['bend_allowance'])
        self.assertFalse(native.call_args.kwargs['auto_bend'])
        self.assertEqual(native.call_args.args[4:6],(4.0,90.0))
        self.assertIsNone(emit.call_args.kwargs['requested_k_factor'])
        self.assertFalse(emit.call_args.kwargs['native_storage_only']['k_factor_assigned'])
    def test_flat_option_cannot_change_batch_contract(self):
        with patch.object(cli,'emit') as emit:
            code=cli.main(['--mode','sheet','--input',str(self.source),'--flat-only','--batch'])
        self.assertEqual(code,2);self.assertFalse(emit.call_args.kwargs['cad_executed'])

@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop display unavailable')
class FlatDesktopWidgetTests(unittest.TestCase):
    def test_switch_disables_only_bend_fields_and_invalidates_review(self):
        import tkinter as tk
        from ui.desktop import Workbench
        root=tk.Tk();view=Workbench(root);self.addCleanup(view.close);root.update()
        view.confirmed.set(True);view.flat_only.set(True);root.update()
        self.assertFalse(view.confirmed.get())
        for key in ('radius','angle','k_factor'):self.assertEqual(str(view.parameter_entries[key].cget('state')),'disabled')
        self.assertEqual(str(view.parameter_entries['thickness'].cget('state')),'normal')
        view.flat_only.set(False);root.update()
        self.assertEqual(str(view.parameter_entries['k_factor'].cget('state')),'normal')
        view.flat_only.set(True);view.new_task();self.assertFalse(view.flat_only.get())

if __name__=='__main__':unittest.main()
