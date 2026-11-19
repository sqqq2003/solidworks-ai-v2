import hashlib
from pathlib import Path
import tempfile
import unittest

from factory_part_templates import list_part_templates, register_part_template, require_current_template


class FactoryPartTemplateTests(unittest.TestCase):
    def test_reuse_preserves_binding_and_refuses_changed_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / '原件.SLDPRT'
            source.write_bytes(b'baseline for test')
            library = root / 'templates'
            preview = {'source': str(source), 'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                       'configuration': '默认', 'candidates': {'D1@拉伸': 640}}
            params = dict(name='650H方管', revision='01', preview=preview, dimension='D1@拉伸', policy='孔组保持居中')
            register_part_template(library, **params)
            with self.assertRaises(FileExistsError):
                register_part_template(library, **params)
            entry, = list_part_templates(library)
            self.assertEqual(entry['configuration'], '默认')
            self.assertEqual(require_current_template(entry), source.resolve())
            source.write_bytes(b'changed version')
            with self.assertRaisesRegex(ValueError, '移动或修改'):
                require_current_template(entry)
