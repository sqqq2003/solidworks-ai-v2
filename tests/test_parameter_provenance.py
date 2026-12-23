from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
import sw_tool_cli
import ezdxf
from cad_analyzer import analyze_dxf
from sheet_metal_pipeline import build_plan


class ParameterProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / 'synthetic.dxf'
        doc = ezdxf.new('R2010')
        doc.units = ezdxf.units.MM
        doc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 80), (0, 80)], close=True)
        doc.saveas(self.source)
        self.analysis = analyze_dxf(self.source)

    def test_defaulted_parameters_recorded_and_placed_in_pending(self):
        plan = build_plan(self.analysis, thickness_mm=1.2, radius_mm=1.2,
                          angle_degrees=90.0, k_factor=0.44,
                          defaulted_parameters=('thickness_mm', 'radius_mm', 'angle_degrees'))
        self.assertEqual(plan['parameter_source'], 'cli_defaults_applied')
        self.assertEqual(plan['parameter_defaults_applied'], ['thickness_mm', 'radius_mm', 'angle_degrees'])
        for key in plan['parameter_defaults_applied']:
            self.assertIn(key, plan['pending'])
        self.assertEqual(plan['status'], 'pending')

    def test_fully_explicit_inputs_yield_explicit_operator_inputs(self):
        plan = build_plan(self.analysis, thickness_mm=2.0, radius_mm=1.5,
                          angle_degrees=90.0, k_factor=0.35, flip_direction=False)
        self.assertEqual(plan['parameter_source'], 'explicit_operator_inputs')
        self.assertEqual(plan['parameter_defaults_applied'], [])
        self.assertEqual(plan['pending'], [])
        self.assertEqual(plan['status'], 'ready_for_windows')

    def test_unknown_defaulted_parameter_raises_value_error(self):
        with self.assertRaisesRegex(ValueError, 'unknown defaulted parameter'):
            build_plan(self.analysis, thickness_mm=1.2, radius_mm=1.2,
                       angle_degrees=90.0, defaulted_parameters=('non_existent_param',))

    def test_cli_plan_never_fills_missing_parameters(self):
        for flags in ([], ['--thickness', '1.2', '--radius', '1.2', '--angle', '90', '--k-factor', '.25']):
            with self.subTest(flags=flags):
                args = sw_tool_cli.build_parser().parse_args(['--mode', 'sheet', '--input', str(self.source), '--plan-only', *flags])
                for _ in range(2):
                    with patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.generate_sheet_metal_with_relief_retries') as native:
                        rc = sw_tool_cli.run_sheet(args)
                    native.assert_not_called()
                    plan = emit.call_args.kwargs['plan']
                    self.assertEqual(plan['parameter_defaults_applied'], [])
                    self.assertEqual(plan['parameter_source'], 'explicit_operator_inputs')
                    self.assertEqual(rc, 0 if flags else 3)
                    self.assertEqual(set(plan['pending']), set() if flags else {'thickness_mm', 'radius_mm', 'angle_degrees', 'k_factor'})
                    if not flags:
                        for name, key in (('thickness', 'thickness_mm'), ('radius', 'radius_mm'), ('angle', 'angle_degrees')):
                            self.assertIsNone(getattr(args, name))
                            self.assertIsNone(plan['parameters'][key])

    def test_batch_cannot_override_read_only_flags_or_other_modes(self):
        for mode, flags in (('sheet', ['--plan-only']), ('sheet', ['--analyze-only']), ('roller', []), ('turned', [])):
            with self.subTest(mode=mode, flags=flags), patch('sw_tool_cli.run_sheet_batch') as batch, \
                 patch('sw_tool_cli.run_roller') as roller, patch('sw_tool_cli.run_turned') as turned, \
                 patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.configure_logging') as logging:
                rc = sw_tool_cli.main(['--mode', mode, '--input', str(self.source), '--batch', *flags])
                self.assertEqual(rc, 2)
                for runner in (batch, roller, turned, logging):
                    runner.assert_not_called()
                self.assertIn('未执行 CAD', emit.call_args.kwargs['message'])

    def test_missing_generation_parameters_refuse_before_owned_session(self):
        values = {'thickness': '2.5', 'radius': '1', 'angle': '90'}
        for missing in (set(values), {'thickness'}, {'radius'}, {'angle'}):
            for batch in (False, True):
                for suffix in ('.dxf', '.dwg'):
                    with self.subTest(missing=missing, batch=batch, suffix=suffix):
                        flags = [part for key, value in values.items() if key not in missing for part in ('--' + key, value)]
                        argv = ['--mode', 'sheet', '--input', str(self.source.with_suffix(suffix)),
                                '--sw-exe', str(self.source.parent / 'SLDWORKS.exe'), *flags]
                        if batch:
                            argv += ['--batch', '--batch-out-dir', str(self.source.parent / 'not-created')]
                        else:
                            argv += ['--out', str(self.source.with_suffix('.SLDPRT'))]
                        with patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.run_sheet') as single, \
                             patch('sw_tool_cli.run_sheet_batch') as many, patch('sw_owned_launch.owned_solidworks') as owned, \
                             patch('sw_session.run_on_task_sta') as sta:
                            self.assertEqual(sw_tool_cli.main(argv), 2)
                        for runner in (single, many, owned, sta):
                            runner.assert_not_called()
                        for key in missing:
                            self.assertIn('--' + key, emit.call_args.kwargs['message'])
                        self.assertFalse(emit.call_args.kwargs['cad_executed'])
                        self.assertFalse((self.source.parent / 'not-created').exists())
                        self.assertFalse(self.source.with_suffix('.SLDPRT').exists())

    def test_direct_runners_reject_missing_parameters_without_io(self):
        values = {'thickness': '2.5', 'radius': '1', 'angle': '90'}
        for missing in values:
            flags = [part for key, value in values.items() if key != missing for part in ('--' + key, value)]
            for runner in (sw_tool_cli.run_sheet, sw_tool_cli.run_sheet_batch):
                with self.subTest(missing=missing, runner=runner.__name__):
                    args = sw_tool_cli.build_parser().parse_args(['--mode', 'sheet', '--input', str(self.source),
                        '--out', str(self.source.with_suffix('.SLDPRT')), '--batch-out-dir', str(self.source.parent / 'not-created'), *flags])
                    with patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.analyze_cad_file') as analyze, \
                         patch('batch_export.export_all_sheet_parts') as many, patch('sw_tool_cli.generate_sheet_metal_with_relief_retries') as single:
                        self.assertEqual(runner(args), 2)
                    for operation in (analyze, many, single):
                        operation.assert_not_called()
                    self.assertIn('--' + missing, emit.call_args.kwargs['message'])
                    self.assertIsNone(getattr(args, missing))
                    self.assertFalse((self.source.parent / 'not-created').exists())

    def test_single_explicit_generation_preserves_values_and_k_gate(self):
        from solidworks_generator import GenerationResult
        args = sw_tool_cli.build_parser().parse_args(['--mode', 'sheet', '--input', str(self.source),
            '--out', str(self.source.with_suffix('.SLDPRT')), '--thickness', '2.5', '--radius', '1', '--angle', '80', '--k-factor', '.25'])
        result = GenerationResult(self.source.with_suffix('.SLDPRT'), 0, 0, 0, (0,)*6, (0,)*6,
                                  bend_allowance_verified=True, k_factor_readback=.25)
        with patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.generate_sheet_metal_with_relief_retries', return_value=result) as native:
            self.assertEqual(sw_tool_cli.run_sheet(args), 0)
        self.assertEqual(native.call_args.args[3:6], (2.5, 1.0, 80.0))
        self.assertEqual(native.call_args.kwargs['bend_allowance'].k_factor, .25)
        self.assertEqual(emit.call_args.kwargs['parameter_defaults_applied'], [])
        self.assertEqual(emit.call_args.kwargs['mechanical_acceptance'], 'unverified')

    def test_batch_explicit_generation_preserves_values(self):
        args = sw_tool_cli.build_parser().parse_args(['--mode', 'sheet', '--input', str(self.source), '--batch',
            '--batch-out-dir', str(self.source.parent / 'batch'), '--thickness', '2.5', '--radius', '1', '--angle', '80'])
        from batch_export import SheetPartResult,discover_sheet_parts
        item = SheetPartResult(job=discover_sheet_parts(self.analysis)[0],ok=True)
        with patch('sw_tool_cli.emit') as emit, patch('batch_export.export_all_sheet_parts', return_value=[item]) as native:
            self.assertEqual(sw_tool_cli.run_sheet_batch(args), 0)
        self.assertEqual(tuple(native.call_args.kwargs[key] for key in ('thickness_mm', 'radius_mm', 'angle_degrees')), (2.5, 1.0, 80.0))
        self.assertEqual(emit.call_args.kwargs['parameter_defaults_applied'], [])
        self.assertEqual(emit.call_args.kwargs['mechanical_acceptance'], 'unverified')

    def test_analysis_does_not_require_process_parameters(self):
        args = sw_tool_cli.build_parser().parse_args(['--mode', 'sheet', '--input', str(self.source), '--analyze-only'])
        with patch('sw_tool_cli.emit') as emit, patch('sw_tool_cli.generate_sheet_metal_with_relief_retries') as native:
            self.assertEqual(sw_tool_cli.run_sheet(args), 0)
        native.assert_not_called()
        self.assertEqual(emit.call_args.args[0], 'analysis')
        self.assertIsNone(args.thickness)
        self.assertIsNone(args.radius)
        self.assertIsNone(args.angle)


if __name__ == '__main__':
    unittest.main()
