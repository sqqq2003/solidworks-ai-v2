# -*- coding: utf-8 -*-
"""Phase G (第一阶段) 测试：启动器环境优选、跨页预览修正、BOM 待合并池、增删行、表格化公差链与接力传参。"""

from __future__ import annotations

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


class Stage1LauncherAndContinuityTests(unittest.TestCase):
    def test_launcher_prefers_miniconda_with_openpyxl(self):
        cmd_text = (_ROOT / '启动工作台.cmd').read_text(encoding='utf-8-sig')
        mc_pos = cmd_text.find('miniconda3\\pythonw.exe')
        app_pos = cmd_text.find('pythoncore-3.14-64\\pythonw.exe')
        self.assertGreater(mc_pos, 0)
        self.assertGreater(app_pos, mc_pos)
        self.assertIn('openpyxl', cmd_text)

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_resize_preview_dispatch_order_buttons_and_sheet_handoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            order_dir = base / 'ORD-2026-01'
            order_dir.mkdir()
            view = _create_test_workbench(self, base)

            # 1) 订单页设置目录后立即解锁克隆与 DWG 转 DXF 按钮
            op = view.switch_page('order')
            op.order_var.set(str(order_dir))
            view.root.update()
            self.assertEqual(str(op.convert_dwg_btn.cget('state')), 'normal')
            self.assertEqual(str(op.clone_master_btn.cget('state')), 'normal')

            # 2) 模型改型页顶栏「预览校核」应走 run_widening_preview 而非弹 DXF 对话框
            rp = view.switch_page('resize')
            rp.switch_submode('machine')
            rp.after_w_var.set('750')
            with patch('tkinter.filedialog.askopenfilename', side_effect=AssertionError('不应误弹 DXF 选择框')):
                view.run_active_page_preview_check()
            self.assertIsNotNone(rp.machine_result)

            # 3) 钣金页输出目录可读命名 + 生成 3D 后提供送去出图/改型接力按钮
            sp = view.switch_page('sheet')
            fake_dxf = base / '侧护板-demo.dxf'
            fake_dxf.write_text('0\nEOF\n', encoding='utf-8')
            sp.source_var.set(str(fake_dxf))
            out_base = sp.ctx.resolve_output_dir('图纸转模型')
            readable = sp._readable_out_name('侧护板-demo')
            self.assertIn('侧护板-demo', readable)
            self.assertNotIn('drawing-', str(out_base / readable))

            fake_sldprt = base / '侧护板-out.SLDPRT'
            fake_sldprt.write_text('mock', encoding='utf-8')
            sp.show_generation_result(
                '已完成',
                '已生成 1 件',
                entries={'model': str(fake_sldprt)},
                output_dir=str(base),
                open_file_cb=lambda _p: None,
                open_folder_cb=lambda _p: None,
            )
            btn_texts = [w.cget('text') for w in sp._result_actions_widgets if hasattr(w, 'cget')]
            self.assertTrue(any('送去一键出图' in t for t in btn_texts))
            self.assertTrue(any('送去模型改型' in t for t in btn_texts))

            # 4) 整机参数自动带入选型弹窗 + 公差链/对接孔改为表格交互
            conveyor_dlg_before = set(rp.frame.winfo_children())
            rp.open_conveyor_drive_dialog()
            view.root.update()
            conveyor_dlg = list(set(rp.frame.winfo_children()) - conveyor_dlg_before)[-1]
            self.addCleanup(lambda d=conveyor_dlg: d.destroy() if d.winfo_exists() else None)

            stack_dlg = rp.open_clearance_stackup_dialog()
            self.addCleanup(lambda d=stack_dlg: d.destroy() if d.winfo_exists() else None)
            view.root.update()
            self.assertTrue(hasattr(stack_dlg, '_stack_tree'))
            self.assertTrue(hasattr(stack_dlg, '_holes_tree'))
            first_row_vals = stack_dlg._stack_tree.item('0', 'values')
            # after_w=750 -> frame_inner = 750+50 = 800
            self.assertEqual(str(first_row_vals[1]), '800.0')

            rp.open_standard_mounting_dialog(preset_component='CY3B/MY1B-32')
            view.root.update()

    @unittest.skipUnless(os.environ.get('DISPLAY') or os.name == 'nt', 'Tk UI test requires display')
    def test_bom_pending_pool_add_delete_undo_and_excel_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            view = _create_test_workbench(self, base)
            dp = view.switch_page('delivery')
            dp.shop_order_var.set('ORD-99')
            dp.shop_rev_var.set('R02')
            suggested = dp._suggest_drawing_output()
            self.assertIn('ORD-99_R02', Path(suggested).name)

            # 1) 选型先写入 1 条外购电机，再加载五图清单时不应被覆盖丢失
            dp.append_bom_rows([{'name': '齿轮减速电机', 'spec': '0.37kW i=20', 'qty': 1, 'remark': '外购件'}])
            self.assertTrue(dp._bom_dirty)
            dp.load_five_sheets_manifest(
                {
                    'kind': 'company_five_sheets',
                    'order': 'ORD-99',
                    'revision': 'R02',
                    'sheets': [],
                    'bom': [{'no': 1, 'name': '机架侧板', 'spec': '4T', 'qty': 2, 'remark': '加工件'}],
                    'validation': {'passed': True},
                },
                out_dir=base,
            )
            names = [r['name'] for r in dp._editable_bom]
            self.assertEqual(names, ['机架侧板', '齿轮减速电机'])
            self.assertTrue(dp._bom_dirty)

            # 2) 手动新增与删除 BOM 行 + Ctrl+Z 撤销
            dp.add_bom_row_data(name='重型脚杯', spec='D60 M12', qty=4, remark='外购件')
            self.assertEqual([r['no'] for r in dp._editable_bom], [1, 2, 3])
            dp.delete_bom_row_by_index(1)
            self.assertEqual([r['name'] for r in dp._editable_bom], ['机架侧板', '重型脚杯'])
            dp.undo_bom_edit()
            self.assertEqual([r['name'] for r in dp._editable_bom], ['机架侧板', '齿轮减速电机', '重型脚杯'])

            # 3) 导出 Excel 汇总应直接包含当前未重出的编辑态 BOM
            xlsx_out = base / 'merged_bom.xlsx'
            res = dp.export_excel_summary_sync(xlsx_out, sets_qty=2, order='ORD-99', revision='R02', include_cost_sheet=True)
            self.assertIn('板材排样与成本估算', res['sheets'])
            self.assertEqual(res['counts']['bom'], 3)

    def test_full_delivery_forwards_include_cost_sheet(self):
        from excel_summary_export import COST_SHEET_NAME
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline

        tpl_dir = detect_default_template_dir()
        if tpl_dir is None:
            self.skipTest('未检测到本地 Chutu 模板目录')

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            fx_path = base / 'laser_fx.json'
            fx_path.write_text(
                json.dumps({
                    'configuration': '默认',
                    'assembly_path': str(base / 'asm.SLDASM'),
                    'parts': [
                        {
                            'name': '侧板A',
                            'is_sheet_metal': True,
                            'thickness_mm': 4.0,
                            'radius_mm': 1.0,
                            'angle_degrees': 90.0,
                            'flat_length_mm': 800.0,
                            'flat_width_mm': 150.0,
                            'bend_count': 2,
                            'unit_qty': 2,
                            'material': 'Q235',
                        }
                    ],
                }, ensure_ascii=False),
                encoding='utf-8',
            )
            res = run_full_delivery_pipeline(
                base / 'full_out',
                template_dir=tpl_dir,
                order='ORD-G',
                revision='R01',
                sets_qty=2,
                offline=True,
                offline_laser_fixture=fx_path,
                render_preview=False,
                include_cost_sheet=True,
            )
            self.assertFalse(res['production_approved'])
            excel_manifest = json.loads((base / 'full_out' / '03_采购与下料汇总' / 'excel_summary_manifest.json').read_text(encoding='utf-8-sig'))
            self.assertIn(COST_SHEET_NAME, excel_manifest['sheets'])


if __name__ == '__main__':
    unittest.main()
