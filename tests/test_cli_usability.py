import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'work')]
from app_logging import configure_utf8_streams, project_version
import project


class CLIUsabilityTests(unittest.TestCase):
    def run_cli(self, *args):
        env = dict(os.environ, PYTHONIOENCODING='gbk', PYTHONUTF8='0')
        return subprocess.run([sys.executable, '-B', *args], cwd=ROOT, env=env,
                              capture_output=True, timeout=45)

    def test_ql_list_points_to_actual_worker_not_project_batch(self):
        proc = self.run_cli('work/project.py', 'ql', '--config', 'examples/ql5050px_pipeline.json')
        self.assertEqual(proc.returncode, 1)
        message = json.loads(proc.stdout.decode('utf-8'))['error']
        self.assertIn('examples/ql5050px_worker.py', message)
        self.assertIn('examples/ql5050px_unified_config.json', message)
        self.assertNotIn(b'Traceback', proc.stderr)

    def test_ql_library_rejects_non_object_config(self):
        from ql5050px.workflow import machine_plan
        for value in ([], None, 'wrong', 10, True):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'JSON object'):
                machine_plan(value)

    def test_batch_invalid_shapes_return_json_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'jobs.json'
            for value in ([], None, {'schema_version': 1, 'jobs': {}}, {'schema_version': 1, 'jobs': [None]}):
                with self.subTest(value=value):
                    path.write_text(json.dumps(value), encoding='utf-8')
                    proc = self.run_cli('work/project.py', 'batch', str(path))
                    self.assertEqual(proc.returncode, 1)
                    self.assertEqual(json.loads(proc.stdout.decode('utf-8'))['status'], 'failed')
                    self.assertNotIn(b'Traceback', proc.stderr)

    def test_missing_batch_manifest_gives_smoke_instruction(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / '不存在' / 'jobs.json'
            proc = self.run_cli('work/project.py', 'batch', str(path))
        message = json.loads(proc.stdout.decode('utf-8'))['error']
        self.assertIn(path.as_posix(), message)
        self.assertIn('python examples/project_smoke.py', message)
        self.assertNotIn('Errno', message)
        self.assertEqual(proc.returncode, 1)

    def test_help_is_utf8_even_with_gbk_environment(self):
        for command, expected in ((['work/project.py', '--help'], '退出码说明'),
                                  (['work/project.py', 'batch', '--help'], 'examples/project_smoke.py'),
                                  (['work/project.py', 'ql', '--help'], '工作流动作'),
                                  (['src/sw_tool_cli.py', '--help'], '钣金'),
                                  (['app.py', '--help'], '旧版项目工作台'),
                                  (['-m', 'src.a01_parametric.cli', '--help'], '参数化改型'),
                                  (['work/run_cloud_tests.py', '--help'], '模拟测试证据目录')):
            with self.subTest(command=command):
                proc = self.run_cli(*command)
                self.assertEqual(proc.returncode, 0, proc.stderr.decode('utf-8', errors='replace'))
                self.assertIn(expected, proc.stdout.decode('utf-8'))

    def test_doctor_summary_keeps_json_and_acceptance_boundaries(self):
        proc = self.run_cli('work/project.py', 'doctor')
        report = json.loads(proc.stdout.decode('utf-8'))
        self.assertEqual(proc.returncode, 0)
        self.assertIn('WARN:', report['summary'])
        self.assertIn('不能生产放行', report['summary'])
        self.assertFalse(report['cad_executed'])
        self.assertFalse(report['sw_started'])
        self.assertFalse(report['desktop_display_tested'])
        self.assertIn(report['summary'], proc.stderr.decode('utf-8'))

    def test_doctor_missing_dependency_is_warn_not_pass(self):
        report = dict(ezdxf_available=False, tkinter_available=True)
        with patch.object(sys, 'argv', ['project.py', 'doctor']), patch('project.doctor', return_value=report), \
             patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', new_callable=io.StringIO):
            self.assertEqual(project.main(), 0)
        self.assertTrue(json.loads(out.getvalue())['summary'].startswith('WARN: 缺少依赖 ezdxf'))

    def test_versions_follow_checkout_instead_of_constant(self):
        expected = project_version(ROOT)
        for entry in ('work/project.py', 'src/sw_tool_cli.py'):
            proc = self.run_cli(entry, '--version')
            self.assertEqual(proc.returncode, 0)
            self.assertIn(expected, proc.stdout.decode('utf-8'))

    def test_version_uses_actual_git_output(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / '.git').mkdir()
            for revision in ('fixture-one-dirty', 'fixture-two'):
                with patch('app_logging.subprocess.run', return_value=subprocess.CompletedProcess([], 0, revision + '\n')) as run:
                    self.assertEqual(project_version(directory), 'SolidWorks AI V2 @ ' + revision)
                    self.assertEqual(run.call_args.kwargs['cwd'], Path(directory))

    def test_version_outside_checkout_is_explicitly_unknown_or_handoff(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertIn('unknown', project_version(directory))
            path = Path(directory) / 'HANDOFF.json'
            path.write_text(json.dumps({'revision': 'fixture-rev', 'tracked_workspace_dirty': True}), encoding='utf-8')
            self.assertIn('fixture-rev-dirty (handoff)', project_version(directory))
            path.write_text('[]', encoding='utf-8')
            self.assertIn('unknown', project_version(directory))

    def test_utf8_configuration_keeps_capture_streams_usable(self):
        with patch('sys.stdout', new_callable=io.StringIO) as out, patch('sys.stderr', new_callable=io.StringIO):
            configure_utf8_streams()
            print('中文')
            self.assertEqual(out.getvalue(), '中文\n')


if __name__ == '__main__':
    unittest.main()
