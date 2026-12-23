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

    def test_saved_missing_path_can_point_to_standard_library_candidate(self):
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root, library = base / 'order', base / 'standard'
            root.mkdir()
            library.mkdir()
            (root / '总装.SLDASM').write_bytes(b'assembly fixture')
            candidate = library / '脚杯.SLDPRT'
            candidate.write_bytes(b'library fixture')

            def mock_audit(_root, rows):
                rows[0]['reference_audit'] = {
                    'status': 'missing_references_detected', 'dependency_count': 1,
                    'missing_references': [{'name': '脚杯', 'path': str(base / 'old' / '脚杯.SLDPRT')}],
                }

            with patch('order_preflight._inspect_assembly_files', side_effect=mock_audit):
                report = inspect_order(root, check_native=True, standard_directory=library)
            audit = report['files'][0]['reference_audit']
            self.assertEqual(audit['missing_references'][0]['standard_library_candidates'], [str(candidate.resolve())])
            self.assertFalse(report['native_references_verified'])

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

class OrderRelinkPlanTests(unittest.TestCase):
    def test_links_through_audited_subassembly_but_skips_unrelated_assembly(self):
        from cad_checkpoint import digest_file
        from order_relink import propose_order_relink

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / 'order'
            root.mkdir()
            main, weldment, unrelated, tube = (root / name for name in
                                               ('总装.SLDASM', '焊件.SLDASM', '未使用.SLDASM', '方管.SLDPRT'))
            for file in (main, weldment, unrelated, tube):
                file.write_bytes(file.name.encode('utf-8'))

            def audited(owner, missing, candidate):
                return {'path': str(owner), 'source_sha256': digest_file(owner),
                        'reference_audit': {'assembly_path': str(owner), 'dependency_count': 1,
                            'present_references': [],
                            'missing_references': [{'path': str(missing),
                                'same_name_candidates': [str(candidate)]}]}}

            old_weld = base / 'old' / weldment.name
            old_tube = base / 'old' / tube.name
            primary = audited(main, old_weld, weldment)
            report = {'order_folder': str(root), 'files': [
                primary, audited(weldment, old_tube, tube),
                audited(unrelated, base / 'others' / tube.name, tube)]}
            plan = propose_order_relink(report, primary)
            self.assertEqual(set(plan['audited_assemblies']), {str(main), str(weldment)})
            self.assertEqual(set(plan['candidates']), {str(path).casefold() for path in (old_weld, old_tube)})
            self.assertEqual(plan['candidates'][str(old_tube).casefold()]['owners'], [str(weldment)])
            self.assertFalse(plan['unresolved'])
