# -*- coding: utf-8 -*-
"""选型配件查找与 3D 模型检索后端单元测试（含增量安装接口、外购过滤、活动化提示与实机库验收）。"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
for rel in ('src', '.'):
    cand = str(ROOT / rel)
    if cand not in sys.path:
        sys.path.insert(0, cand)

REAL_FACTORY_LIB = Path(r'D:\工程\滚筒工程\滚筒\标准件')
REAL_DXF_720 = Path(r'D:\工程\滚筒工程\滚筒\直滚筒\1.0米无动力滚筒线（台面650H）\总装\动力滚筒一体折弯推包_含电机支架_720宽.dxf')


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _create_isolated_libraries(base: Path) -> tuple[tuple[dict[str, str], ...], dict[str, Path]]:
    """构造隔离的模拟多源库目录（不依赖 D:\\ 实机环境）。"""
    factory = base / 'factory_std'
    (factory / '轴承').mkdir(parents=True)
    (factory / '电机').mkdir(parents=True)
    (factory / '气缸' / 'BSC40X200S').mkdir(parents=True)
    (factory / '滚筒').mkdir(parents=True)
    (factory / '线性滑轨').mkdir(parents=True)
    (factory / '轴承' / '铝座直线轴承-SCS-25LUU.SLDPRT').write_bytes(b'SLDPRT')
    (factory / '轴承' / '铝座直线轴承-SCS-25UU.SLDPRT').write_bytes(b'SLDPRT')
    (factory / '轴承' / '~$铝座直线轴承-SCS-25LUU.SLDPRT').write_bytes(b'LOCK')
    (factory / '电机' / 'CV18-100-25C.stp').write_bytes(b'STEP')
    (factory / '气缸' / 'BSC40X200S' / 'BSC40X200S.SLDASM').write_bytes(b'SLDASM')
    (factory / '滚筒' / '201不锈钢滚筒-动力-双排链轮-Φ50x280.SLDPRT').write_bytes(b'SLDPRT')
    (factory / '线性滑轨' / 'HGH30-滑块.SLDPRT').write_bytes(b'SLDPRT')

    ican = base / 'IcanToolbox'
    (ican / 'V9.5.0' / '标准件').mkdir(parents=True)
    (ican / 'V10.0.5' / '标准件' / '链轮链条').mkdir(parents=True)
    (ican / 'V10.0.5' / '标准件' / '链轮链条' / '链轮.SLDPRT').write_bytes(b'TPL')
    (ican / 'V10.0.5' / '标准件' / '链轮链条' / '链条-单排.SLDPRT').write_bytes(b'TPL')

    sw_tb = base / 'SOLIDWORKS Data' / 'browser'
    (sw_tb / 'DIN' / 'power transmission' / 'chain wheels').mkdir(parents=True)
    (sw_tb / 'DIN' / 'power transmission' / 'chain wheels' / 'european type roller chain wheel_s_din.sldprt').write_bytes(b'TB')
    (sw_tb / 'ISO' / 'power transmission' / 'chain wheels').mkdir(parents=True)
    (sw_tb / 'ISO' / 'power transmission' / 'chain wheels' / 'short pitch roller chain wheel_s_iso.sldprt').write_bytes(b'TB')

    airtac_root = base / 'AirTAC-3D-2026'
    airtac_ver = airtac_root / 'airtac_v11sp5'
    airtac_ver.mkdir(parents=True)
    (airtac_ver / 'cdstart.exe').write_bytes(b'MZ')
    for rel_dir in (
        'data/23d-libs/airtac/pneumatic_equipment/cylinders/magnetic_coupled_rodless_cylinder/rmh_series',
        'data/23d-libs/airtac/pneumatic_equipment/cylinders/magnetic_coupled_rodless_cylinder/rms_series',
        'data/23d-libs/airtac/pneumatic_equipment/cylinders/magnetic_coupled_rodless_cylinder/rmt_series',
        'data/23d-libs/airtac/pneumatic_equipment/cylinders/sensorswitch',
        'data/23d-libs/airtac/pneumatic_equipment/valves/three_above_ports/4v200',
        'data/23d-libs/airtac/pneumatic_equipment/valves/three_above_ports/manifold',
        'data/23d-libs/airtac/pneumatic_equipment/accessories/speed_controllers',
        'data/23d-libs/airtac/pneumatic_equipment/accessories/pu_tube',
        'data/23d-libs/airtac/pneumatic_equipment/accessories/shock_absorter',
        'data/23d-libs/airtac/pneumatic_equipment/accessories/tube_connector',
        'data/23d-libs/airtac/pneumatic_equipment/f_r_l_combination/a_b_series/ac_bc',
        'data/23d-libs/airtac/pneumatic_equipment/sensor/dist_series',
        'data/23d-libs/airtac/linear_guide/lsh_series',
    ):
        (airtac_ver / rel_dir).mkdir(parents=True)

    missing_dir = base / 'does_not_exist'
    cands = (
        {'id': 'factory_standard_lib', 'label': '本厂标准件库', 'path': str(factory), 'kind': 'local_3d', 'probe': 'direct'},
        {'id': 'ican_toolbox', 'label': 'IcanToolbox 模板库', 'path': str(ican), 'kind': 'template', 'probe': 'ican_latest'},
        {'id': 'solidworks_toolbox', 'label': 'SolidWorks Toolbox', 'path': str(sw_tb), 'kind': 'template', 'probe': 'sw_toolbox'},
        {'id': 'airtac_3d', 'label': 'AirTAC 3D 离线库', 'path': str(airtac_root), 'kind': 'parametric_app', 'probe': 'airtac_cdstart'},
        {'id': 'ghost_lib', 'label': '不存在的库', 'path': str(missing_dir), 'kind': 'local_3d', 'probe': 'direct'},
    )
    return cands, {
        'factory': factory,
        'ican': ican,
        'sw_tb': sw_tb,
        'airtac_ver': airtac_ver,
    }


class AccessoryFinderUnitTests(unittest.TestCase):
    def test_top_level_imports_are_pure_python_and_gui_free(self):
        src_path = ROOT / 'src' / 'accessory_finder.py'
        tree = ast.parse(src_path.read_text(encoding='utf-8'), filename=str(src_path))
        forbidden = {'tkinter', 'PIL', 'win32com', 'solidworks_generator'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split('.')[0]
                    self.assertNotIn(top, forbidden, f'Forbidden import: {alias.name}')
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split('.')[0]
                self.assertNotIn(top, forbidden, f'Forbidden from-import: {node.module}')

    def test_normalize_model_code_variants(self):
        from accessory_finder import normalize_model_code

        self.assertEqual(normalize_model_code('SCS-25LUU'), 'SCS25LUU')
        self.assertEqual(normalize_model_code('MY1B-32'), 'MY1B32')
        self.assertEqual(normalize_model_code('GH-22'), 'GH22')
        self.assertEqual(normalize_model_code('ＳＣＳ－２５ＬＵＵ　'), 'SCS25LUU')
        self.assertEqual(normalize_model_code('my1b_32 / 500'), 'MY1B32500')
        self.assertIn('SCS25LUU', normalize_model_code('铝座直线轴承-SCS-25LUU'))

    def test_discover_index_cache_and_search_isolated(self):
        import accessory_finder as af

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cands, dirs = _create_isolated_libraries(base)
            extra = base / 'my_extra_lib'
            extra.mkdir()
            (extra / 'KFL002.step').write_bytes(b'STEP')
            cache_file = base / 'cache' / 'accessory-index.json'

            with (
                patch.object(af, 'DEFAULT_LIBRARY_CANDIDATES', cands),
                patch.object(af, '_index_cache_path', return_value=cache_file),
            ):
                af.invalidate_index_cache()
                libs = af.discover_local_libraries(extra_roots=[extra, dirs['factory'], base / 'missing_extra'])
                lib_ids = [lib['id'] for lib in libs]
                self.assertEqual(lib_ids, ['factory_standard_lib', 'ican_toolbox', 'solidworks_toolbox', 'airtac_3d', 'extra_local_1'])
                # 不存在的目录绝不虚构
                self.assertNotIn('ghost_lib', lib_ids)
                # IcanToolbox 自动选择最新版 V10.0.5
                ican_lib = next(x for x in libs if x['id'] == 'ican_toolbox')
                self.assertTrue(ican_lib['path'].endswith('V10.0.5'))
                # AirTAC 返回 cdstart.exe 启动器
                at_lib = next(x for x in libs if x['id'] == 'airtac_3d')
                self.assertTrue(at_lib['launcher_path'].endswith('cdstart.exe'))
                self.assertTrue(Path(at_lib['launcher_path']).is_file())

                # 构建索引 + 缓存文件落盘 + 忽略 ~$ 锁文件
                idx = af.build_accessory_index(extra_roots=[extra], force_refresh=True)
                self.assertTrue(cache_file.is_file())
                self.assertEqual(idx['stats']['local_3d_count'], 7)  # 6 in factory (skip ~$) + 1 in extra
                self.assertEqual(idx['stats']['template_count'], 4)
                self.assertEqual(idx['stats']['parametric_count'], 13)
                self.assertEqual(idx['stats']['total_entries'], 24)
                req_entry_keys = {'name', 'stem', 'norm_code', 'path', 'suffix', 'category', 'library_id', 'library_label', 'kind', 'launcher_path'}
                for ent in idx['entries']:
                    self.assertTrue(req_entry_keys.issubset(ent.keys()))
                    self.assertFalse(ent['stem'].startswith('~$'))

                # 命中磁盘缓存
                af._MEM_CACHE.clear()
                idx_disk = af.build_accessory_index(extra_roots=[extra], force_refresh=False)
                self.assertEqual(idx_disk['stats']['total_entries'], 24)

                # 新增文件 -> mtime 变化自动触发刷新
                (extra / 'SHF25.STEP').write_bytes(b'STEP')
                idx_after = af.build_accessory_index(extra_roots=[extra], force_refresh=False)
                self.assertEqual(idx_after['stats']['local_3d_count'], 8)

                # 检索契约核验
                scs_hits = af.search_local_accessories('SCS25LUU', index=idx_after)
                self.assertGreaterEqual(len(scs_hits), 1)
                self.assertEqual(scs_hits[0]['match_level'], 'exact_model')
                self.assertTrue(scs_hits[0]['path'].endswith('铝座直线轴承-SCS-25LUU.SLDPRT'))

                my_hits = af.search_local_accessories('MY1B32', index=idx_after)
                self.assertGreaterEqual(len(my_hits), 3)
                self.assertEqual(my_hits[0]['match_level'], 'parametric_alt')
                self.assertIn(my_hits[0]['stem'], {'RMH', 'RMS', 'RMT'})
                self.assertTrue(my_hits[0]['launcher_path'].endswith('cdstart.exe'))

                c06b_hits = af.search_local_accessories('06B', index=idx_after)
                self.assertGreaterEqual(len(c06b_hits), 3)
                self.assertTrue(all(h['match_level'] == 'parametric_template' for h in c06b_hits))

                # 特定缺件型号绝不误命中无关电机
                self.assertEqual(af.search_local_accessories('GH22', index=idx_after), [])
                # 中文品类搜索
                for kw in ('电机', '气缸', '轴承', '滑块', '链轮', '滚筒', '传感器'):
                    hits = af.search_local_accessories(kw, index=idx_after)
                    self.assertGreater(len(hits), 0, f'Keyword {kw!r} should return hits')

    def test_build_online_lookup_links(self):
        from accessory_finder import build_online_lookup_links

        base_links = build_online_lookup_links('GH22 减速电机', category='电机')
        sites = [item['site'] for item in base_links]
        self.assertEqual(sites, ['怡合达 FA', '米思米 MISUMI', '嘉立创 FA', 'TraceParts 3D'])
        for item in base_links:
            self.assertTrue(item['url'].startswith('https://'))
            self.assertIn('GH22', item['url'])
            self.assertTrue(item['hint'])

        pneu_links = build_online_lookup_links('MY1B32', category='无杆气缸')
        pneu_sites = [item['site'] for item in pneu_links]
        self.assertIn('SMC 官方检索', pneu_sites)
        self.assertIn('亚德客 AirTAC 官方', pneu_sites)

    def test_extract_from_synthetic_dxf_and_import_model_workflow(self):
        import accessory_finder as af

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cands, dirs = _create_isolated_libraries(base)
            cache_file = base / 'cache' / 'accessory-index.json'

            dxf_path = base / 'demo_pusher.dxf'
            doc = ezdxf.new('R2010')
            msp = doc.modelspace()
            msp.add_text('PART 1: 2xD26+SHF25 (SPAN 200)', dxfattribs={'insert': (0, 0), 'height': 3.5})
            msp.add_text('PART 2: 2xD26+SHF25 (SPAN 200)', dxfattribs={'insert': (0, 10), 'height': 3.5})
            msp.add_mtext('2xSCS25LUU (SPAN 200) | MY1B32 SLOTS', dxfattribs={'insert': (0, 20)})
            msp.add_text('PART 6: GH22 130x65 (4x11x30 SLOT)', dxfattribs={'insert': (0, 30), 'height': 3.5})
            msp.add_text('PART 8: 06B CHAIN GUARD FLAT', dxfattribs={'insert': (0, 40), 'height': 3.5})
            blk = doc.blocks.new(name='SENSOR_NOTE_BLK')
            blk.add_text('PART 9: SENSOR BRKT', dxfattribs={'insert': (0, 0), 'height': 3.0})
            msp.add_blockref('SENSOR_NOTE_BLK', (50, 50))
            doc.saveas(str(dxf_path))
            sha_before = _sha256(dxf_path)

            with (
                patch.object(af, 'DEFAULT_LIBRARY_CANDIDATES', cands),
                patch.object(af, '_index_cache_path', return_value=cache_file),
            ):
                af.invalidate_index_cache()
                rep = af.extract_accessories_from_dxf(dxf_path)
                self.assertEqual(_sha256(dxf_path), sha_before)
                by_code = {it['code']: it for it in rep['items']}
                self.assertEqual(set(by_code.keys()), {'SHF25', 'SCS25LUU', 'MY1B32', 'GH22', '06B', 'SENSOR'})
                self.assertEqual(by_code['SHF25']['quantity'], 4)
                self.assertEqual(by_code['SCS25LUU']['quantity'], 2)
                self.assertEqual(by_code['SCS25LUU']['status'], 'local_ready')
                self.assertEqual(by_code['MY1B32']['status'], 'template_or_alt')
                self.assertEqual(by_code['06B']['status'], 'template_or_alt')
                self.assertEqual(by_code['GH22']['status'], 'missing')
                self.assertEqual(by_code['SHF25']['status'], 'missing')
                self.assertEqual(by_code['SENSOR']['status'], 'missing')
                self.assertIn('130×65', by_code['GH22']['mounting_hint'])
                self.assertIn('56', by_code['SHF25']['mounting_hint'])
                self.assertIn('90×54', by_code['SCS25LUU']['mounting_hint'])
                self.assertIn('CY3B/MY1B-32', by_code['MY1B32']['mounting_hint'])
                self.assertEqual(rep['summary'], {'total': 6, 'local_ready': 1, 'template_or_alt': 2, 'missing': 3})

                # 测试导入下载的 3D 模型入库（校验后缀、防覆盖 _2、缓存失效 -> 立即变为 local_ready）
                bad_file = base / 'malware.exe'
                bad_file.write_bytes(b'NOPE')
                with self.assertRaises(ValueError):
                    af.import_model_to_library(bad_file, dirs['factory'], category='电机')

                dl_gh22 = base / 'GH22-400W.step'
                dl_gh22.write_text('ISO-10303-21;GH22;END-ISO-10303-21;\n', encoding='utf-8')
                imp1 = af.import_model_to_library(dl_gh22, dirs['factory'], category='../电机')
                self.assertEqual(imp1['category'], '电机')
                self.assertEqual(imp1['filename'], 'GH22-400W.step')
                self.assertTrue(Path(imp1['saved_path']).is_file())
                self.assertFalse(cache_file.exists())

                # 二次导入同名文件不覆盖，自动生成 _2
                imp2 = af.import_model_to_library(dl_gh22, dirs['factory'], category='电机')
                self.assertEqual(imp2['filename'], 'GH22-400W_2.step')
                self.assertTrue(Path(imp2['saved_path']).is_file())

                # 重新提取 DXF，GH22 立即变为 local_ready！
                rep2 = af.extract_accessories_from_dxf(dxf_path)
                by_code2 = {it['code']: it for it in rep2['items']}
                self.assertEqual(by_code2['GH22']['status'], 'local_ready')
                self.assertEqual(rep2['summary']['local_ready'], 2)

    def test_extract_accessories_from_bom_rows_all_four_selection_tools(self):
        import accessory_finder as af
        from conveyor_drive_selection import evaluate_conveyor_drive
        from drive_belt_chain_calc import calculate_roller_chain_drive
        from pneumatic_kit_rollup import rollup_pneumatic_kit
        from rodless_cylinder_selection import evaluate_rodless_pusher

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            cands, _dirs = _create_isolated_libraries(base)
            cache_file = base / 'cache' / 'accessory-index.json'

            rows: list[dict] = []
            rows.extend(evaluate_conveyor_drive({
                'total_load_kg': 180, 'line_speed_m_min': 15, 'roller_diameter_mm': 50, 'friction_coeff': 0.06,
            })['bom_rows'])
            rows.extend(evaluate_rodless_pusher({
                'load_mass_kg': 12, 'stroke_mm': 500, 'air_pressure_mpa': 0.5, 'friction_coeff': 0.25, 'target_cycle_s': 4.0,
            })['bom_rows'])
            rows.extend(calculate_roller_chain_drive('06B', 15, 19, 320.0)['bom_rows'])
            rows.extend(rollup_pneumatic_kit([
                {'name': '推包', 'bore_mm': 32, 'stroke_mm': 500, 'cycles_per_min': 10, 'qty': 1, 'kind': 'rodless'},
            ])['bom_rows'])

            with (
                patch.object(af, 'DEFAULT_LIBRARY_CANDIDATES', cands),
                patch.object(af, '_index_cache_path', return_value=cache_file),
            ):
                af.invalidate_index_cache()
                res = af.extract_accessories_from_bom_rows(rows)
                self.assertEqual(res['source'], '选型清单')
                self.assertGreaterEqual(res['summary']['total'], 10)
                self.assertEqual(
                    res['summary']['total'],
                    res['summary']['local_ready'] + res['summary']['template_or_alt'] + res['summary']['missing'],
                )
                req_item_keys = {
                    'code', 'name', 'category', 'quantity', 'source_text',
                    'status', 'status_label', 'best_match', 'matches', 'online_links', 'mounting_hint',
                }
                for it in res['items']:
                    self.assertTrue(req_item_keys.issubset(it.keys()))
                    self.assertIn(it['status'], {'local_ready', 'template_or_alt', 'missing'})
                # 无杆气缸、06B 链轮、4V210 电磁阀都应命中参数库或模板
                codes_status = {it['code']: it['status'] for it in res['items']}
                self.assertEqual(codes_status.get('06B-1'), 'template_or_alt')
                self.assertEqual(codes_status.get('4V210-08'), 'template_or_alt')
                self.assertTrue(any(k.startswith('CY3B/MY1B-') and v == 'template_or_alt' for k, v in codes_status.items()))

    def test_incremental_enhancements_mounting_step_filter_and_mobilizer(self):
        from batch_step_export import is_purchased_or_fastener_part
        from standard_component_mounting import MOUNTING_INTERFACE_CATALOG, preview_component_mounting
        from standard_part_mobilizer import _CYLINDER_HINTS, infer_preset_and_stroke

        # 1) standard_component_mounting: 保留既有 10 项 + 新增 3 项
        for existing_key in (
            'CY3B/MY1B-16', 'CY3B/MY1B-20', 'CY3B/MY1B-25', 'CY3B/MY1B-32',
            'CY3B/MY1B-40', 'CY3B/MY1B-50', 'CY3B/MY1B-63',
            'HGH15CA', 'HGH20CA', '400W-FOOT-STD',
        ):
            self.assertIn(existing_key, MOUNTING_INTERFACE_CATALOG)
        for new_key in ('GH22-MOTOR', 'SHF25', 'SCS25LUU'):
            self.assertIn(new_key, MOUNTING_INTERFACE_CATALOG)

        pv_gh22 = preview_component_mounting('GH22-MOTOR', origin_xy=(120.0, 80.0), target_plate_size_mm=(260.0, 180.0))
        self.assertEqual(len(pv_gh22['holes_to_add']), 4)
        self.assertEqual(pv_gh22['holes_to_add'][0]['diameter_mm'], 11.0)
        self.assertEqual(pv_gh22['holes_to_add'][0]['slot_length_mm'], 30.0)
        self.assertEqual(pv_gh22['holes_to_add'][0]['kind'], 'slot')
        xs = sorted({h['x_mm'] for h in pv_gh22['holes_to_add']})
        ys = sorted({h['y_mm'] for h in pv_gh22['holes_to_add']})
        self.assertAlmostEqual(xs[-1] - xs[0], 130.0, places=2)
        self.assertAlmostEqual(ys[-1] - ys[0], 65.0, places=2)

        pv_shf = preview_component_mounting('SHF25', origin_xy=(50.0, 50.0), target_plate_size_mm=(120.0, 100.0))
        self.assertEqual(len(pv_shf['holes_to_add']), 2)
        self.assertTrue(pv_shf['plate_fit_ok'])

        pv_scs = preview_component_mounting('SCS25LUU', origin_xy=(80.0, 60.0), target_plate_size_mm=(200.0, 140.0))
        self.assertEqual(len(pv_scs['holes_to_add']), 4)
        self.assertTrue(pv_scs['plate_fit_ok'])

        # 2) batch_step_export: 裸型号 & 链轮 & 轴支座识别，且不误杀自制支架/垫块/普通支座
        for purchased_name in (
            'GH22', 'GH22-400W', 'SHF25', 'SHF', 'SCS25LUU', 'SCS-25LUU',
            'MY1B32', 'MY1B-32-500', '06B', '08B', 'SENSOR', '06B-15T链轮', '轴支座', 'SHF25法兰轴支座',
        ):
            flag, _reason = is_purchased_or_fastener_part(purchased_name)
            self.assertTrue(flag, f'Expected purchased=True for {purchased_name!r}')

        for self_made_name in (
            'GH22电机支架', '06B链条护罩', '轴支座垫块', '气缸支座', '电机安装座', '轴承座垫块', '驱动主轴',
        ):
            flag, _reason = is_purchased_or_fastener_part(self_made_name)
            self.assertFalse(flag, f'Expected purchased=False (self-made) for {self_made_name!r}')

        # 3) standard_part_mobilizer: _CYLINDER_HINTS 含 my1b 并能反推行程
        self.assertIn('my1b', _CYLINDER_HINTS)
        inferred = infer_preset_and_stroke('MY1B32-500.STEP')
        self.assertEqual(inferred['recommended_preset'], 'cylinder_linear')
        self.assertEqual(inferred['category'], '气缸')
        self.assertAlmostEqual(inferred['recommended_max_travel'], 500.0, places=1)

    @unittest.skipUnless(REAL_FACTORY_LIB.is_dir() and REAL_DXF_720.is_file(), 'Requires local factory standard library and 720 DXF')
    def test_real_machine_libraries_and_720_dxf_acceptance(self):
        import accessory_finder as af

        t0 = time.perf_counter()
        idx = af.build_accessory_index(force_refresh=True)
        elapsed_s = time.perf_counter() - t0
        self.assertLess(elapsed_s, 1.5, f'Index refresh too slow: {elapsed_s:.3f}s')
        self.assertGreaterEqual(idx['stats']['local_3d_count'], 200)

        # 型号精准检索实测
        scs = af.search_local_accessories('SCS25LUU', index=idx)
        self.assertGreaterEqual(len(scs), 1)
        self.assertEqual(scs[0]['match_level'], 'exact_model')
        self.assertTrue(scs[0]['path'].endswith('铝座直线轴承-SCS-25LUU.SLDPRT'))

        my1b = af.search_local_accessories('MY1B32', index=idx)
        self.assertGreaterEqual(len(my1b), 1)
        self.assertEqual(my1b[0]['match_level'], 'parametric_alt')
        self.assertIn(my1b[0]['stem'], {'RMH', 'RMS', 'RMT', 'RMTL'})

        c06b = af.search_local_accessories('06B', index=idx)
        self.assertGreaterEqual(len(c06b), 2)
        self.assertEqual(c06b[0]['match_level'], 'parametric_template')

        for kw in ('电机', '气缸', '轴承', '滑块', '链轮', '滚筒', '传感器'):
            hits = af.search_local_accessories(kw, index=idx)
            self.assertGreater(len(hits), 0, f'Real search for {kw!r} returned empty')

        # 720 推包图实测验收（只读不改图）
        sha_before = _sha256(REAL_DXF_720)
        dxf_rep = af.extract_accessories_from_dxf(REAL_DXF_720, index=idx)
        self.assertEqual(_sha256(REAL_DXF_720), sha_before)

        by_code = {it['code']: it for it in dxf_rep['items']}
        for must_code in ('GH22', 'SHF25', 'SCS25LUU', 'MY1B32', '06B', 'SENSOR'):
            self.assertIn(must_code, by_code, f'Missing expected accessory {must_code} in {list(by_code)}')
        self.assertEqual(by_code['SCS25LUU']['status'], 'local_ready')
        self.assertIsNotNone(by_code['SCS25LUU']['best_match'])
        self.assertTrue(by_code['SCS25LUU']['best_match']['path'].endswith('铝座直线轴承-SCS-25LUU.SLDPRT'))
        self.assertEqual(by_code['MY1B32']['status'], 'template_or_alt')
        self.assertEqual(by_code['06B']['status'], 'template_or_alt')
        self.assertEqual(by_code['SENSOR']['status'], 'missing')
        self.assertTrue(by_code['GH22']['mounting_hint'])
        self.assertTrue(by_code['SHF25']['mounting_hint'])
        self.assertTrue(by_code['SCS25LUU']['mounting_hint'])
        self.assertTrue(by_code['MY1B32']['mounting_hint'])


if __name__ == '__main__':
    unittest.main()
