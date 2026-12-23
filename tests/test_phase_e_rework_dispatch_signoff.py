# -*- coding: utf-8 -*-
"""Phase E 测试：改版仅变更补下料包、可打印外协发包单 HTML、工程师签认封存与篡改检测。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_test_workbench(test_case: unittest.TestCase, tmp_base: Path):
    import gc
    import tkinter as tk
    import user_settings
    from desktop_ui import Workbench

    cfg_file = tmp_base / 'settings.json'
    patcher = patch.object(user_settings, 'settings_path', return_value=cfg_file)
    patcher.start()
    test_case.addCleanup(patcher.stop)

    gc.collect()
    root = tk.Tk()
    root.withdraw()
    view = Workbench(root)
    root.update()

    def _cleanup():
        try:
            delivery = getattr(view, 'pages', {}).get('delivery')
            if delivery is not None:
                delivery._preview_photo = None
                delivery._preview_modal_photo = None
            view.close()
        except Exception:
            try:
                root.destroy()
            except Exception:
                pass
        gc.collect()

    test_case.addCleanup(_cleanup)
    return view


class DeltaReworkPackageTests(unittest.TestCase):
    def test_delta_rework_copies_only_added_or_modified_dxfs_and_flags_obsolete(self):
        from delivery_revision_diff import build_delta_rework_package

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            old_dir = base / 'R01'
            new_dir = base / 'R02'
            for d in (old_dir / '4T', new_dir / '4T', new_dir / '2T'):
                d.mkdir(parents=True)

            # 创建真实 DXF 假文件并计算 SHA256
            keep_old = old_dir / '4T' / '4T-不变侧板.dxf'
            keep_new = new_dir / '4T' / '4T-不变侧板.dxf'
            mod_old = old_dir / '4T' / '4T-改动横梁.dxf'
            mod_new = new_dir / '4T' / '4T-改动横梁.dxf'
            del_old = old_dir / '4T' / '4T-已删废板.dxf'
            add_new = new_dir / '2T' / '2T-新增护罩.dxf'

            keep_old.write_text('0\nEOF\n;keep\n', encoding='utf-8')
            keep_new.write_text('0\nEOF\n;keep\n', encoding='utf-8')
            mod_old.write_text('0\nEOF\n;old\n', encoding='utf-8')
            mod_new.write_text('0\nEOF\n;new_longer\n', encoding='utf-8')
            del_old.write_text('0\nEOF\n;deleted\n', encoding='utf-8')
            add_new.write_text('0\nEOF\n;added\n', encoding='utf-8')

            (old_dir / 'laser_export_manifest.json').write_text(json.dumps({
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'revision': 'R01',
                'sheet_parts': [
                    {'name': '不变侧板', 'thickness_mm': 4.0, 'flat_length_mm': 800.0, 'flat_width_mm': 120.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '4T/4T-不变侧板.dxf', 'dxf_sha256': _sha256(keep_old)},
                    {'name': '改动横梁', 'thickness_mm': 4.0, 'flat_length_mm': 500.0, 'flat_width_mm': 80.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_relpath': '4T/4T-改动横梁.dxf', 'dxf_sha256': _sha256(mod_old)},
                    {'name': '已删废板', 'thickness_mm': 4.0, 'flat_length_mm': 200.0, 'flat_width_mm': 60.0, 'bend_count': 0, 'unit_qty': 1, 'dxf_relpath': '4T/4T-已删废板.dxf', 'dxf_sha256': _sha256(del_old)},
                ],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')

            (new_dir / 'laser_export_manifest.json').write_text(json.dumps({
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'revision': 'R02',
                'sheet_parts': [
                    {'name': '不变侧板', 'thickness_mm': 4.0, 'flat_length_mm': 800.0, 'flat_width_mm': 120.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '4T/4T-不变侧板.dxf', 'dxf_sha256': _sha256(keep_new)},
                    {'name': '改动横梁', 'thickness_mm': 4.0, 'flat_length_mm': 620.0, 'flat_width_mm': 80.0, 'bend_count': 1, 'unit_qty': 2, 'dxf_relpath': '4T/4T-改动横梁.dxf', 'dxf_sha256': _sha256(mod_new)},
                    {'name': '新增护罩', 'thickness_mm': 2.0, 'flat_length_mm': 300.0, 'flat_width_mm': 150.0, 'bend_count': 2, 'unit_qty': 1, 'dxf_relpath': '2T/2T-新增护罩.dxf', 'dxf_sha256': _sha256(add_new)},
                ],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')

            rework_dir = base / 'R02_rework_only'
            rep = build_delta_rework_package(old_dir, new_dir, rework_dir, order='ORD-55', new_revision='R02')
            self.assertFalse(rep['production_approved'])
            self.assertEqual(rep['copied_dxf_count'], 2)
            self.assertGreaterEqual(rep['obsolete_part_count'], 1)
            self.assertTrue((rework_dir / '01_新增与重切激光DXF' / '4T' / '4T-改动横梁.dxf').is_file())
            self.assertTrue((rework_dir / '01_新增与重切激光DXF' / '2T' / '2T-新增护罩.dxf').is_file())
            self.assertFalse((rework_dir / '01_新增与重切激光DXF' / '4T' / '4T-不变侧板.dxf').exists())
            obs_text = (rework_dir / '废止停切件清单.md').read_text(encoding='utf-8')
            self.assertIn('已删废板', obs_text)


class OutsourcingDispatchAndSignoffTests(unittest.TestCase):
    def test_html_dispatch_card_signoff_validation_and_tamper_detection(self):
        from outsourcing_dispatch_sheet import (
            generate_outsourcing_dispatch_html,
            record_engineering_release_signoff,
            verify_release_signoff,
        )

        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / 'delivery_pack'
            pkg.mkdir()
            dxf_f = pkg / '4T-侧板.dxf'
            dxf_f.write_text('0\nEOF\n', encoding='utf-8')
            (pkg / 'laser_export_manifest.json').write_text(json.dumps({
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'order': 'ORD-HTML',
                'revision': 'R01',
                'sheet_parts': [
                    {'name': '侧板', 'material': '碳钢板 (Q235B)', 'thickness_mm': 4.0, 'flat_length_mm': 900.0, 'flat_width_mm': 150.0, 'bend_count': 2, 'unit_qty': 2, 'dxf_relpath': '4T-侧板.dxf'},
                ],
                'non_sheet_parts': [],
            }, ensure_ascii=False), encoding='utf-8')

            res_html = generate_outsourcing_dispatch_html(pkg, sets_qty=3)
            self.assertFalse(res_html['production_approved'])
            html_path = Path(res_html['html_path'])
            self.assertTrue(html_path.is_file())
            content = html_path.read_text(encoding='utf-8')
            self.assertIn('ORD-HTML', content)
            self.assertIn('production_approved = False', content)
            self.assertIn('侧板', content)

            # 缺失签认人或未全勾核对项时拒绝签发
            with self.assertRaises(ValueError):
                record_engineering_release_signoff(pkg, reviewer_name='', checklist_confirmed={
                    'geometry_checked': True, 'bend_rules_checked': True, 'bom_checked': True, 'drawings_checked': True,
                })
            with self.assertRaises(ValueError):
                record_engineering_release_signoff(pkg, reviewer_name='张工', checklist_confirmed={
                    'geometry_checked': True, 'bend_rules_checked': False, 'bom_checked': True, 'drawings_checked': True,
                })

            rec = record_engineering_release_signoff(
                pkg,
                reviewer_name='张工',
                checklist_confirmed={
                    'geometry_checked': True, 'bend_rules_checked': True, 'bom_checked': True, 'drawings_checked': True,
                },
                notes='现场核对无误',
            )
            self.assertEqual(rec['reviewer_name'], '张工')
            self.assertEqual(rec['human_release_decision'], 'approved_by_reviewer')
            self.assertGreaterEqual(rec['file_count'], 3)

            ver_ok = verify_release_signoff(pkg)
            self.assertTrue(ver_ok['intact'])

            # 篡改 DXF 后校验必须报错检测出来
            dxf_f.write_text('0\nEOF\n;tampered\n', encoding='utf-8')
            ver_bad = verify_release_signoff(pkg)
            self.assertFalse(ver_bad['intact'])
            self.assertEqual(ver_bad['tampered_files'][0]['relpath'], '4T-侧板.dxf')

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_delivery_page_signoff_dialog_smoke(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)
            dp = view.switch_page('delivery')
            dp.switch_delivery_tab('workshop')
            pkg = base / 'pkg_ui'
            pkg.mkdir()
            (pkg / 'manifest.json').write_text('{}', encoding='utf-8')
            dp._last_package_dir = str(pkg)
            dp.open_release_signoff_dialog()
            view.root.update()


if __name__ == '__main__':
    unittest.main()
