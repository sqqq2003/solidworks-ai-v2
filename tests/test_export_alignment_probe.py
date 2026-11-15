from contextlib import contextmanager
import json
from pathlib import Path
import tempfile
import unittest
import ezdxf
from export_alignment_probe import run_single_probe


class ProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source=self.root/'source.SLDPRT';self.source.write_bytes(b'synthetic-not-native')

    def driver(self,fail=False,write=True,cleanup_error=False):
        @contextmanager
        def session(model,exe,result):
            try:
                def export(target,*args):
                    if write:
                        d=ezdxf.new();d.units=4;d.modelspace().add_lwpolyline([(0,0),(80,0),(80,40),(0,40)],close=True);d.saveas(target)
                    if fail:raise RuntimeError('synthetic COM fault')
                    return True
                yield export
                if cleanup_error:raise RuntimeError('synthetic cleanup fault')
            finally:result['session_after_context']={'scope':'fake_session_ended'}
        return session

    def test_output_written_before_fault_is_recorded_but_not_success(self):
        r=run_single_probe(self.source,self.root/'run','xflip','fake.exe',driver_context=self.driver(fail=True))
        self.assertEqual(r['export_calls'],1);self.assertEqual(r['status'],'native_probe_failed')
        self.assertTrue(r['output_exists']);self.assertIn('output_readonly',r)
        self.assertIn('session_after_context',r);self.assertTrue(r['source_unchanged'])
        self.assertNotIn('api_return',r)

    def test_clean_return_and_context_exit_recorded_independently(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver())
        self.assertEqual(r['status'],'api_returned_true');self.assertFalse(r['native_api_transform_verified'])
        self.assertEqual(json.loads((self.root/'run/result.json').read_text(encoding='utf-8'))['session_after_context']['scope'],'fake_session_ended')

    def test_cleanup_failure_is_not_swallowed(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver(cleanup_error=True))
        self.assertTrue(r['api_return']);self.assertEqual(r['status'],'native_probe_failed');self.assertIn('cleanup',r['error'])
        self.assertEqual(r['failure_phase'],'session_cleanup')

    def test_existing_output_and_unknown_variants_refuse_without_calls(self):
        folder=self.root/'run';folder.mkdir();(folder/'keep.txt').write_bytes(b'keep')
        with self.assertRaises(FileExistsError):run_single_probe(self.source,folder,'default','fake.exe',driver_context=self.driver())
        with self.assertRaises(ValueError):run_single_probe(self.source,self.root/'new','unknown','fake.exe',driver_context=self.driver())
        self.assertFalse((self.root/'new').exists());self.assertEqual((folder/'keep.txt').read_bytes(),b'keep')

    def test_fault_without_output_is_distinct(self):
        r=run_single_probe(self.source,self.root/'run','default','fake.exe',driver_context=self.driver(fail=True,write=False))
        self.assertFalse(r['output_exists']);self.assertNotIn('output_readonly',r)
