# -*- coding: utf-8 -*-
"""Batch 3 离线验证：可控 SW 复用选择、实机展开嵌套回公司钣金图、安全副本批量自定义属性读写。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from cad_checkpoint import digest_file


class Batch3LiveBanjinPropsWarmTests(unittest.TestCase):
    def test_select_sw_session_routes_isolated_vs_warm_reuse(self) -> None:
        import sw_owned_launch

        with patch.object(sw_owned_launch, 'owned_solidworks', return_value='OWNED') as m_owned, \
             patch.object(sw_owned_launch, 'sheet_batch_session', return_value='REUSE') as m_reuse:
            r1 = sw_owned_launch.select_sw_session('D:/SW/SLDWORKS.exe', reuse_existing=False)
            r2 = sw_owned_launch.select_sw_session('D:/SW/SLDWORKS.exe', reuse_existing=True)

        self.assertEqual(r1, 'OWNED')
        self.assertEqual(r2, 'REUSE')
        m_owned.assert_called_once()
        m_reuse.assert_called_once()

    def test_import_live_banjin_from_laser_replaces_template_with_red_bend_lines(self) -> None:
        from five_sheet_drawing import detect_default_template_dir, generate_five_sheets

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        before_master = digest_file(tpl_dir / 'reference_写全.dxf')
        before_banjin = digest_file(tpl_dir / 'banjin_template.dxf')

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            laser_dir = tpath / 'laser'
            (laser_dir / '4T').mkdir(parents=True)
            (laser_dir / '2T').mkdir(parents=True)

            # 4T 折弯件含实线外轮廓 + HIDDEN 折弯线
            cut4 = laser_dir / '4T' / '4T-侧板-x2.dxf'
            ref4 = laser_dir / '4T' / '4T-侧板-x2-折弯参考.dxf'
            for fp, with_bend in ((cut4, False), (ref4, True)):
                doc = ezdxf.new('R2007')
                doc.units = 4
                doc.linetypes.add('HIDDEN', pattern=[20.0, 10.0, -5.0])
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (1000, 0), (1000, 140), (0, 140)], close=True)
                msp.add_circle((100, 70), 6)
                if with_bend:
                    msp.add_line((0, 45), (1000, 45), dxfattribs={'linetype': 'HIDDEN'})
                doc.saveas(str(fp))

            # 2T 平板件
            cut2 = laser_dir / '2T' / '2T-垫片-x4.dxf'
            d2 = ezdxf.new('R2007')
            d2.units = 4
            d2.modelspace().add_lwpolyline([(0, 0), (80, 0), (80, 40), (0, 40)], close=True)
            d2.saveas(str(cut2))

            laser_manifest = {
                'schema_version': 1,
                'kind': 'assembly_laser_export',
                'sheet_parts': [
                    {
                        'name': '侧板',
                        'thickness_mm': 4.0,
                        'thickness_tag': '4T',
                        'flat_length_mm': 1000.0,
                        'flat_width_mm': 140.0,
                        'bend_count': 1,
                        'unit_qty': 2,
                        'dxf_path': str(cut4),
                        'dxf_relpath': '4T/4T-侧板-x2.dxf',
                        'bend_reference_relpath': '4T/4T-侧板-x2-折弯参考.dxf',
                    },
                    {
                        'name': '垫片',
                        'thickness_mm': 2.0,
                        'thickness_tag': '2T',
                        'flat_length_mm': 80.0,
                        'flat_width_mm': 40.0,
                        'bend_count': 0,
                        'unit_qty': 4,
                        'dxf_path': str(cut2),
                        'dxf_relpath': '2T/2T-垫片-x4.dxf',
                        'bend_reference_relpath': None,
                    },
                ],
            }
            lm_path = laser_dir / 'laser_export_manifest.json'
            lm_path.write_text(json.dumps(laser_manifest, ensure_ascii=False, indent=2), encoding='utf-8')

            out_dir = tpath / 'five_live_bj'
            manifest = generate_five_sheets(
                out_dir,
                template_dir=tpl_dir,
                machine_name='1.0米滚筒线实机钣金测试',
                order='ORD-BJ3',
                revision='R01',
                offline=True,
                render_preview=True,
                laser_manifest=lm_path,
            )
            self.assertFalse(manifest['production_approved'])
            self.assertFalse(manifest['banjin_geometry_from_template'])
            self.assertTrue(manifest['views_geometry_from_template'])
            self.assertTrue(manifest['validation']['passed'], manifest['validation'])
            self.assertIsNotNone(manifest['banjin_live_info'])
            self.assertGreaterEqual(manifest['banjin_live_info']['bend_lines_colored_red'], 1)

            bj_row = next(s for s in manifest['sheets'] if s['name'] == '钣金图')
            bj_doc = ezdxf.readfile(bj_row['path'])
            bj_msp = bj_doc.modelspace()
            red_bends = [e for e in bj_msp.query('LINE') if getattr(e.dxf, 'color', None) == 1]
            self.assertGreaterEqual(len(red_bends), 1)
            mtexts = [e.plain_text() for e in bj_msp.query('MTEXT')]
            self.assertTrue(any('侧板' in t and 'X 2 件' in t for t in mtexts))

            # Verify nested banjin stays strictly left of green drawing frame (x <= 41250)
            for e in bj_msp.query('LWPOLYLINE'):
                if getattr(e.dxf, 'layer', '') == '标注':
                    xs = [float(p[0]) for p in e.get_points('xy')]
                    self.assertTrue(all(x <= 41250.0 for x in xs), xs)

        self.assertEqual(digest_file(tpl_dir / 'reference_写全.dxf'), before_master)
        self.assertEqual(digest_file(tpl_dir / 'banjin_template.dxf'), before_banjin)

    def test_batch_custom_properties_read_and_copy_only_write_offline(self) -> None:
        from batch_custom_properties import read_assembly_properties, write_batch_custom_properties

        with tempfile.TemporaryDirectory() as tmp:
            tpath = Path(tmp)
            src_dir = tpath / 'orig'
            src_dir.mkdir()
            p1 = src_dir / '两侧挡板.SLDPRT'
            p2 = src_dir / '2.SLDPRT'
            p1.write_bytes(b'MOCK-SLDPRT-SIDE-PLATE-BYTES')
            p2.write_bytes(b'MOCK-SLDPRT-BRACKET-BYTES')
            sha1 = digest_file(p1)
            sha2 = digest_file(p2)

            read_res = read_assembly_properties(
                p1,
                offline_fixture={'items': [{'path': str(p1), 'properties': {'材料': 'Q235B'}}]},
            )
            self.assertTrue(read_res['source_unchanged'])
            self.assertFalse(read_res['production_approved'])
            self.assertEqual(read_res['items'][0]['properties']['材料'], 'Q235B')

            out_dir = tpath / 'props_copy_out'
            res = write_batch_custom_properties(
                [p1, p2],
                out_dir,
                {'订单号': '650H-B3', '版次': 'R01'},
                auto_drawing_prefix='650H-',
                offline_fixture={'mass_by_name': {'两侧挡板': 4.357, '2': 0.417}},
            )
            self.assertFalse(res['production_approved'])
            self.assertTrue(res['source_unchanged'])
            self.assertEqual(res['passed_count'], 2)
            self.assertEqual(res['failed_count'], 0)
            self.assertEqual(res['items'][0]['written']['图号'], '650H-01')
            self.assertEqual(res['items'][0]['written']['重量'], '4.357 kg')
            self.assertEqual(res['items'][1]['written']['图号'], '650H-02')
            self.assertEqual(digest_file(p1), sha1)
            self.assertEqual(digest_file(p2), sha2)
            self.assertTrue((out_dir / 'batch_props_manifest.json').is_file())

            with self.assertRaises(FileExistsError):
                write_batch_custom_properties(
                    [p1],
                    out_dir,
                    {'订单号': 'DUP'},
                    offline_fixture={},
                )


if __name__ == '__main__':
    unittest.main()
