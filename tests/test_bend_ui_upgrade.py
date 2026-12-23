# -*- coding: utf-8 -*-
"""Apple Liquid Glass 折弯系数交互、缺失规则引导确认窗与工艺参数页升级测试。"""

from __future__ import annotations

import ast
import gc
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(_ROOT), str(_ROOT / 'src')):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _tk_usable() -> bool:
    if os.name != 'nt' and not os.environ.get('DISPLAY'):
        return False
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.update()
        r.destroy()
        return True
    except Exception:
        return False


class BendUIHeadlessAndHelperTests(unittest.TestCase):
    def test_new_dialog_and_pages_have_zero_top_level_gui_or_com_imports(self) -> None:
        forbidden = {'tkinter', 'PIL', 'win32com', 'pythoncom', 'win32api', 'solidworks_generator'}
        targets = [
            _ROOT / 'ui' / 'dialogs' / 'sheet_bend_confirm_dialog.py',
            _ROOT / 'ui' / 'pages' / 'sheet_page.py',
            _ROOT / 'ui' / 'pages' / 'craft_settings_page.py',
        ]
        blocked = {
            'tkinter': None,
            'tkinter.ttk': None,
            'tkinter.filedialog': None,
            'tkinter.messagebox': None,
            'PIL': None,
            'PIL.Image': None,
            'PIL.ImageTk': None,
            'win32com': None,
            'win32com.client': None,
            'pythoncom': None,
            'win32api': None,
            'solidworks_generator': None,
        }
        for path in targets:
            tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
            for node in tree.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn(alias.name.split('.', 1)[0], forbidden, str(path))
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn(node.module.split('.', 1)[0], forbidden, str(path))
        with patch.dict(sys.modules, blocked):
            for idx, path in enumerate(targets):
                mod_name = f'_bend_ui_headless_{idx}'
                spec = importlib.util.spec_from_file_location(mod_name, path)
                mod = importlib.util.module_from_spec(spec)
                assert spec is not None and spec.loader is not None
                sys.modules[mod_name] = mod
                try:
                    spec.loader.exec_module(mod)
                finally:
                    sys.modules.pop(mod_name, None)

    def test_pending_row_extraction_grouping_and_bidirectional_conversion(self) -> None:
        from ui.dialogs.sheet_bend_confirm_dialog import (
            extract_bend_pending_rows,
            group_pending_bend_specs,
            is_bend_rule_pending_row,
            safe_convert_bend_parameters,
            safe_recommend_bend_parameters,
        )

        self.assertTrue(is_bend_rule_pending_row({'status': 'pending_confirmation', 'rule_status': 'missing_rule', 'error': '未覆盖'}))
        self.assertTrue(is_bend_rule_pending_row({'status': 'pending_confirmation', 'error': '本厂扣除表未覆盖该板厚/半径/角度'}))
        self.assertFalse(is_bend_rule_pending_row({'status': 'pending_confirmation', 'error': '特殊线段用途尚未确认'}))
        self.assertFalse(is_bend_rule_pending_row({'status': 'ready'}))

        extracted = extract_bend_pending_rows(
            [
                {
                    'label': '件10_#46',
                    'profile': 46,
                    'status': 'pending_confirmation',
                    'thickness_mm': 8.0,
                    'thickness_origin': 'drawing_note',
                    'thickness_source': 'PART 1: SIDE BRACKET (t=8mm)',
                    'radius_mm': 1.0,
                    'angle_degrees': 90.0,
                    'bend_count': 2,
                    'rule_status': 'missing_rule',
                    'error': '本厂扣除表未覆盖 (8mm/R1/90°)',
                },
                {
                    'label': '件11_#47',
                    'profile': 47,
                    'status': 'pending_confirmation',
                    'thickness_mm': 8.0,
                    'thickness_origin': 'explicit_operator_default',
                    'thickness_source': 'explicit_operator_default',
                    'radius_mm': 1.0,
                    'angle_degrees': 90.0,
                    'bend_count': 1,
                    'rule_status': 'missing_rule',
                    'error': '本厂扣除表未覆盖 (8mm/R1/90°)',
                },
            ]
        )
        self.assertEqual(len(extracted), 2)
        self.assertEqual(extracted[0]['thickness_origin'], '图面识别: PART 1: SIDE BRACKET (t=8mm)')
        self.assertEqual(extracted[1]['thickness_origin'], '底部默认')
        groups = group_pending_bend_specs(extracted)
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]['labels'], ['件10_#46', '件11_#47'])

        conv_bd = safe_convert_bend_parameters(thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, bend_deduction_mm=6.8)
        self.assertAlmostEqual(conv_bd['bend_allowance_mm'], 3.2, places=2)
        self.assertAlmostEqual(conv_bd['k_factor'], 0.2593, places=3)
        self.assertAlmostEqual(conv_bd['deduction_factor'], 1.7, places=2)

        conv_k = safe_convert_bend_parameters(thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, k_factor=conv_bd['k_factor'])
        self.assertAlmostEqual(conv_k['bend_deduction_mm'], 6.8, places=2)

        rec = safe_recommend_bend_parameters(1.5, material='碳钢板 (Q235B)', radius_mm=1.0, angle_degrees=90.0)
        self.assertTrue(rec['reference_only'])
        self.assertFalse(rec['confirmed'])
        self.assertFalse(rec['production_approved'])
        self.assertGreater(rec['bend_deduction_mm'], 0.0)


