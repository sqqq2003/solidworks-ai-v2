# -*- coding: utf-8 -*-
"""公司五张套图 DXF 引擎、字体合规、动态总装配置同步与车间打包离线测试。"""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from cad_checkpoint import digest_file
from company_five_sheets import compare_five_sheets
from five_sheet_drawing import (
    _cad_spec_text,
    _ensure_caxa_fonts,
    _normalize_remark,
    build_five_sheet_config,
    detect_default_template_dir,
    generate_five_sheets,
    infer_machine_name,
)
from workshop_delivery import build_workshop_package
from workshop_manifest import collect_workshop_manifest


def _make_synthetic_template_dir(root: Path) -> Path:
    tpl_dir = root / 'tpl'
    tpl_dir.mkdir(parents=True, exist_ok=True)

    master = ezdxf.new('R2007')
    master.units = 4
    master.styles.new('SimSun', dxfattribs={'font': 'SimSun'})
    msp = master.modelspace()
    msp.add_lwpolyline([(38800, 3200), (45200, 3200), (45200, 6200), (38800, 6200)], close=True, dxfattribs={'layer': '0'})
    # 标题栏
    msp.add_mtext('1.0米无动力滚筒', dxfattribs={'insert': (44454.9, 3553.7), 'char_height': 60, 'layer': '细线'})
    # 三视图几何
    msp.add_line((41928.35, 4308.74), (42320.07, 4614.83), dxfattribs={'layer': 'SW试转'})
    msp.add_line((41928.35, 4749.73), (42320.07, 5006.96), dxfattribs={'layer': 'SW试转'})
    msp.add_line((42661.38, 4749.73), (42966.74, 5006.31), dxfattribs={'layer': 'SW试转'})
    # 方管下料红框
    msp.add_lwpolyline([(44000, 3850), (45100, 3850), (45100, 4950), (44000, 4950)], close=True, dxfattribs={'layer': '标注', 'color': 1})
    dim_all = msp.add_linear_dim(base=(44200, 5200), p1=(44000, 5000), p2=(44680, 5000), override={'dimtxt': 30})
    dim_all.dimension.dxf.text = '640'
    dim_all.render()
    msp.add_mtext('40-60方管-3.0mm厚下料', dxfattribs={'insert': (44101.4, 4574.4), 'char_height': 100, 'layer': '标注'})
    msp.add_mtext('1：504mm  X 4 支', dxfattribs={'insert': (44175.1, 4274.2), 'char_height': 100, 'layer': '标注'})
    msp.add_mtext('2：630mm  X 1 支', dxfattribs={'insert': (44175.1, 4103.6), 'char_height': 100, 'layer': '标注'})
    msp.add_mtext('3：640mm  X 2 支', dxfattribs={'insert': (44175.1, 3933.0), 'char_height': 100, 'layer': '标注'})
    msp.add_mtext('其中两支打孔', dxfattribs={'insert': (44650.0, 4785.0), 'char_height': 105, 'layer': '标注'})
    # 简易 BOM 格线（6 竖线 + 12 横线）
    xs = [38885.9, 39052.1, 39410.7, 40177.8, 40416.5, 40885.9]
    for x in xs:
        msp.add_line((x, 4200.0), (x, 6100.0), dxfattribs={'layer': '0'})
    for y in [6100.0, 5980.0, 5880.0, 5780.0, 5680.0, 5580.0, 5480.0, 5380.0, 5280.0, 5180.0, 5080.0, 4980.0]:
        msp.add_line((xs[0], y), (xs[-1], y), dxfattribs={'layer': '0'})
    master.saveas(str(tpl_dir / 'reference_写全.dxf'))

    bj = ezdxf.new('R2007')
    bj.units = 4
    bmsp = bj.modelspace()
    bmsp.add_lwpolyline([(36500, 4200), (37300, 5600), (37300, 4200)], close=True, dxfattribs={'layer': '标注'})
    bmsp.add_mtext('红色线为折弯线，折弯90度', dxfattribs={'insert': (36567.5, 5860.5), 'char_height': 40, 'layer': '标注'})
    bmsp.add_mtext('{\\fSimSun;碳钢板  4 mm}', dxfattribs={'insert': (36569.2, 5727.0), 'char_height': 80, 'layer': '标注'})
    bmsp.add_mtext('打码焊接线，不用折弯', dxfattribs={'insert': (37030.4, 4610.1), 'char_height': 18, 'layer': '标注'})
    bmsp.add_mtext(' X 2 件', dxfattribs={'insert': (36757.7, 5162.1), 'char_height': 50, 'layer': '标注'})
    bmsp.add_mtext(' X 4 件', dxfattribs={'insert': (36758.0, 4806.1), 'char_height': 50, 'layer': '标注'})
    bmsp.add_mtext(' X 2 件', dxfattribs={'insert': (36759.2, 4492.9), 'char_height': 50, 'layer': '标注'})
    bmsp.add_mtext(' X 4 件', dxfattribs={'insert': (36754.0, 4250.2), 'char_height': 50, 'layer': '标注'})
    bj.saveas(str(tpl_dir / 'banjin_template.dxf'))
    return tpl_dir


