import os
import json
import tempfile
from pathlib import Path
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch


class SheetDesktopReopenTests(unittest.TestCase):
    def evidence(self):
        return dict(reopened=True,rebuilt=True,editable=True,bend_feature_count=1,completed_bend_count=3,
            feature_types=['SheetMetal','FlatPattern','SMBaseFlange','SM3dBend'],thickness_mm=3,radius_mm=1,
            bend_allowance_type=4,bend_deduction_mm=5,sketched_bend_position_types=[4],bend_position_readback_errors=[],
            sketched_bend_parameters=[{'radius_mm':1,'angle_degrees':90}])

    def verify(self,evidence):
        from sw_tool_cli import verify_saved_sheet
        from factory_bend_rules import shop_bend_spec
        result=NS(path=Path('synthetic.SLDPRT'),bend_count=3,native_hole_patterns=())
        with patch('part_verification.verify_saved_part',return_value={'status':'reopen_geometry_verified'}), \
                patch('sheet_metal_windows.WindowsSheetMetalPort') as factory:
            factory.return_value.reopen_inspect.return_value=evidence
            report=verify_saved_sheet(result,bends=(0,1,2),thickness_mm=3,radius_mm=1,angle_degrees=90,
                allowance=shop_bend_spec(3,1,90)[0])
            self.assertEqual(factory.return_value.completed_bend_count,3)
            factory.return_value.reopen_inspect.assert_called_once_with(result.path)
            return report

    def test_cli_reopen_receipt_contains_verified_child_bend_parameters(self):
        report=self.verify(self.evidence())
        self.assertEqual(report['status'],'reopen_geometry_verified')
        self.assertEqual(report['sheet_native']['sketched_bend_parameters'][0]['radius_mm'],1)

    def test_base_r1_cannot_hide_child_r0_or_missing_child_receipt(self):
        for rows in ([],[{'radius_mm':0,'angle_degrees':90}],[{'radius_mm':1,'angle_degrees':45}]):
            with self.subTest(rows=rows):
                evidence=self.evidence();evidence['sketched_bend_parameters']=rows
                with self.assertRaises(RuntimeError):self.verify(evidence)

    def queue_result(self,evidence):
        from project_workbench import confirm_job,execute_job
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder);source=folder/'fixture.dxf';source.write_bytes(b'synthetic fixture, not executed')
            exe=folder/'SLDWORKS.exe';exe.write_bytes(b'fake, never executed');output=folder/'out.SLDPRT'
            job=confirm_job(dict(kind='sheet',action='generate',source=str(source),output=str(output),sw_exe=str(exe),
                profile=1,thickness=3,radius=1,angle=90,bend_deduction_mm=5))
            def runner(*args,**kwargs):
                output.write_bytes(b'synthetic output, not native evidence')
                done={'event':'done','kind':'sheet','status':'passed','bend_count':3,
                    'reopen':{'status':'reopened_rebuilt','geometry_verified':False,'sheet_parameters_verified':True,'sheet_native':evidence}}
                return NS(returncode=0,stdout=json.dumps(done),stderr='')
            return execute_job(job,runner=runner)

    def test_queue_labels_parameters_without_granting_geometry_or_production_acceptance(self):
        row=self.queue_result(self.evidence())
        self.assertEqual(row['status'],'reopen_sheet_parameters_verified')
        self.assertTrue(row['native_parameters_verified']);self.assertFalse(row['cad_verified'])
        from desktop_ui import explain_task_result
        self.assertIn('未批准生产',explain_task_result(row))

    def test_queue_revalidates_receipt_instead_of_trusting_a_true_flag(self):
        evidence=self.evidence();evidence['sketched_bend_parameters'][0]['radius_mm']=0
        self.assertEqual(self.queue_result(evidence)['status'],'failed')


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class SheetControlLayoutTests(unittest.TestCase):
    def test_new_task_and_history_restore_leave_delivery_and_approval_disabled(self):
        import tkinter as tk
        from desktop_ui import Workbench
        root=tk.Tk();view=Workbench(root);self.addCleanup(view.close)
        view.sheet_delivery.set(True);view.flat_only.set(True);view.confirmed.set(True)
        view.new_task();root.update()
        self.assertFalse(view.sheet_delivery.get());self.assertFalse(view.flat_only.get());self.assertFalse(view.confirmed.get())
        state={'values':{'source':'synthetic.dxf','thickness':'1.5','sheet_delivery':'1'},'confirmed':True,'messages':[]}
        before=json.dumps(state)
        view.sheet_delivery.set(True);view.confirmed.set(True)
        view.restore_workspace(NS(load=lambda _:state));root.update()
        view.workspace_store=None
        self.assertFalse(view.sheet_delivery.get());self.assertFalse(view.confirmed.get());self.assertFalse(view.state['jobs'])
        self.assertEqual(json.dumps(state),before)

    def test_changing_delivery_option_invalidates_confirmation_without_queuing(self):
        import tkinter as tk
        from desktop_ui import Workbench
        root=tk.Tk();view=Workbench(root);self.addCleanup(view.close)
        self.assertFalse(view.sheet_delivery.get())
        view.confirmed.set(True);view.sheet_delivery.set(True);root.update()
        self.assertFalse(view.confirmed.get());self.assertFalse(view.state['jobs'])

    def test_line_review_button_does_not_overlap_hole_scaling_checkbox(self):
        import tkinter as tk
        from desktop_ui import Workbench
        root=tk.Tk();view=Workbench(root);self.addCleanup(view.close)
        view.switch_mode('sheet');view.toggle_settings();root.update()
        children=view.sheet_frame.winfo_children()
        labels={str(w.cget('text')):w for w in children if 'text' in w.keys()}
        review=labels['逐线用途核对'];scaling=labels['圆孔孔径不变（孔心随外形缩放）']
        self.assertTrue(review.winfo_ismapped());self.assertTrue(scaling.winfo_ismapped())
        self.assertGreaterEqual(review.winfo_y(),scaling.winfo_y()+scaling.winfo_height())