@unittest.skipUnless(_tk_usable(), 'desktop Tk runtime unavailable')
class BendUIUpgradeWorkbenchTests(unittest.TestCase):
    def setUp(self) -> None:
        import tkinter as tk
        from desktop_ui import Workbench
        import user_settings

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg_file = Path(self._tmp.name) / 'settings.json'
        self._patch = patch.object(user_settings, 'settings_path', return_value=self.cfg_file)
        self._patch.start()
        self.addCleanup(self._patch.stop)

        gc.collect()
        self.root = tk.Tk()
        self.view = Workbench(self.root)
        self.root.update()

        def _cleanup() -> None:
            if self.view is not None:
                delivery = getattr(self.view, 'pages', {}).get('delivery')
                if delivery is not None:
                    delivery._preview_photo = None
                    delivery._preview_modal_photo = None
                self.view.close()
            self.view = None
            self.root = None
            gc.collect()

        self.addCleanup(_cleanup)

    def _pump_until(self, predicate, timeout: float = 6.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.root.update()
            if predicate():
                return True
            time.sleep(0.02)
        return bool(predicate())

    def _make_bent_dxf(self, path: Path, *, labeled_thickness_text: str | None = None) -> None:
        doc = ezdxf.new('R2010')
        doc.units = 4
        msp = doc.modelspace()
        # Part 1: 200x100 with 1 bend line (no thickness header)
        msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
        msp.add_line((80, 0), (80, 100), dxfattribs={'color': 1})
        # Part 2: 200x100 with 1 bend line (optional thickness header above)
        msp.add_lwpolyline([(320, 0), (520, 0), (520, 100), (320, 100)], close=True)
        msp.add_line((420, 0), (420, 100), dxfattribs={'color': 1})
        if labeled_thickness_text:
            msp.add_text(labeled_thickness_text, dxfattribs={'insert': (420, 130), 'height': 20})
        doc.saveas(path)

    def test_bend_confirm_dialog_paths_reference_save_explicit_once_and_thickness_fix(self) -> None:
        from ui.dialogs.sheet_bend_confirm_dialog import SheetBendConfirmDialog
        from ui.workbench_context import THEME_PALETTES

        pending = [{
            'label': '件10_#46',
            'profile': 46,
            'part_no': 'P10',
            'thickness_mm': 1.5,
            'thickness_source': 'explicit_operator_default',
            'thickness_origin': '底部默认',
            'radius_mm': 1.0,
            'angle_degrees': 90.0,
            'direction': 'normal',
            'bend_count': 2,
            'rule_status': 'missing_rule',
            'error': '本厂扣除表未覆盖 (1.5mm/R1/90°)',
        }]

        # 1) Reference value is NEVER auto-filled; save_shop_btn persists confirmed rule & notifies ctx
        dlg1 = SheetBendConfirmDialog(
            self.root,
            pending_rows=pending,
            tokens=THEME_PALETTES['light'],
            ctx=self.view.ctx,
            default_thickness_hint=4.0,
            modal=False,
        )
        self.root.update()
        self.assertEqual(dlg1.param_value_var.get(), '')
        self.assertFalse(dlg1.ack_var.get())
        self.assertEqual(str(dlg1.save_shop_btn.cget('state')), 'disabled')
        self.assertEqual(str(dlg1.apply_once_btn.cget('state')), 'disabled')

        self.assertTrue(dlg1.fill_reference_into_input())
        self.assertTrue(bool(dlg1.param_value_var.get().strip()))
        self.assertIn('实时互算', dlg1.live_conv_var.get())
        self.assertFalse(dlg1.ack_var.get())
        self.assertEqual(str(dlg1.save_shop_btn.cget('state')), 'disabled')

        dlg1.param_value_var.set('2.5')
        dlg1.ack_var.set(True)
        dlg1._sync_action_buttons()
        self.assertEqual(str(dlg1.save_shop_btn.cget('state')), 'normal')
        self.assertEqual(str(dlg1.apply_once_btn.cget('state')), 'normal')

        dlg1.confirm_save_to_shop_table()
        self.assertIsNotNone(dlg1.result)
        self.assertEqual(dlg1.result['action'], 'saved_to_shop_table')
        saved_json = json.loads(self.cfg_file.read_text(encoding='utf-8'))
        rules = saved_json['factory_craft']['bend_rules']
        self.assertTrue(any(abs(r['thickness_mm'] - 1.5) < 1e-4 and abs(r['deduction_mm'] - 2.5) < 1e-4 and r['confirmed'] for r in rules))

        # 2) Explicit once (dark mode + delivery_enabled blocks k_factor once, allows BD once)
        pending2 = [dict(pending[0], thickness_mm=5.0, error='本厂扣除表未覆盖 (5mm/R1/90°)')]
        dlg2 = SheetBendConfirmDialog(
            self.root,
            pending_rows=pending2,
            tokens=THEME_PALETTES['dark'],
            ctx=self.view.ctx,
            delivery_enabled=True,
            modal=False,
        )
        self.root.update()
        dlg2.param_mode_var.set('K 因子 (0~1)')
        dlg2._on_param_mode_changed()
        dlg2.param_value_var.set('0.35')
        dlg2.ack_var.set(True)
        dlg2._sync_action_buttons()
        self.assertEqual(str(dlg2.apply_once_btn.cget('state')), 'disabled')
        self.assertEqual(str(dlg2.save_shop_btn.cget('state')), 'normal')

        dlg2.param_mode_var.set('每弯扣除 BD (mm)')
        dlg2._on_param_mode_changed()
        dlg2.param_value_var.set('8.4')
        dlg2.ack_var.set(True)
        dlg2._sync_action_buttons()
        self.assertEqual(str(dlg2.apply_once_btn.cget('state')), 'normal')
        dlg2.confirm_explicit_once()
        self.assertEqual(dlg2.result['action'], 'explicit_once')
        self.assertEqual(dlg2.result['bend_mode'], 'bend_deduction')
        self.assertAlmostEqual(dlg2.result['bend_deduction_mm'], 8.4, places=3)
        # Shop table must NOT contain 5.0mm rule
        saved_json2 = json.loads(self.cfg_file.read_text(encoding='utf-8'))
        self.assertFalse(any(abs(r['thickness_mm'] - 5.0) < 1e-4 for r in saved_json2['factory_craft']['bend_rules']))

        # 3) Inline thickness fix for misidentified part
        dlg3 = SheetBendConfirmDialog(
            self.root,
            pending_rows=[dict(pending[0], thickness_mm=8.0, thickness_origin='图面识别: PART 1 (t=8mm)')],
            tokens=THEME_PALETTES['light'],
            default_thickness_hint=4.0,
            modal=False,
        )
        self.root.update()
        self.assertEqual(dlg3.fix_thk_var.get(), '4')
        self.assertTrue(dlg3.stage_fix_selected_thickness())
        self.assertEqual(str(dlg3.apply_thk_fix_btn.cget('state')), 'normal')
        dlg3.submit_thickness_fixes_only()
        self.assertEqual(dlg3.result['action'], 'thickness_overrides_updated')
        self.assertEqual(dlg3.result['thickness_overrides'], {'件10_#46': 4.0})

    def test_sheet_page_live_bend_coverage_apply_all_thickness_and_guided_generate(self) -> None:
        dxf = Path(self._tmp.name) / 'mixed_bent.dxf'
        self._make_bent_dxf(dxf, labeled_thickness_text='t=8mm')
        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        # Contract redline: left list starts collapsed!
        self.assertFalse(sp.tree.winfo_ismapped())

        # Click 4.0 in bottom bar -> Part 1 uses 4.0 (covered), Part 2 still has drawing 8.0 (uncovered!)
        sp.quick_thickness_buttons['4.0'].invoke()
        self.root.update()
        self.assertIn('仅管未识别件', sp.thickness_hint_var.get())
        self.assertIn('⚠', str(sp.parts_toggle.cget('text')))

        # Find the 8mm candidate and check its pending column + inspector badge
        cand_8 = next(c for c in sp._candidates if c.get('thickness_mm') == 8.0)
        iid_8 = sp._iid_by_profile[int(cand_8['profile'])]
        self.assertIn('缺规则', str(sp.tree.item(iid_8, 'values')[6]))
        self.assertIn('warn', sp.tree.item(iid_8, 'tags'))

        sp.selected_profile = int(cand_8['profile'])
        sp._refresh_inspector()
        self.root.update()
        self.assertEqual(sp.insp_bend_badge.cget('text'), '待确认')
        self.assertTrue(sp.insp_config_bend_btn.winfo_ismapped())

        # Clicking "应用到全部已选件" overrides all checked parts to 4.0mm -> rule ready! And Ctrl+Z restores it!
        applied_cnt = sp.apply_thickness_to_all_selected()
        self.assertEqual(applied_cnt, 2)
        self.root.update()
        self.assertEqual(sp.insp_bend_badge.cget('text'), '规则就绪')
        self.assertIn('BD=6.8', str(sp.tree.item(iid_8, 'values')[6]))

        self.assertTrue(sp.undo_sheet_edit())
        self.root.update()
        self.assertNotIn(int(cand_8['profile']), sp.part_thickness_overrides)
        self.assertEqual(sp.insp_bend_badge.cget('text'), '待确认')

        # Clicking generate_selected on uncovered 8mm part opens guided dialog (NOT red error)
        sp.confirmed_var.set(True)
        captured: list[dict] = []
        dialog_calls: list[list[dict]] = []

        def fake_dialog(_parent, *, pending_rows, **_kw):
            dialog_calls.append(list(pending_rows))
            # Simulate operator clicking "写入本厂扣除表并继续" for t=8mm BD=13.6
            from ui.dialogs.sheet_bend_confirm_dialog import _save_rule_to_shop_table

            res = _save_rule_to_shop_table(
                {
                    'id': 'factory-t8-r1-a90',
                    'thickness_mm': 8.0,
                    'radius_mm': 1.0,
                    'angle_degrees': 90.0,
                    'deduction_mm': 13.6,
                    'source': '单测弹窗写入',
                },
                confirm=True,
            )
            return {'action': 'saved_to_shop_table', 'saved_rules': [res['rule']], 'thickness_overrides': {}}

        with patch('ui.dialogs.sheet_bend_confirm_dialog.open_sheet_bend_confirm_dialog', side_effect=fake_dialog), \
                patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(len(dialog_calls), 1)
        self.assertEqual(dialog_calls[0][0]['thickness_mm'], 8.0)
        self.assertEqual(len(captured), 1)
        self.assertIn('8→13.6', sp.craft_ref_var.get())

    def test_sheet_page_explicit_bend_mode_preview_and_submission(self) -> None:
        dxf = Path(self._tmp.name) / 'explicit_bent.dxf'
        self._make_bent_dxf(dxf)
        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        sp.set_explicit_thickness('1.5')
        sp.bend_mode_var.set('显式扣除 BD (mm)')
        self.root.update()
        # Explicit value must start blank & highlighted Missing.TEntry
        self.assertEqual(sp.bend_value_var.get(), '')
        self.assertEqual(str(sp.bend_value_entry.cget('style')), 'Missing.TEntry')
        self.assertFalse(sp.confirmed_var.get())

        sp.bend_value_var.set('2.5')
        self.root.update()
        self.assertEqual(str(sp.bend_value_entry.cget('style')), 'Num.TEntry')
        self.assertIn('BD=2.50mm', sp.bend_preview_var.get())
        self.assertIn('等效K=', sp.bend_preview_var.get())

        sp.confirmed_var.set(True)
        captured: list[dict] = []
        with patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].get('bend_mode'), 'bend_deduction')
        self.assertAlmostEqual(captured[0].get('bend_deduction_mm'), 2.5, places=3)

    def test_craft_settings_page_equiv_k_columns_draft_presets_and_non90_converter(self) -> None:
        cp = self.view.switch_page('craft')
        self.root.update()
        # Default 3 factory rows remain intact, with computed equiv_k & bd_ratio columns
        rows = cp.rules_tree.get_children('')
        self.assertEqual(len(rows), 3)
        vals_t4 = cp.rules_tree.item(rows[2], 'values')
        self.assertEqual(vals_t4[1], '4')
        self.assertEqual(vals_t4[4], '6.8')
        self.assertIn('0.259', str(vals_t4[5]))
        self.assertIn('1.70×t', str(vals_t4[6]))

        # Live editor preview & K -> BD calculator
        cp.rule_t_var.set('2')
        cp.rule_r_var.set('1')
        cp.rule_a_var.set('90')
        cp.rule_k_helper_var.set('0.36')
        bd_calc = cp.fill_rule_bd_from_k()
        self.assertIsNotNone(bd_calc)
        self.assertAlmostEqual(bd_calc, 3.297, places=2)
        self.assertIn('等效 K =', cp.rule_conv_var.get())

        # Load reference presets -> all added drafts MUST be confirmed=False & mark dirty badge
        added = cp.load_reference_presets_as_drafts(thicknesses=(1.5, 2.0, 5.0))
        self.assertEqual(len(added), 2)  # 2.0 already exists so skipped
        self.assertTrue(all(r['confirmed'] is False for r in added))
        self.assertIn('未保存', cp.dirty_badge.cget('text'))

        cp.save_current_config()
        self.assertEqual(cp.dirty_badge.cget('text'), '已同步')

        # Card 4: explicit K calc + non-90° angle conversion -> fills editor as unconfirmed draft
        cp.calc_t_var.set('2')
        cp.calc_r_var.set('1')
        cp.calc_angle_var.set('90')
        cp.calc_legs_var.set('30, 120, 30')
        cp.calc_bd_override_var.set('')
        cp.calc_k_override_var.set('0.36')
        res_k = cp.run_blank_calc_from_ui()
        self.assertIsNotNone(res_k)
        self.assertEqual(res_k['status'], 'review_required')

        cp.angle_conv_90_bd_var.set('')
        cp.angle_conv_target_var.set('120')
        non90 = cp.run_non90_angle_conversion_from_ui()
        self.assertIsNotNone(non90)
        self.assertTrue(non90['reference_only'])
        self.assertFalse(non90['confirmed'])
        self.assertTrue(cp.apply_non90_rule_to_editor())
        self.assertFalse(cp.rule_confirmed_var.get())
        self.assertEqual(cp.rule_a_var.get(), '120')

    def test_desktop_settings_drawer_bend_hint_and_theme_switch(self) -> None:
        self.view.switch_mode('sheet')
        self.view.toggle_settings()
        self.root.update()
        self.view.values['thickness'].set('4')
        self.view.values['radius'].set('1')
        self.view.values['angle'].set('90')
        self.view.values['k_factor'].set('')
        self.root.update()
        self.assertIn('6.8', self.view.sheet_bend_rule_hint.get())

        self.view.values['thickness'].set('1.5')
        self.root.update()
        self.assertIn('未覆盖', self.view.sheet_bend_rule_hint.get())

        self.view.values['k_factor'].set('0.35')
        self.root.update()
        self.assertIn('显式 K=0.35', self.view.sheet_bend_rule_hint.get())

        # Bijective theme switch remains intact
        self.view.set_theme('dark')
        self.root.update()
        self.view.set_theme('light')
        self.root.update()

    def _make_tuibao_4part_dxf(self, path: Path) -> None:
        doc = ezdxf.new('R2010')
        doc.units = 4
        msp = doc.modelspace()
        # P01: t=8mm, 1 bend
        msp.add_lwpolyline([(0, 200), (260, 200), (260, 440), (0, 440)], close=True)
        msp.add_line((130, 200), (130, 440), dxfattribs={'color': 1})
        msp.add_text('PART 1: SIDE BRACKET (t=8mm Q235B, QTY=2)', dxfattribs={'insert': (130, 176), 'height': 8.5})
        # P02: t=10mm, flat
        msp.add_lwpolyline([(340, 245), (600, 245), (600, 395), (340, 395)], close=True)
        msp.add_text('PART 2: CARRIAGE PLATE (t=10mm Q235B, QTY=1)', dxfattribs={'insert': (470, 221), 'height': 8.5})
        # P03: t=8mm, 1 bend
        msp.add_lwpolyline([(700, 210), (780, 210), (780, 430), (700, 430)], close=True)
        msp.add_line((700, 320), (780, 320), dxfattribs={'color': 1})
        msp.add_text('PART 3: PUSHER ARM (t=8mm Q235B, QTY=2)', dxfattribs={'insert': (740, 186), 'height': 8.5})
        # P04: t=3mm, 2 bends
        msp.add_lwpolyline([(140, -130), (540, -130), (540, 80), (140, 80)], close=True)
        msp.add_line((240, -130), (240, 80), dxfattribs={'color': 1})
        msp.add_line((440, -130), (440, 80), dxfattribs={'color': 1})
        msp.add_text('PART 4: PUSHER FACE PLATE (t=3mm Q235B, QTY=1)', dxfattribs={'insert': (340, -154), 'height': 8.5})
        doc.saveas(path)

    def test_tuibao_4part_explicit_once_override_flow_and_multi_spec_dialog(self) -> None:
        from project_workbench import build_command
        from ui.dialogs.sheet_bend_confirm_dialog import SheetBendConfirmDialog, format_sheet_bend_error
        from ui.workbench_context import THEME_PALETTES

        dxf = Path(self._tmp.name) / '推包模组下料图_720滚筒.dxf'
        self._make_tuibao_4part_dxf(dxf)
        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        self.assertEqual(len([c for c in sp._candidates if not c.get('text_frame')]), 4)

        # Bottom thickness=4.0 (reproducing live crash scenario), confirm checked, click Generate
        sp.thickness_var.set('4.0')
        sp.output_var.set(str(Path(self._tmp.name) / 'tuibao_out_4'))
        sp.confirmed_var.set(True)
        self.root.update()

        captured: list[dict] = []

        def run_real_dialog_explicit_once(parent, *, pending_rows, tokens, **kwargs):
            # Only the two 8mm bent parts (P01 & P03) should be prompted; P04 (3mm) and P02 (10mm flat) are NOT missing!
            self.assertEqual(len(pending_rows), 2)
            self.assertTrue(all(r['thickness_mm'] == 8.0 for r in pending_rows))
            dlg = SheetBendConfirmDialog(parent, pending_rows=pending_rows, tokens=tokens, modal=False, **kwargs)
            self.root.update()
            dlg.param_value_var.set('12.66')
            dlg.ack_var.set(True)
            dlg._sync_action_buttons()
            self.assertEqual(str(dlg.apply_once_btn.cget('state')), 'normal')
            dlg.confirm_explicit_once()
            return dlg.result

        with patch('ui.dialogs.sheet_bend_confirm_dialog.open_sheet_bend_confirm_dialog', side_effect=run_real_dialog_explicit_once), \
                patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(len(captured), 1)
        job = captured[0]
        # Page stays in factory_table mode, P04 uses shop table, P01/P03 get exact per-part overrides!
        self.assertNotIn('bend_mode', job)
        self.assertTrue(bool(job.get('factory_bend_table_sha256')))
        ov = job.get('part_bend_overrides') or {}
        self.assertEqual(len(ov), 2)
        p8_labels = {str(c['label']) for c in sp._candidates if c.get('thickness_mm') == 8.0}
        p3_label = next(str(c['label']) for c in sp._candidates if c.get('thickness_mm') == 3.0)
        self.assertEqual(set(ov.keys()), p8_labels)
        self.assertNotIn(p3_label, ov)
        for lbl in p8_labels:
            self.assertEqual(ov[lbl], {'mode': 'bend_deduction', 'bend_deduction_mm': 12.66})
        cmd = build_command(job)
        self.assertIn('--part-bend-overrides-json', cmd)

        # Also test with blank bottom thickness (relying solely on drawing thickness notes)
        sp.thickness_var.set('')
        sp.output_var.set(str(Path(self._tmp.name) / 'tuibao_out_blank'))
        sp.confirmed_var.set(True)
        captured2: list[dict] = []
        with patch('ui.dialogs.sheet_bend_confirm_dialog.open_sheet_bend_confirm_dialog', side_effect=run_real_dialog_explicit_once), \
                patch.dict(sp.callbacks, start_jobs=captured2.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()
        self.assertEqual(len(captured2), 1)
        self.assertEqual(captured2[0]['part_bend_overrides'], ov)

        # Multi-spec missing dialog (5mm + 8mm) MUST allow explicit_once when both groups are filled!
        multi_pending = [
            {
                'label': '件01_#1', 'profile': 1, 'part_no': 'P01',
                'thickness_mm': 5.0, 'thickness_source': 't=5mm', 'thickness_origin': '图面识别: t=5mm',
                'radius_mm': 1.0, 'angle_degrees': 90.0, 'direction': 'normal', 'bend_count': 1,
                'rule_status': 'missing_rule', 'error': '本厂扣除表未覆盖 (5mm/R1/90°)',
            },
            {
                'label': '件02_#2', 'profile': 2, 'part_no': 'P02',
                'thickness_mm': 8.0, 'thickness_source': 't=8mm', 'thickness_origin': '图面识别: t=8mm',
                'radius_mm': 1.0, 'angle_degrees': 90.0, 'direction': 'normal', 'bend_count': 1,
                'rule_status': 'missing_rule', 'error': '本厂扣除表未覆盖 (8mm/R1/90°)',
            },
        ]
        dlg_multi = SheetBendConfirmDialog(
            self.root, pending_rows=multi_pending, tokens=THEME_PALETTES['light'],
            delivery_enabled=False, modal=False,
        )
        self.root.update()
        self.assertEqual(len(dlg_multi.spec_groups), 2)
        dlg_multi.param_value_var.set('8.4')
        dlg_multi.spec_var.set(dlg_multi.spec_labels[1])
        dlg_multi._on_spec_changed()
        dlg_multi.param_value_var.set('12.66')
        dlg_multi.ack_var.set(True)
        dlg_multi._sync_action_buttons()
        self.assertEqual(str(dlg_multi.apply_once_btn.cget('state')), 'normal')
        dlg_multi.confirm_explicit_once()
        self.assertIsNotNone(dlg_multi.result)
        self.assertEqual(dlg_multi.result['action'], 'explicit_once')
        self.assertEqual(
            dlg_multi.result['part_bend_overrides'],
            {
                '件01_#1': {'mode': 'bend_deduction', 'bend_deduction_mm': 8.4},
                '件02_#2': {'mode': 'bend_deduction', 'bend_deduction_mm': 12.66},
            },
        )

        # delivery_enabled blocks BA as well as K in explicit_once with clear Chinese guidance
        dlg_deliv = SheetBendConfirmDialog(
            self.root, pending_rows=multi_pending[:1], tokens=THEME_PALETTES['light'],
            delivery_enabled=True, modal=False,
        )
        self.root.update()
        dlg_deliv.param_mode_var.set('折弯补偿 BA (mm)')
        dlg_deliv._on_param_mode_changed()
        dlg_deliv.param_value_var.set('3.8')
        dlg_deliv.ack_var.set(True)
        dlg_deliv._sync_action_buttons()
        self.assertEqual(str(dlg_deliv.apply_once_btn.cget('state')), 'disabled')
        self.assertIn('BD', dlg_deliv.delivery_note_var.get())
        dlg_deliv.cancel()

        # Global explicit BD=12.66 applied to 4-part drawing with 3mm P04 shows clear Chinese explanation in error popup
        sp.bend_mode_var.set('显式扣除 BD (mm)')
        sp.bend_value_var.set('12.66')
        sp.thickness_var.set('4.0')
        sp.output_var.set(str(Path(self._tmp.name) / 'tuibao_out_bad_global'))
        sp.confirmed_var.set(True)
        self.root.update()
        with patch('tkinter.messagebox.showerror') as err:
            sp.generate_selected()
            err.assert_called_once()
            err_text = err.call_args.args[1]
            self.assertIn('3mm', err_text)
            self.assertIn('2×外侧回退', err_text)
            self.assertIn('2×OSSB=8.00mm', err_text)

        # Helper also explains raw English error if surfaced directly
        raw_explained = format_sheet_bend_error('deduction leaves no positive bend allowance; verify radius/angle/dimension basis')
        self.assertIn('2×外侧回退', raw_explained)
        self.assertIn('deduction leaves no positive bend allowance', raw_explained)

        # Classic desktop entry _confirm_sheet_batch also threads part_bend_overrides from SheetBendConfirmDialog
        from desktop_jobs import read_sheet_batch
        from export_dialog import ExportAllOptions

        prepared = read_sheet_batch(dxf, None)
        all_labels = [j.label for j in prepared[2] if not j.text_frame]
        desktop_out = Path(self._tmp.name) / 'desktop_tuibao_out'
        fake_opts = ExportAllOptions(
            thickness_mm=4.0,
            radius_mm=1.0,
            angle_degrees=90.0,
            output_dir=desktop_out,
            selected_labels=tuple(all_labels),
            select_hidden=False,
            sheet_delivery=False,
        )
        with patch('export_dialog.ask_export_all_options', return_value=fake_opts), \
                patch('ui.dialogs.sheet_bend_confirm_dialog.open_sheet_bend_confirm_dialog', side_effect=run_real_dialog_explicit_once), \
                patch('tkinter.messagebox.showerror') as err:
            self.view._allow_bend_dialog_in_test = True
            try:
                desktop_job = self.view._confirm_sheet_batch(str(dxf), str(exe), prepared)
            finally:
                self.view._allow_bend_dialog_in_test = False
            err.assert_not_called()
        self.assertIsNotNone(desktop_job)
        self.assertNotIn('bend_mode', desktop_job)
        self.assertTrue(bool(desktop_job.get('factory_bend_table_sha256')))
        self.assertEqual(desktop_job.get('part_bend_overrides'), ov)
        self.assertIn('--part-bend-overrides-json', build_command(desktop_job))

    def test_text_frame_toggle_end_to_end_and_adv_drawer_auto_collapse(self) -> None:
        from batch_export import selected_sheet_jobs
        from batch_sheet_delivery import selected_profile_map
        from desktop_jobs import read_sheet_batch
        from project_workbench import build_command

        dxf = Path(self._tmp.name) / 'part_with_inside_text.dxf'
        doc = ezdxf.new('R2010')
        doc.units = 4
        msp = doc.modelspace()
        # Part 1: clean bent part with known t=4mm header outside
        msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
        msp.add_line((80, 0), (80, 100), dxfattribs={'color': 1})
        msp.add_text('PART 1 (t=4mm)', dxfattribs={'insert': (100, 125), 'height': 16})
        # Part 2: bent part containing internal text -> detected as text_frame=True by default
        msp.add_lwpolyline([(320, 0), (540, 0), (540, 120), (320, 120)], close=True)
        msp.add_line((420, 0), (420, 120), dxfattribs={'color': 1})
        msp.add_text('PART 2: SIDE FRAME (t=4mm, QTY=1)', dxfattribs={'insert': (340, 60), 'height': 10})
        doc.saveas(dxf)

        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        self.root.update()

        # All non-frame selected parts know thickness=4mm -> advanced drawer stays cleanly collapsed!
        self.assertFalse(sp._adv_params_open)
        self.assertEqual(sp.bend_mode_var.get(), '本厂扣除表')
        self.assertIn('已按本厂默认', sp.bend_preview_var.get())

        frame_cand = next(c for c in sp._candidates if c.get('text_frame'))
        frame_prof = int(frame_cand['profile'])
        frame_label = str(frame_cand['label'])
        self.assertTrue(bool(frame_cand.get('inside_texts')))
        self.assertNotIn(frame_label, sp.checked_labels)

        # Toggle text_frame -> real part: auto-checked & included in submitted job + CLI flag
        sp.set_part_text_frame(frame_prof, False)
        self.root.update()
        self.assertIn(frame_label, sp.checked_labels)
        self.assertFalse(sp._is_text_frame(frame_cand))
        sp.selected_profile = frame_prof
        sp._refresh_inspector()
        self.assertIn('按本厂默认', sp.insp_bend_headline_var.get())

        sp.output_var.set(str(Path(self._tmp.name) / 'out_with_frame'))
        sp.confirmed_var.set(True)
        captured: list[dict] = []
        with patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(len(captured), 1)
        job = captured[0]
        self.assertEqual(job.get('include_text_frame_labels'), [frame_label])
        cmd = build_command(job)
        self.assertIn('--batch-include-text-frame', cmd)
        self.assertIn(frame_label, cmd)

        prepared = read_sheet_batch(dxf, None)
        with self.assertRaises(ValueError):
            selected_sheet_jobs(prepared[2], job['selected_labels'])
        promoted = selected_sheet_jobs(
            prepared[2],
            job['selected_labels'],
            allow_text_frame_labels=job['include_text_frame_labels'],
        )
        self.assertIn(frame_label, [p.label for p in promoted])
        prof_map = selected_profile_map(job)
        self.assertIn(frame_label, prof_map)

        # Ctrl+Z undo restores text_frame=True and excludes it again
        self.assertTrue(sp.undo_sheet_edit())
        self.root.update()
        self.assertTrue(sp._is_text_frame(frame_cand))
        self.assertNotIn(frame_label, sp.checked_labels)

        # Toggle explicitly back to part then back to text_frame
        sp.set_part_text_frame(frame_prof, False)
        self.assertFalse(sp._is_text_frame(frame_cand))
        sp.set_part_text_frame(frame_prof, True)
        self.assertTrue(sp._is_text_frame(frame_cand))
        self.assertNotIn(frame_label, sp.checked_labels)

    def test_failure_summary_semantics_and_per_part_thickness_prompt(self) -> None:
        from ui.desktop_result_helpers import summarize_row_failure

        raw_err = 'existing PID 18816 was not attached; it was left running: 请先保存并关闭 SolidWorks 中已打开的文档，再执行原件改型'
        msg = summarize_row_failure({'status': 'failed', 'error': raw_err})
        self.assertIn('未关闭的图纸', msg)
        self.assertNotIn('existing PID', msg)

        sp = self.view.switch_page('sheet')
        sp.show_generation_result('失败', msg)
        self.root.update()
        self.assertIn(msg, sp.result_summary_var.get())
        self.assertEqual(str(sp.result_label.cget('fg')).upper(), sp.tokens['DANGER'].upper())

        # 缺失板厚场景：不填统一板厚点生成时自动走逐件分开标注入口，分别写入 part_thickness_overrides
        dxf = Path(self._tmp.name) / 'two_unlabeled_bent.dxf'
        self._make_bent_dxf(dxf)
        exe = Path(self._tmp.name) / 'SLDWORKS.exe'
        exe.touch()
        self.view.ctx.sw_exe = str(exe)

        sp = self.view.switch_page('sheet', {'source': str(dxf)})
        self.assertTrue(self._pump_until(lambda: sp.report is not None and not sp.is_busy()))
        self.assertTrue(sp.per_part_thk_btn.winfo_ismapped())
        sp.output_var.set(str(Path(self._tmp.name) / 'per_part_out'))
        sp.confirmed_var.set(True)

        prompted: list[int] = []

        def fake_per_part(missing_cands=None):
            prompted.append(len(missing_cands or ()))
            sp.part_thickness_overrides[int(missing_cands[0]['profile'])] = 2.0
            sp.part_thickness_overrides[int(missing_cands[1]['profile'])] = 3.0
            return True

        captured: list[dict] = []
        with patch.object(sp, 'open_per_part_thickness_dialog', side_effect=fake_per_part), \
                patch.dict(sp.callbacks, start_jobs=captured.extend), \
                patch('tkinter.messagebox.showerror') as err, \
                patch('tkinter.messagebox.showwarning') as warn:
            sp.generate_selected()
            err.assert_not_called()
            warn.assert_not_called()

        self.assertEqual(prompted, [2])
        self.assertEqual(len(captured), 1)
        self.assertEqual(sorted(captured[0]['part_thickness_overrides'].values()), [2.0, 3.0])


if __name__ == '__main__':
    unittest.main()
