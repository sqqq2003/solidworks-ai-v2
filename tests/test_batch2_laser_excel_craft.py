# -*- coding: utf-8 -*-
"""Batch 2 离线验证：本厂工艺参数持久化、整机按板厚激光 DXF 导出、Excel/CSV 汇总与车间打包联动。"""

from __future__ import annotations

import builtins
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad_checkpoint import digest_file


class Batch2LaserExcelCraftTests(unittest.TestCase):
    def test_factory_craft_settings_defaults_save_match_export_and_immutable_base(self) -> None:
        from factory_craft_settings import (
            DEFAULT_RULES_JSON,
            default_craft_config,
            export_craft_config_file,
            import_craft_config_file,
            load_craft_config,
            match_craft_bend_rule,
            reset_craft_config,
            save_craft_config,
            validate_craft_config,
        )
        import user_settings

        base_sha_before = digest_file(DEFAULT_RULES_JSON)
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / 'settings.json'
            cfg_path.write_text(json.dumps({'workbench': {'sw_exe': 'C:/fake/SLDWORKS.exe'}}, ensure_ascii=False), encoding='utf-8')
            with patch.object(user_settings, 'settings_path', return_value=cfg_path):
                dflt = default_craft_config()
                self.assertEqual([float(r['thickness_mm']) for r in dflt['bend_rules']], [2.0, 3.0, 4.0])
                self.assertEqual([float(r['deduction_mm']) for r in dflt['bend_rules']], [3.3, 5.0, 6.8])

                m3 = match_craft_bend_rule(3.0, 1.0, 90.0)
                self.assertTrue(m3['matched'] and m3['confirmed'])
                self.assertAlmostEqual(m3['deduction_mm'], 5.0)

                m5 = match_craft_bend_rule(5.0, 1.0, 90.0)
                self.assertFalse(m5['matched'])
                self.assertEqual(m5['status'], 'pending_confirmation')

                custom = default_craft_config()
                custom['bend_rules'].append({
                    'id': 'factory-t5-r1-a90',
                    'material': '本厂固定工艺',
                    'process': '本厂-R1-90度-每弯扣除',
                    'thickness_mm': 5,
                    'radius_mm': 1,
                    'angle_degrees': 90,
                    'deduction_mm': 8.5,
                    'direction': 'both',
                    'position': 'centerline',
                    'per_bend': True,
                    'source': '测试新增5mm规则',
                    'confirmed': True,
                })
                custom['export_prefs']['bar_stock_length_mm'] = 4000
                saved = save_craft_config(custom)
                self.assertEqual(len(saved['bend_rules']), 4)

                # Other keys in settings.json preserved
                raw_disk = json.loads(cfg_path.read_text(encoding='utf-8'))
                self.assertEqual(raw_disk['workbench']['sw_exe'], 'C:/fake/SLDWORKS.exe')

                reloaded = load_craft_config()
                self.assertEqual(float(reloaded['export_prefs']['bar_stock_length_mm']), 4000.0)
                m5_after = match_craft_bend_rule(5.0, 1.0, 90.0)
                self.assertTrue(m5_after['matched'])
                self.assertAlmostEqual(m5_after['deduction_mm'], 8.5)

                with self.assertRaises(ValueError):
                    validate_craft_config({**custom, 'export_prefs': {**custom['export_prefs'], 'filename_pattern': 'bad.dxf'}})
                with self.assertRaises(ValueError):
                    bad_rule = {**custom['bend_rules'][0], 'thickness_mm': True}
                    validate_craft_config({**custom, 'bend_rules': [bad_rule]})

                shared_json = Path(tmp) / 'shared_craft.json'
                export_craft_config_file(shared_json, saved)
                reset_cfg = reset_craft_config()
                self.assertEqual(len(reset_cfg['bend_rules']), 3)
                imported = import_craft_config_file(shared_json)
                self.assertEqual(len(imported['bend_rules']), 4)

        self.assertEqual(digest_file(DEFAULT_RULES_JSON), base_sha_before)

    def test_excel_summary_export_xlsx_and_csv_fallback(self) -> None:
        from excel_summary_export import build_summary_tables, export_excel_summary

        five_manifest = {
            'schema_version': 1,
            'kind': 'company_five_sheets',
            'order': 'ORD-XLS',
            'revision': 'R02',
            'bom': [
                {'no': 1, 'name': '无动力滚筒', 'spec': '%%C50-794mm（镀锌）', 'qty': 10, 'remark': '外购件'},
                {'no': 2, 'name': '槽钢侧板', 'spec': '电泳 L1000', 'qty': 2, 'remark': '加工件'},
                {'no': 3, 'name': '40-60方管带孔', 'spec': '714mm / 3.0mm厚', 'qty': 2, 'remark': '加工件'},
            ],
            'xialiao': {
                'title': '40-60方管-3.0mm厚下料',
                'tubes': [{'label': '3：714mm  X 2 支', 'len': 714, 'qty': 2}],
            },
            'banjin': {'thickness_mm': 4, 'material_text': '碳钢板  4 mm'},
        }
        laser_manifest = {
            'schema_version': 1,
            'kind': 'assembly_laser_export',
            'sheet_parts': [
                {
                    'name': '槽钢侧板',
                    'thickness_mm': 4.0,
                    'thickness_tag': '4T',
                    'flat_length_mm': 1000.0,
                    'flat_width_mm': 160.0,
                    'bend_count': 2,
                    'unit_qty': 2,
                    'mass_kg': 4.95,
                    'material': 'Q235B',
                    'dxf_relpath': '4T/4T-槽钢侧板-x2.dxf',
                    'bend_rule': {'label': 'R1/90° BD=6.8mm (已确认)'},
                    'audit': {'status': 'pass_pending_engineering_review'},
                },
                {
                    'name': '连接件-3',
                    'thickness_mm': 2.0,
                    'thickness_tag': '2T',
                    'flat_length_mm': 130.0,
                    'flat_width_mm': 40.0,
                    'bend_count': 0,
                    'unit_qty': 2,
                    'mass_kg': 0.08,
                    'material': 'Q235B',
                    'dxf_relpath': '2T/2T-连接件-3-x2.dxf',
                    'bend_rule': {'label': 'R1/90° BD=3.3mm (已确认)'},
                    'audit': {'status': 'pass_pending_engineering_review'},
                },
            ],
            'non_sheet_parts': [],
        }

        tables = build_summary_tables(
            five_sheets_manifest=five_manifest,
            laser_manifest=laser_manifest,
            sets_qty=3,
            order='ORD-XLS',
            revision='R02',
        )
        self.assertEqual(tables['bom_rows'][0]['spec'], 'Ø50-794mm（镀锌）')
        self.assertAlmostEqual(tables['bom_rows'][1]['unit_weight_kg'], 4.95)
        self.assertEqual(tables['bom_rows'][1]['total_qty'], 6)
        self.assertEqual(len(tables['thickness_subtotals']), 2)
        self.assertEqual(tables['tube_rows'][0]['total_pcs'], 6)
        self.assertEqual(tables['purchased_rows'][0]['total_qty'], 30)

        with tempfile.TemporaryDirectory() as tmp:
            if importlib.util.find_spec('openpyxl') is not None:
                import openpyxl

                xlsx_path = Path(tmp) / 'summary.xlsx'
                res = export_excel_summary(
                    xlsx_path,
                    five_sheets_manifest=five_manifest,
                    laser_manifest=laser_manifest,
                    sets_qty=3,
                    order='ORD-XLS',
                    revision='R02',
                )
                self.assertEqual(res['format'], 'xlsx')
                self.assertFalse(res['production_approved'])
                self.assertTrue(xlsx_path.is_file())

                wb = openpyxl.load_workbook(str(xlsx_path), data_only=False)
                self.assertEqual(wb.sheetnames, ['总BOM明细', '钣金激光下料', '型材方管下料', '外购标准件采购'])
                self.assertEqual(wb['总BOM明细']['G2'].value, '=E2*F2')
                self.assertIn('SUM(', str(wb['总BOM明细']['G5'].value))
                self.assertIn('ROUNDUP(', str(wb['型材方管下料']['J2'].value))
                self.assertEqual(wb['总BOM明细']['C2'].value, 'Ø50-794mm（镀锌）')

            # CSV fallback when openpyxl is unavailable
            orig_import = builtins.__import__

            def _fake_import(name, globals=None, locals=None, fromlist=(), level=0):
                if name == 'openpyxl' or str(name).startswith('openpyxl.'):
                    raise ImportError('simulated missing openpyxl')
                return orig_import(name, globals, locals, fromlist, level)

            csv_target = Path(tmp) / 'fallback.xlsx'
            with patch('builtins.__import__', side_effect=_fake_import):
                res_csv = export_excel_summary(
                    csv_target,
                    five_sheets_manifest=five_manifest,
                    laser_manifest=laser_manifest,
                    sets_qty=2,
                    order='ORD-CSV',
                    revision='R01',
                )
            self.assertEqual(res_csv['format'], 'csv_fallback')
            self.assertFalse(res_csv['production_approved'])
            self.assertEqual(len(res_csv['csv_files']), 4)
            for item in res_csv['csv_files']:
                self.assertTrue(Path(item['path']).is_file())

    def test_assembly_laser_export_offline_fixture_and_workshop_package(self) -> None:
        from assembly_laser_export import export_assembly_laser_dxfs
        from ui.pages.drawing_delivery_page import scan_workshop_source
        from workshop_delivery import build_workshop_package
        from workshop_manifest import collect_workshop_manifest

        fixture = {
            'configuration': '默认',
            'assembly_path': 'C:/mock/总装.SLDASM',
            'assembly_sha256': 'a' * 64,
            'parts': [
                {'name': '两侧挡板', 'is_sheet_metal': True, 'thickness_mm': 4.0, 'radius_mm': 1.0, 'flat_length_mm': 1000.0, 'flat_width_mm': 220.0, 'bend_count': 2, 'unit_qty': 2},
                {'name': '连接件-2', 'is_sheet_metal': True, 'thickness_mm': 3.0, 'radius_mm': 1.0, 'flat_length_mm': 180.0, 'flat_width_mm': 80.0, 'bend_count': 1, 'unit_qty': 4},
                {'name': '垫片', 'is_sheet_metal': True, 'thickness_mm': 2.0, 'radius_mm': 1.0, 'flat_length_mm': 60.0, 'flat_width_mm': 35.0, 'bend_count': 0, 'unit_qty': 4},
                {'name': '504方管', 'is_sheet_metal': False, 'unit_qty': 4, 'bounds_sorted_mm': [40.0, 60.0, 504.0]},
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'laser_out'
            manifest = export_assembly_laser_dxfs(
                None,
                out_dir,
                sets_qty=2,
                order='ORD-L2',
                revision='R01',
                render_preview=False,
                offline_fixture=fixture,
            )
            self.assertFalse(manifest['production_approved'])
            self.assertEqual(manifest['status'], 'review_required')
            self.assertEqual(set(manifest['thickness_groups'].keys()), {'2T', '3T', '4T'})
            self.assertTrue((out_dir / '4T' / '4T-两侧挡板-x2.dxf').is_file())
            self.assertTrue((out_dir / '4T' / '4T-两侧挡板-x2-折弯参考.dxf').is_file())
            self.assertTrue((out_dir / '3T' / '3T-连接件-2-x4.dxf').is_file())
            self.assertTrue((out_dir / '2T' / '2T-垫片-x4.dxf').is_file())
            self.assertFalse((out_dir / '2T' / '2T-垫片-x4-折弯参考.dxf').exists())
            xl_fmt = manifest['excel_summary']['format']
            if xl_fmt == 'xlsx':
                self.assertTrue((out_dir / '采购与下料汇总.xlsx').is_file())
            else:
                self.assertEqual(xl_fmt, 'csv_fallback')
                csv_dir = out_dir / '采购与下料汇总_csv'
                self.assertTrue(csv_dir.is_dir())
                self.assertEqual(len(list(csv_dir.glob('*.csv'))), 4)
            self.assertTrue((out_dir / 'laser_export_manifest.json').is_file())

            scanned = scan_workshop_source(out_dir)
            self.assertEqual(len(scanned['reports']), 1)
            self.assertEqual(scanned['cut_lists'], [])

            ws_manifest = collect_workshop_manifest(
                scanned['source_root'],
                order='ORD-L2',
                revision='R01',
                reports=scanned['reports'],
                cut_lists=scanned['cut_lists'],
            )
            pkg = build_workshop_package(ws_manifest, out_dir, Path(tmp) / 'pkg_dest')
            self.assertFalse(pkg['production_approved'])
            # 3 cutting DXFs + 2 bend_reference DXFs + (1 Excel workbook or 4 CSV sheets)
            expected_files = 6 if xl_fmt == 'xlsx' else 9
            self.assertEqual(pkg['counts']['files'], expected_files)


if __name__ == '__main__':
    unittest.main()
