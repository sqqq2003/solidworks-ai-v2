import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch
from bend_allowance import BendAllowanceSpec
from batch_export import SheetPartJob,_export_jobs
from sw_session import SessionOwnershipError,SwCallTimeoutError
import sw_tool_cli as cli


class BatchAllowanceTests(unittest.TestCase):
    def test_session_failures_stop_batch_but_geometry_failures_continue(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'fixture.dxf';source.write_bytes(b'offline source')
            analysis=NS(path=source,primitives=(),profiles=(),bend_lines=())
            jobs=[(1,SheetPartJob(0,(0,),100,'first')),(2,SheetPartJob(1,(1,),100,'second'))]
            for error,count in [(SessionOwnershipError('lost ownership'),1),(SwCallTimeoutError('timed out'),1),(ValueError('bad geometry'),2)]:
                with self.assertLogs('batch_export',level='ERROR'),patch('batch_export._recycle_solidworks_if_heavy'), \
                        patch('batch_export.generate_sheet_metal_with_relief_retries',side_effect=error) as native:
                    result=_export_jobs(analysis,jobs,root,4,1,90,False,None,True,None)
                self.assertEqual(len(result),count);self.assertEqual(native.call_count,count)
                self.assertFalse(any(r.ok for r in result))

    def test_cli_forwards_explicit_k_factor(self):
        with tempfile.TemporaryDirectory() as folder:
            args=cli.build_parser().parse_args(['--mode','sheet','--input','fixture.dxf','--batch',
                '--batch-out-dir',str(Path(folder)/'new'),'--thickness','4','--radius','1','--angle','90','--k-factor','.31'])
            with patch.object(cli,'analyze_cad_file',return_value=NS(texts=(),bend_lines=())),patch.object(cli,'emit'), \
                    patch('batch_export.discover_sheet_parts',return_value=[]),patch('batch_export.export_all_sheet_parts',return_value=[]) as export:
                self.assertEqual(cli.run_sheet_batch(args),0)
            self.assertEqual(export.call_args.kwargs['bend_allowance'].k_factor,.31)

    def test_batch_options_cannot_be_silently_ignored(self):
        for option in (['--uniform-scale','1.2'],['--preserve-circle-holes']):
            args=cli.build_parser().parse_args(['--mode','sheet','--input','fixture.dxf','--batch',*option])
            with patch.object(cli,'analyze_cad_file') as analyze,patch.object(cli,'emit'):
                self.assertEqual(cli.run_sheet_batch(args),2)
            analyze.assert_not_called()
        with patch.object(cli,'emit'),patch.object(cli,'configure_logging') as startup:
            self.assertEqual(cli.main(['--mode','sheet','--input','fixture.dxf','--batch','--uniform-scale','1.2','--sw-exe','SLDWORKS.exe']),2)
        startup.assert_not_called()

    def run_export(self,k,verified=True,bends=(0,)):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);source=root/'fixture.dxf';source.write_bytes(b'offline source fixture')
            analysis=NS(path=source,primitives=(),profiles=(),bend_lines=())
            job=SheetPartJob(0,bends,100,'sample')
            def generate(*args,**kwargs):
                path=args[6];path.write_bytes(b'offline part fixture')
                return NS(path=path,auto_bent=bool(bends),auto_bend_abandoned=False,auto_bend_attempts=1,
                    bend_count=len(bends),auto_bend_failed_count=0,cad_imported=False,bend_sketch_line_count=len(bends),
                    k_factor_readback=k,bend_allowance_verified=verified)
            with patch('batch_export._recycle_solidworks_if_heavy'),patch('batch_export.generate_sheet_metal_with_relief_retries',side_effect=generate) as native:
                result=_export_jobs(analysis,[(1,job)],root,4,1,90,False,BendAllowanceSpec(mode='k_factor',k_factor=.31),True,None)
            return result[0],native.call_args.kwargs

    def test_wrong_or_unverified_k_cannot_report_success(self):
        for k,verified in ((.5,True),(.31,False),(None,True)):
            result,_=self.run_export(k,verified)
            self.assertFalse(result.ok)
        result,_=self.run_export(.31);self.assertTrue(result.ok);self.assertEqual(result.k_factor_readback,.31)

    def test_flat_part_does_not_inherit_batch_bend_parameters(self):
        result,kwargs=self.run_export(.5,bends=())
        self.assertTrue(result.ok);self.assertIsNone(kwargs['bend_allowance'])
        self.assertIsNone(result.k_factor_readback);self.assertFalse(result.bend_allowance_verified)