class FiveSheetDrawingOfflineTests(unittest.TestCase):
    def test_text_normalization_and_caxa_font_cleanup(self):
        self.assertEqual(_cad_spec_text('Ø50-720mm / φ10 / ¥32'), '%%C50-720mm / %%C10 / %%C32')
        self.assertEqual(_normalize_remark({}, '有现货'), '外购件')
        self.assertEqual(_normalize_remark({}, '外购件'), '外购件')
        self.assertEqual(_normalize_remark({}, '自制加工'), '加工件')

        self.assertEqual(
            infer_machine_name(r'D:\工程\滚筒工程\滚筒\直滚筒\1.0米无动力滚筒线（台面650H）\总装\总装.SLDASM'),
            '1.0米无动力滚筒线',
        )
        self.assertEqual(
            infer_machine_name(r'C:\orders\07-外宽850孔心定位\总装.SLDASM'),
            '07-外宽850孔心定位',
        )

        doc = ezdxf.new('R2010')
        doc.styles.new('SimSun', dxfattribs={'font': 'SimSun.shx'})
        msp = doc.modelspace()
        mt = msp.add_mtext('{\\fSimSun|b0;碳钢板 4 mm}')
        _ensure_caxa_fonts(doc, {})
        self.assertEqual(mt.text, '碳钢板 4 mm')
        self.assertEqual(doc.styles.get('SimSun').dxf.font, 'acadtxt.shx')
        self.assertEqual(doc.styles.get('SimSun').dxf.bigfont, 'hztxt.shx')

    def test_dynamic_widened_sw_data_updates_bom_xialiao_and_redbox(self):
        sw_widened = {
            'overall': {'length': 1000, 'width': 890, 'height': 661, 'roller_len': 790, 'source': 'sw_getbox'},
            'counts': {'装配体1': 2, '下连接': 1, '两侧挡板': 2, '720琨管': 10, '脚杯-D100-M16x100（50）': 4},
            'leaf_parts': {
                '504方管': {'name': '504方管', 'base_name': '504方管', 'count': 4, 'max_span_mm': 504.0},
                '630方管': {'name': '630方管', 'base_name': '630方管', 'count': 1, 'max_span_mm': 700.0},
                '640方管打孔': {'name': '640方管打孔', 'base_name': '640方管打孔', 'count': 2, 'max_span_mm': 710.0},
                '720琨管': {'name': '720琨管', 'base_name': '720琨管', 'count': 10, 'max_span_mm': 790.0},
                '脚杯-D100-M16x100（50）': {'name': '脚杯-D100-M16x100（50）', 'base_name': '脚杯-D100-M16x100（50）', 'count': 4, 'max_span_mm': 125.0},
                '两侧挡板': {'name': '两侧挡板', 'base_name': '两侧挡板', 'count': 2, 'max_span_mm': 1000.0},
                '2': {'name': '2', 'base_name': '2', 'count': 4, 'max_span_mm': 134.0},
                '3': {'name': '3', 'base_name': '3', 'count': 2, 'max_span_mm': 130.0},
                '4': {'name': '4', 'base_name': '4', 'count': 4, 'max_span_mm': 60.0},
            },
            'detected_tubes': [
                {'name': '504方管', 'len': 504, 'qty': 4, 'drilled': False},
                {'name': '630方管', 'len': 700, 'qty': 1, 'drilled': False},
                {'name': '640方管打孔', 'len': 710, 'qty': 2, 'drilled': True},
            ],
        }
        cfg = build_five_sheet_config(sw_data=sw_widened, machine_name='850宽滚筒线', thickness_mm=3)
        self.assertEqual(cfg['product_title'], '850宽滚筒线明细表（单台数量）')
        self.assertEqual(cfg['title_block_name'], '850宽滚筒线')
        self.assertEqual(cfg['overall_dims']['width'], 890)
        self.assertEqual(cfg['overall_dims']['roller_len'], 790)
        self.assertEqual(cfg['bom'][0]['qty'], 10)
        self.assertEqual(cfg['bom'][0]['spec'], '%%C50-790mm（镀锌）')
        self.assertEqual([t['len'] for t in cfg['xialiao']['tubes']], [504, 700, 710])
        self.assertEqual(cfg['redbox']['total_len'], '710')
        self.assertEqual(cfg['redbox']['seg_a'], '305')
        self.assertEqual(cfg['banjin']['material_text'], '碳钢板  3 mm')

    def test_synthetic_generate_and_workshop_package_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tpl_dir = _make_synthetic_template_dir(base)
            out_dir = base / 'pack_out'
            manifest = generate_five_sheets(
                out_dir,
                template_dir=tpl_dir,
                machine_name='0.8米滚筒线',
                thickness_mm=3,
                order='ORD-FIVE-01',
                revision='R02',
                offline=True,
                render_preview=False,
            )
            self.assertFalse(manifest['production_approved'])
            self.assertTrue(manifest['views_geometry_from_template'])
            self.assertEqual(manifest['status'], 'review_required')
            self.assertTrue(manifest['validation']['passed'], manifest['validation'])
            self.assertEqual(len(manifest['sheets']), 5)
            self.assertTrue((out_dir / 'last_run.json').is_file())
            self.assertTrue((out_dir / 'five_sheets_manifest.json').is_file())

            collected = collect_workshop_manifest(
                out_dir,
                order='ORD-FIVE-01',
                revision='R02',
                reports=[str(out_dir / 'five_sheets_manifest.json')],
            )
            pkg_dir = base / 'workshop_pkg'
            delivered = build_workshop_package(collected, out_dir, pkg_dir)
            self.assertFalse(delivered['production_approved'])
            self.assertEqual(delivered['counts']['files'], 5)
            pkg_paths = [row['package_path'] for row in delivered['items']]
            self.assertTrue(any(p.startswith('01-钣金下料/') for p in pkg_paths))
            self.assertTrue(any(p.startswith('02-方管锯切/') for p in pkg_paths))
            self.assertEqual(sum(1 for p in pkg_paths if p.startswith('05-总装/')), 3)

    def test_real_chutu_template_offline_matches_desktop_reference(self):
        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未找到 D:\\工程\\出图自动化 模板目录')

        before_master = digest_file(tpl_dir / 'reference_写全.dxf')
        before_banjin = digest_file(tpl_dir / 'banjin_template.dxf')
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            out1 = base / 'std_1000'
            res1 = generate_five_sheets(out1, template_dir=tpl_dir, offline=True, render_preview=False)
            self.assertTrue(res1['validation']['passed'], res1['validation'])
            self.assertEqual(res1['validation']['bom_clearance_issues'], [])
            self.assertFalse(res1['production_approved'])

            out2 = base / 'alt_08m'
            res2 = generate_five_sheets(
                out2,
                template_dir=tpl_dir,
                machine_name='0.8米无动力滚筒线',
                thickness_mm=3,
                offline=True,
                render_preview=False,
            )
            self.assertTrue(res2['validation']['passed'], res2['validation'])
            bj_doc = ezdxf.readfile(res2['sheets'][0]['path'])
            bj_texts = [e.plain_text() for e in bj_doc.modelspace().query('MTEXT')]
            self.assertTrue(any('3 mm' in t for t in bj_texts), bj_texts[:10])
            bj_dims = [e for e in bj_doc.modelspace().query('DIMENSION') if e.dxf.layer == '三视图标注']
            self.assertEqual(len(bj_dims), 5)
            for vd in bj_dims:
                self.assertLess(float(vd.dxf.defpoint[0]), 43800.0)

            title_doc = ezdxf.readfile(res2['sheets'][2]['path'])
            title_texts = [e.plain_text() if e.dxftype() == 'MTEXT' else e.dxf.text for e in list(title_doc.modelspace().query('MTEXT')) + list(title_doc.modelspace().query('TEXT'))]
            self.assertTrue(any('0.8米无动力滚筒线' in t for t in title_texts))
            self.assertEqual(sum(1 for t in title_texts if t.strip() == '型号'), 1)
            self.assertEqual(sum(1 for t in title_texts if t.strip() == '规格'), 1)
            self.assertEqual(sum(1 for t in title_texts if t.strip() == '数量/单台'), 1)
            tb_ents = [e for e in title_doc.modelspace().query('MTEXT') if e.dxf.layer in ('细线', '细实线') and '0.8米无动力滚筒线' in e.plain_text()]
            self.assertTrue(tb_ents)
            self.assertLessEqual(float(tb_ents[0].dxf.char_height), 64.8)

            desktop_ref = Path(r'D:\工程\下料图\1.0米无动力滚筒线材料表_3')
            if desktop_ref.is_dir() and (desktop_ref / 'last_run.json').is_file():
                cmp_report = compare_five_sheets(desktop_ref, out1)
                self.assertEqual(cmp_report['sheets'][0]['errors'], [], cmp_report['sheets'])
                for row in cmp_report['sheets']:
                    self.assertEqual(row['errors'], [], f"{row['sheet']} errors: {row['errors']}")

        self.assertEqual(digest_file(tpl_dir / 'reference_写全.dxf'), before_master)
        self.assertEqual(digest_file(tpl_dir / 'banjin_template.dxf'), before_banjin)

    def test_widened_redbox_geometry_block_and_bom_frame_clearance(self) -> None:
        import shutil
        import ezdxf
        from five_sheet_drawing import (
            DEFAULT_CHUTU_CONFIG,
            VIEW_DIM_LAYER,
            _detect_bom_grid,
            _detect_green_frame_left,
            _plain,
            detect_default_template_dir,
            generate_five_sheets,
            validate_five_sheets_pack,
        )

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        before_master = digest_file(tpl_dir / 'reference_写全.dxf')
        before_banjin = digest_file(tpl_dir / 'banjin_template.dxf')

        widened_bom = [dict(r) for r in DEFAULT_CHUTU_CONFIG['bom']]
        for r in widened_bom:
            if '带孔' in str(r.get('name', '')):
                r['spec'] = '714mm / 3.0mm厚'

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / 'widened_pack'
            manifest = generate_five_sheets(
                out_dir,
                template_dir=tpl_dir,
                machine_name='1.0米无动力滚筒线850宽超长机型测试',
                product_title='1.0米无动力滚筒线850宽超长加强版整机与配件明细表（单台数量）',
                config_override={
                    'bom': widened_bom,
                    'redbox': {
                        'total_len': '714',
                        'seg_a': '307',
                        'seg_b': '100',
                        'seg_c': '307',
                        'hole_note': '2-%%C10打穿',
                    },
                },
                offline=True,
                render_preview=False,
            )
            self.assertTrue(manifest['validation']['passed'], manifest['validation'])
            self.assertEqual(manifest['validation']['issues'], [])

            fang_row = next(s for s in manifest['sheets'] if s['name'] == '方管图')
            fang_doc = ezdxf.readfile(fang_row['path'])
            block_texts: list[str] = []
            for dim in fang_doc.modelspace().query('DIMENSION'):
                if (getattr(dim.dxf, 'layer', None) or '') == VIEW_DIM_LAYER:
                    continue
                blk = dim.get_geometry_block()
                if blk is None:
                    continue
                for sub in blk:
                    if sub.dxftype() == 'MTEXT':
                        block_texts.append(_plain(sub.text))
                    elif sub.dxftype() == 'TEXT':
                        block_texts.append(_plain(getattr(sub.dxf, 'text', '') or ''))
            self.assertIn('714', block_texts)
            self.assertIn('307', block_texts)
            self.assertIn('100', block_texts)
            self.assertNotIn('640', block_texts)
            self.assertNotIn('270', block_texts)

            for sname in ('明细图', '总图'):
                srow = next(s for s in manifest['sheets'] if s['name'] == sname)
                sdoc = ezdxf.readfile(srow['path'])
                smsp = sdoc.modelspace()
                grid = _detect_bom_grid(smsp)
                frame_left = _detect_green_frame_left(smsp)
                self.assertIsNotNone(grid)
                self.assertIsNotNone(frame_left)
                self.assertLessEqual(max(grid['xs']), 41340.0)
                self.assertGreater(frame_left - max(grid['xs']), 20.0)

            # Negative check: stale *D block must be flagged by validate_five_sheets_pack
            stale_dir = Path(tmp) / 'stale_copy'
            shutil.copytree(out_dir, stale_dir)
            stale_sheets = [dict(s) for s in manifest['sheets']]
            for s in stale_sheets:
                s['path'] = str(stale_dir / Path(s['path']).name)
                if s['name'] in ('方管图', '总图'):
                    sdoc = ezdxf.readfile(s['path'])
                    for dim in sdoc.modelspace().query('DIMENSION'):
                        if (getattr(dim.dxf, 'layer', None) or '') != VIEW_DIM_LAYER:
                            blk = dim.get_geometry_block()
                            if blk:
                                for sub in blk:
                                    if sub.dxftype() == 'MTEXT' and _plain(sub.text) == '714':
                                        sub.text = '640'
                    sdoc.saveas(s['path'])
            stale_val = validate_five_sheets_pack(stale_sheets, {'bom': widened_bom, 'redbox': manifest['redbox'], 'xialiao': manifest['xialiao']})
            self.assertFalse(stale_val['passed'])
            self.assertTrue(any(it.get('code') == 'redbox_block_stale' for it in stale_val['issues']), stale_val)

        self.assertEqual(digest_file(tpl_dir / 'reference_写全.dxf'), before_master)
        self.assertEqual(digest_file(tpl_dir / 'banjin_template.dxf'), before_banjin)


if __name__ == '__main__':
    unittest.main()
