from pathlib import Path
import tempfile
import unittest

import ezdxf

from order_preflight import inspect_order


class OrderPreflightTests(unittest.TestCase):
    def test_inventory_preserves_originals_and_keeps_unlinked_dwg_in_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('钣金', '方管', '总装'):
                (root / name).mkdir()
            (root / '方管' / '640.SLDPRT').write_bytes(b'inventory fixture')
            (root / '总装' / '总装.SLDASM').write_bytes(b'inventory fixture')
            dwg = root / '板件.dwg'
            dwg.write_bytes(b'read only')
            r = inspect_order(root)
            self.assertEqual(r['format_counts'], {'dwg': 1, 'part': 1, 'assembly': 1})
            self.assertEqual(r['folder_category_counts'], {'tube': 1, 'assembly': 1})
            self.assertEqual(r['review_count'], 2)
            self.assertFalse(r['native_references_verified'])
            self.assertEqual(dwg.read_bytes(), b'read only')

    def test_converted_dxf_can_locate_unbound_weld_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root, converted = base / 'order', base / 'converted'
            root.mkdir()
            converted.mkdir()
            (root / '板件.dwg').write_bytes(b'dwg fixture')
            drawing = ezdxf.new()
            drawing.units = 4
            drawing.modelspace().add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
            note = drawing.modelspace().add_mtext('打码焊接线，不用折弯', dxfattribs={'insert': (100, 10)})
            filename = converted / '板件.dxf'
            drawing.saveas(filename)
            r = inspect_order(root, converted)
            row, = r['files']
            self.assertEqual(row['preview_dxf'], str(filename.resolve()))
            self.assertEqual(row['notes'][0]['handle'], note.dxf.handle)
            self.assertEqual(row['status'], 'needs_review')
            self.assertFalse(r['production_approved'])
