# -*- coding: utf-8 -*-
"""Phase K 集成回归测试：链条/同步带/平皮带计算、气动耗气与配套、压铆/拉铆底孔防错、只读机加STEP、发货分箱超限、防呆知识库与 MCP v0.9.0。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
for rel in ('src', '.'):
    cand = str(ROOT / rel)
    if cand not in sys.path:
        sys.path.insert(0, cand)

from cad_checkpoint import digest_file


def _create_test_workbench(tc: unittest.TestCase, tmp_dir: Path):
    import gc
    import tkinter as tk
    from unittest.mock import patch
    from desktop_ui import Workbench
    import user_settings

    cfg_file = tmp_dir / 'settings.json'
    p = patch.object(user_settings, 'settings_path', return_value=cfg_file)
    p.start()
    tc.addCleanup(p.stop)

    gc.collect()
    root = tk.Tk()
    root.withdraw()
    view = Workbench(root)

    def _teardown() -> None:
        try:
            view.stop.set()
            if getattr(view, 'poll_id', None):
                root.after_cancel(view.poll_id)
        except Exception:
            pass
        try:
            root.destroy()
        except Exception:
            pass

    tc.addCleanup(_teardown)
    return view


class TestPhaseKFeatures(unittest.TestCase):
    def test_k1_drive_belt_and_chain_calculator(self):
        from drive_belt_chain_calc import (
            calculate_belt_chain_drive,
            calculate_flat_conveyor_belt,
            calculate_roller_chain_drive,
            calculate_timing_belt_drive,
        )

        # 1) 滚子链：强制偶数链节，零半目过渡链节，且反解中心距精确闭环
        ch = calculate_roller_chain_drive('08B', 15, 23, 360.0, rows=1, qty=2)
        self.assertEqual(ch['even_links'] % 2, 0)
        self.assertFalse(ch['uses_offset_link'])
        self.assertFalse(ch['production_approved'])
        self.assertAlmostEqual(ch['exact_center_mm'], 360.0, delta=7.0)
        self.assertEqual(len(ch['bom_rows']), 3)

        # 等齿数链轮自动合并 BOM 条目
        ch_eq = calculate_roller_chain_drive('08B', 15, 15, 317.5, rows=2, qty=1)
        self.assertEqual(ch_eq['even_links'] % 2, 0)
        self.assertEqual(len(ch_eq['bom_rows']), 2)
        # C=317.5, p=12.7, Z=15 -> 2*317.5/12.7 + 15 = 50 + 15 = 65 -> 偶数圆整 64 或 66
        self.assertIn(ch_eq['even_links'], {64, 66})

        # 过近中心距必须报错拦截
        with self.assertRaises(ValueError):
            calculate_roller_chain_drive('12A', 20, 20, 40.0)

        # 2) 同步带：匹配标准节线长并校核啮合齿数
        tb = calculate_timing_belt_drive('HTD-5M', 20, 40, 250.0, belt_width_mm=15.0)
        self.assertEqual(tb['selected_pitch_length_mm'] % 5, 0)
        self.assertGreaterEqual(tb['teeth_in_mesh'], 6)
        self.assertIn('HTD 5M', tb['belt_code'])
        self.assertFalse(tb['production_approved'])

        # 3) 平面输送机环形皮带：内周长圆整 5mm + 张紧行程不足告警
        fb_short = calculate_flat_conveyor_belt(113.0, 89.0, 2500.0, 600.0, thickness_mm=2.5, takeup_stroke_mm=15.0)
        self.assertEqual(fb_short['order_inner_length_mm'] % 5, 0)
        self.assertFalse(fb_short['stroke_sufficient'])
        self.assertTrue(any('行程' in w for w in fb_short['warnings']))

        fb_ok = calculate_belt_chain_drive('flat_belt', d_drive_mm=120.0, d_tail_mm=120.0, center_distance_mm=1500.0, belt_width_mm=500.0, takeup_stroke_mm=50.0)
        self.assertTrue(fb_ok['stroke_sufficient'])
        self.assertFalse(fb_ok['production_approved'])

    def test_k2_pneumatic_air_consumption_and_kit_rollup(self):
        from pneumatic_kit_rollup import rollup_pneumatic_kit

        res = rollup_pneumatic_kit(
            [
                {'name': '阻挡三杆气缸', 'kind': 'guided', 'bore_mm': 32, 'stroke_mm': 50, 'cycles_per_min': 20, 'qty': 2, 'sensors_per_cyl': 2},
                {'name': '移载推包标准缸', 'kind': 'standard', 'bore_mm': 50, 'stroke_mm': 300, 'cycles_per_min': 12, 'qty': 1, 'sensors_per_cyl': 2},
                {'name': '横移无杆气缸', 'kind': 'rodless', 'bore_mm': 25, 'stroke_mm': 600, 'cycles_per_min': 8, 'qty': 1, 'sensors_per_cyl': 2},
            ],
            supply_pressure_mpa=0.5,
            sets_qty=2,
        )
        sm = res['summary']
        self.assertEqual(sm['total_cylinders_per_machine'], 4)
        self.assertEqual(sm['total_sensors_per_machine'], 8)
        self.assertGreater(sm['avg_air_l_min_anr'], 10.0)
        self.assertGreater(sm['peak_air_l_min_anr'], sm['avg_air_l_min_anr'])
        # 3 个工位 >=3 自动预留 1 位备用阀位 -> 4 位底座
        self.assertEqual(sm['valve_manifold_stations'], 4)
        self.assertEqual(sm['spare_valve_stations'], 1)
        bom_names = ' '.join(r['name'] for r in res['bom_rows'])
        for must_have in ('二联件', '电磁阀岛', '调速阀', '磁性开关', '浮动接头', '主路聚氨酯PU气管', '支路聚氨酯PU气管'):
            self.assertIn(must_have, bom_names)
        self.assertTrue(res['estimation_only'])
        self.assertFalse(res['production_approved'])

    def test_k3_pem_clinch_and_rivet_nut_dxf_audit(self):
        import ezdxf
        from pem_fastener_audit import audit_pem_fasteners_dxf, lookup_pem_spec

        sp = lookup_pem_spec('压铆螺母M6')
        self.assertAlmostEqual(sp['mounting_hole_mm'], 8.75, places=2)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            # 1) 构造典型错误图：标注压铆 S-M6，但画成了 M6 攻丝底孔 Φ5.0，且有一孔距外框仅 4.5mm (<8.6mm)，板厚仅 1.0mm (<1.4mm)
            bad_dxf = base / 'bad_pem.dxf'
            doc = ezdxf.new('R2010')
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (120, 0), (120, 80), (0, 80)], close=True)
            msp.add_circle((20.0, 4.5), radius=2.5)   # Φ5.0 + 距边 4.5mm
            msp.add_circle((80.0, 40.0), radius=2.5)  # Φ5.0
            msp.add_text('2×压铆螺母 M6', dxfattribs={'insert': (22.0, 10.0), 'height': 3.5})
            doc.saveas(str(bad_dxf))
            sha0 = digest_file(bad_dxf)

            bad_rep = audit_pem_fasteners_dxf(bad_dxf, sheet_thickness_mm=1.0)
            self.assertFalse(bad_rep['passed'])
            codes = {f['code'] for f in bad_rep['findings']}
            self.assertIn('tap_or_clearance_trap', codes)
            self.assertIn('edge_bulge_risk', codes)
            self.assertIn('sheet_too_thin', codes)
            self.assertTrue(bad_rep['source_unchanged'])
            self.assertEqual(digest_file(bad_dxf), sha0)

            # 2) 构造合规压铆图：S-M6 底孔 Φ8.75 (r=4.375)，距边 20mm，板厚 2.0mm + 拉铆 M5 底孔 Φ7.0 (r=3.5)
            good_dxf = base / 'good_pem.dxf'
            doc2 = ezdxf.new('R2010')
            msp2 = doc2.modelspace()
            msp2.add_lwpolyline([(0, 0), (150, 0), (150, 100), (0, 100)], close=True)
            msp2.add_circle((25.0, 25.0), radius=4.38)
            msp2.add_circle((125.0, 25.0), radius=4.38)
            msp2.add_circle((75.0, 50.0), radius=3.52)
            msp2.add_text('S-M6-2', dxfattribs={'insert': (26.0, 28.0), 'height': 3.0})
            msp2.add_text('拉铆M5', dxfattribs={'insert': (76.0, 54.0), 'height': 3.0})
            doc2.saveas(str(good_dxf))

            good_rep = audit_pem_fasteners_dxf(good_dxf, sheet_thickness_mm=2.0, sets_qty=3)
            self.assertTrue(good_rep['passed'], good_rep['findings'])
            self.assertEqual(good_rep['error_count'], 0)
            self.assertEqual(len(good_rep['bom_rows']), 2)
            total_qty = sum(r['qty'] for r in good_rep['bom_rows'])
            self.assertEqual(total_qty, (2 + 1) * 3)
            self.assertFalse(good_rep['production_approved'])

    def test_k4_batch_machined_step_export_readonly(self):
        from batch_step_export import export_machined_steps

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            src_dir = base / 'models'
            src_dir.mkdir()
            shaft_prt = src_dir / '驱动主轴.SLDPRT'
            shaft_prt.write_bytes(b'DUMMY-SLDPRT-SHAFT-BINARY')
            bolt_prt = src_dir / 'GB5783-M8x25六角螺栓.SLDPRT'
            bolt_prt.write_bytes(b'DUMMY-SLDPRT-BOLT-BINARY')
            bracket_prt = src_dir / '折弯封板.SLDPRT'
            bracket_prt.write_bytes(b'DUMMY-SLDPRT-SHEET-BINARY')

            sha_shaft = digest_file(shaft_prt)
            sha_bolt = digest_file(bolt_prt)

            fx = {
                'parts': [
                    {'name': '驱动主轴', 'path': str(shaft_prt), 'dwg_no': 'QL-01-03', 'material': '45钢调质', 'unit_qty': 2, 'is_sheet_metal': False},
                    {'name': '轴承座垫块', 'dwg_no': 'QL-01-04', 'material': 'Q235B', 'unit_qty': 4, 'is_sheet_metal': False},
                    {'name': '电机安装座', 'dwg_no': 'QL-01-05', 'material': '45钢', 'unit_qty': 1, 'is_sheet_metal': False},
                    {'name': 'GB5783-M8x25六角螺栓', 'path': str(bolt_prt), 'unit_qty': 16, 'is_sheet_metal': False},
                    {'name': '带座轴承UCP205', 'properties': {'备注': '外购件'}, 'unit_qty': 4, 'is_sheet_metal': False},
                    {'name': '折弯封板', 'path': str(bracket_prt), 'dwg_no': 'QL-01-08', 'material': 'Q235B', 'unit_qty': 1, 'is_sheet_metal': True},
                ]
            }

            # 严禁输出到原模型同目录
            with self.assertRaises(ValueError):
                export_machined_steps(None, src_dir, offline_fixture=fx)

            out_dir = base / '04_外协机加STEP'
            rep = export_machined_steps(
                None,
                out_dir,
                sets_qty=2,
                skip_purchased=True,
                skip_sheet_metal=True,
                offline_fixture=fx,
            )
            self.assertEqual(rep['exported_count'], 3)
            self.assertEqual(rep['skipped_count'], 3)
            self.assertTrue(rep['source_unchanged'])
            self.assertFalse(rep['production_approved'])
            item = rep['exported_items'][0]
            self.assertEqual(item['step_filename'], 'QL-01-03_驱动主轴_45钢调质_x4.step')
            self.assertTrue(Path(item['step_path']).is_file())
            self.assertIn('ISO-10303-21;', Path(item['step_path']).read_text(encoding='utf-8'))
            self.assertEqual(digest_file(shaft_prt), sha_shaft)
            self.assertEqual(digest_file(bolt_prt), sha_bolt)

    def test_k5_shipping_crate_planner_and_overlimit_alerts(self):
        from shipping_crate_planner import plan_shipping_crates

        with tempfile.TemporaryDirectory() as tmp:
            html_out = Path(tmp) / 'packing.html'
            # 5.6m 长线体 + 高 2150mm 装 20GP 集装箱（门楣净高 2280mm，加木箱底托顶盖 255mm -> 外高 2405mm 触发门楣超高红牌预警！）
            plan = plan_shipping_crates(
                5600.0,
                2150.0,
                2150.0,
                net_weight_kg=680.0,
                max_section_length_mm=2000.0,
                vehicle='20GP',
                packaging='wooden_crate',
                order='ORD-SEA-01',
                output_html=html_out,
            )
            self.assertEqual(plan['section_count_per_machine'], 3)
            self.assertEqual(plan['total_crates'], 3)
            self.assertTrue(plan['flags']['over_width'])
            self.assertTrue(plan['flags']['over_height'])
            self.assertFalse(plan['flags']['fits_single_vehicle'])
            self.assertTrue(any('超高红牌预警' in a for a in plan['alerts']))
            self.assertTrue(any('超宽红牌预警' in a for a in plan['alerts']))
            self.assertTrue(html_out.is_file())
            self.assertIn('ORD-SEA-01', html_out.read_text(encoding='utf-8'))
            self.assertFalse(plan['production_approved'])

            # 常规输送线装 6.8m 货车顺畅通过
            ok_plan = plan_shipping_crates(3600.0, 800.0, 850.0, net_weight_kg=220.0, max_section_length_mm=2000.0, vehicle='6.8m货车')
            self.assertTrue(ok_plan['flags']['fits_single_vehicle'])
            self.assertEqual(ok_plan['alerts'], [])

    def test_k6_shop_lesson_kb_release_gate_and_mcp_v090(self):
        import ezdxf
        from release_gate_dashboard import evaluate_pre_release_gate
        from shop_lesson_kb import add_custom_shop_lesson, delete_custom_shop_lesson, get_lessons_for_machine
        from sw_mcp_server import MCPServer, TOOL_SPECS

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sf = base / 'isolated_settings.json'

            # 1) 机型防呆知识库 CRUD 与放行门禁 6 门禁契约兼容
            rc_init = get_lessons_for_machine('roller_conveyor · 无动力/动力滚筒输送线', settings_file=sf)
            self.assertEqual(rc_init['pack_key'], 'roller_conveyor')
            self.assertGreaterEqual(rc_init['builtin_count'], 5)

            added = add_custom_shop_lesson(
                'roller_conveyor',
                '积放光电线槽走线孔去毛刺',
                '侧板过线长圆孔必须套橡胶护线圈，曾发生锋利边割破24V传感器线短路。',
                settings_file=sf,
            )
            lid = added['lesson']['id']
            gate_rep = evaluate_pre_release_gate(machine_pack='roller_conveyor', settings_file=str(sf))
            self.assertEqual(len(gate_rep['gates']), 6)
            self.assertEqual(gate_rep['machine_lessons']['custom_count'], 1)
            self.assertEqual(gate_rep['machine_lessons']['lessons'][0]['id'], lid)
            self.assertFalse(gate_rep['production_approved'])

            rem = delete_custom_shop_lesson(lid, settings_file=sf)
            self.assertEqual(rem['removed_count'], 1)

            # 2) MCP v0.9.0 全量 44 工具协议与沙箱校验
            dxf_ok = base / 'pem_ok.dxf'
            doc = ezdxf.new('R2010')
            doc.modelspace().add_lwpolyline([(0, 0), (80, 0), (80, 80), (0, 80)], close=True)
            doc.modelspace().add_circle((30, 30), radius=4.38)
            doc.saveas(str(dxf_ok))

            srv = MCPServer(allowed_roots=[base])
            init_r = srv.handle_message({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}})
            self.assertIn(init_r['result']['serverInfo']['version'], {'0.9.0', '0.10.0', '0.11.0', '0.12.0'})
            list_r = srv.handle_message({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})
            names = {t['name'] for t in list_r['result']['tools']}
            self.assertGreaterEqual(len(TOOL_SPECS), 44)
            phase_k_tools = {
                'calculate_belt_chain_drive',
                'rollup_pneumatic_kit',
                'audit_pem_fasteners',
                'export_machined_steps',
                'plan_shipping_crates',
                'get_shop_floor_lessons',
            }
            self.assertTrue(phase_k_tools.issubset(names))

            calls = (
                ('calculate_belt_chain_drive', {'mode': 'roller_chain', 'chain_no': '08B', 'z1': 15, 'z2': 19, 'target_center_mm': 320.0}),
                ('rollup_pneumatic_kit', {'cylinders': [{'name': '顶升缸', 'bore_mm': 40, 'stroke_mm': 100, 'cycles_per_min': 10, 'qty': 2}]}),
                ('audit_pem_fasteners', {'dxf_path': str(dxf_ok), 'sheet_thickness_mm': 2.0, 'expected_specs': ['S-M6']}),
                ('export_machined_steps', {'out_dir': str(base / 'mcp_steps'), 'offline_fixture': {'parts': [{'name': '轴承座块', 'material': '45钢', 'unit_qty': 2}]}}),
                ('plan_shipping_crates', {'length_mm': 3200.0, 'width_mm': 750.0, 'height_mm': 800.0, 'net_weight_kg': 190.0}),
                ('get_shop_floor_lessons', {'action': 'list', 'machine_pack': 'belt_conveyor', 'settings_file': str(sf)}),
            )
            for idx, (t_name, t_args) in enumerate(calls, start=10):
                resp = srv.handle_message({'jsonrpc': '2.0', 'id': idx, 'method': 'tools/call', 'params': {'name': t_name, 'arguments': t_args}})
                self.assertFalse(resp['result']['isError'], resp)
                payload = json.loads(resp['result']['content'][0]['text'])
                self.assertFalse(payload['production_approved'])

            # 越界路径必须拦截
            outside_resp = srv.handle_message({
                'jsonrpc': '2.0',
                'id': 99,
                'method': 'tools/call',
                'params': {'name': 'get_shop_floor_lessons', 'arguments': {'settings_file': str(base.parent / 'escape.json')}},
            })
            self.assertTrue(outside_resp['result']['isError'])

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_phase_k_dialogs_ui_smoke(self):
        import ezdxf

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            dxf_p = base / 'ui_pem.dxf'
            doc = ezdxf.new('R2010')
            doc.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 80), (0, 80)], close=True)
            doc.modelspace().add_circle((30, 30), radius=4.38)
            doc.modelspace().add_text('S-M6', dxfattribs={'insert': (32, 32), 'height': 3.0})
            doc.saveas(str(dxf_p))

            view = _create_test_workbench(self, base)

            # ResizePage: K1 + K2
            rp = view.switch_page('resize')
            d1 = rp.open_drive_belt_chain_dialog(initial_mode='roller_chain')
            self.assertEqual(d1['even_links'] % 2, 0)
            d2 = rp.open_pneumatic_kit_dialog()
            self.assertGreater(d2['summary']['avg_air_l_min_anr'], 0)

            # SheetPage: K3
            sp = view.switch_page('sheet')
            d3 = sp.open_pem_fastener_audit_dialog(dxf_path=dxf_p)
            self.assertTrue(d3['passed'])

            # DeliveryPage: K4 + K5 + K6
            dp = view.switch_page('delivery')
            d4 = dp.open_batch_step_export_dialog(
                offline_fixture={'parts': [{'name': '定位销块', 'dwg_no': 'J-02', 'material': 'Cr12MoV', 'unit_qty': 2}]},
                out_dir=base / 'ui_step_out',
            )
            self.assertEqual(d4['exported_count'], 1)
            d5 = dp.open_shipping_crate_dialog()
            self.assertGreaterEqual(d5['total_crates'], 1)
            gate_dlg = dp.open_pre_release_gate_dialog(settings_file=base / 'gate_lessons.json')
            self.addCleanup(lambda d=gate_dlg: d.destroy() if d.winfo_exists() else None)
            self.assertEqual(len(gate_dlg._gate_report['gates']), 6)
            self.assertGreaterEqual(gate_dlg._gate_report['machine_lessons']['lesson_count'], 3)


if __name__ == '__main__':
    unittest.main()
