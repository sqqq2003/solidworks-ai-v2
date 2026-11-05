"""API and assistant integration; no CAD or network calls."""
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]
from src.ai_gateway import Gateway, TOOLS
from ai_assistant.tools import call_readonly_tool, tool_definitions

class ParametricAPIIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        shutil.copyfile(ROOT/'examples/function-block.json',self.root/'rules.json')
        self.execute=Mock(side_effect=AssertionError('native execution forbidden'))
        self.gateway=Gateway(self.root,execute=self.execute)
        self.args={'rules':'rules.json','length':80,'width':30,'height':10}

    def test_gateway_exposes_source_bound_preview_without_cad(self):
        result=self.gateway.call('solidworks_preview_parameters',self.args)
        self.assertFalse(result['cad_executed']);self.assertFalse(result['native_write_allowed'])
        self.assertFalse(result['manufacturing_approved'])
        self.assertEqual(result['target_dimensions_mm']['length'],80)
        self.assertEqual(result['source_spec']['path'],str(self.root/'rules.json'))
        self.execute.assert_not_called()
        self.assertIn('solidworks_preview_parameters',{t['name'] for t in TOOLS})

    def test_workspace_escape_is_refused(self):
        for path in ('../outside.json',str(ROOT/'examples/function-block.json')):
            with self.subTest(path=path),self.assertRaises(ValueError):
                self.gateway.call('solidworks_preview_parameters',{**self.args,'rules':path})

    def test_unknown_fields_bad_inputs_and_invalid_dimensions_refused(self):
        for extra in ({'execute':True},{'inputs':[]},{'length':True},{'width':float('nan')}):
            with self.subTest(extra=extra),self.assertRaises(ValueError):
                self.gateway.call('solidworks_preview_parameters',{**self.args,**extra})
        self.execute.assert_not_called()

    def test_assistant_computes_functions_without_native_authority(self):
        spec=(ROOT/'examples/function-block.json').read_text(encoding='utf-8')
        result=call_readonly_tool('preview_parametric_functions',{'spec_json':spec,'inputs_json':'{}'})
        self.assertFalse(result['cad_executed']);self.assertFalse(result['native_write_allowed'])
        self.assertIn('preview_parametric_functions',{t['name'] for t in tool_definitions()})

    def test_assistant_rejects_bad_or_unbounded_payload(self):
        for spec,inputs in (('[]','{}'),('{}','[]'),('x'*24001,'{}')):
            with self.subTest(spec=spec[:10]),self.assertRaises(ValueError):
                call_readonly_tool('preview_parametric_functions',{'spec_json':spec,'inputs_json':inputs})

if __name__=='__main__':unittest.main()
