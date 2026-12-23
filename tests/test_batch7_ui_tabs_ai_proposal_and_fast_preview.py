# -*- coding: utf-8 -*-
"""Batch 7 验证：高速 DXF 预览缓存、5 阶段交付进度条、出图三子标签统一绿标、响应式悬浮 AI 抽屉与参数回填闭环。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch
import warnings

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
SRC = str(ROOT / 'src')
UI = str(ROOT / 'ui')
for p in (str(ROOT), SRC):
    if p not in sys.path:
        sys.path.insert(0, p)
if UI not in sys.path:
    sys.path.append(UI)


def _make_synthetic_five_tpl(root: Path) -> Path:
    tpl_dir = root / 'tpl'
    tpl_dir.mkdir(parents=True, exist_ok=True)

    master = ezdxf.new('R2007')
    master.units = 4
    master.styles.new('SimSun', dxfattribs={'font': 'SimSun'})
    msp = master.modelspace()
    msp.add_lwpolyline([(38800, 3200), (45200, 3200), (45200, 6200), (38800, 6200)], close=True, dxfattribs={'layer': '0'})
    msp.add_mtext('1.0米无动力滚筒', dxfattribs={'insert': (44454.9, 3553.7), 'char_height': 60, 'layer': '细线'})
    msp.add_lwpolyline([(41800, 4200), (42800, 4200), (42800, 4900), (41800, 4900)], close=True, dxfattribs={'layer': '0'})
    msp.add_aligned_dim(p1=(41800, 4200), p2=(42800, 4200), distance=180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(41800, 4200), p2=(41800, 4900), distance=-180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(43200, 4200), p2=(43900, 4200), distance=180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(43200, 4200), p2=(43200, 4900), distance=-180, dxfattribs={'layer': '三视图标注'}).render()
    msp.add_aligned_dim(p1=(41800, 5200), p2=(42800, 5200), distance=120, dxfattribs={'layer': '三视图标注'}).render()
    master.saveas(tpl_dir / 'reference_写全.dxf')

    banjin = ezdxf.new('R2007')
    banjin.units = 4
    bmsp = banjin.modelspace()
    bmsp.add_lwpolyline([(36000, 4000), (37000, 4000), (37000, 4200), (36000, 4200)], close=True, dxfattribs={'layer': '0'})
    bmsp.add_line((36000, 4100), (37000, 4100), dxfattribs={'layer': '0', 'color': 1})
    banjin.saveas(tpl_dir / 'banjin_template.dxf')
    return tpl_dir


class Batch7UITabsAIProposalAndFastPreviewTests(unittest.TestCase):
    def test_fast_preview_renderer_cache_red_bends_and_zero_matrix44_warnings(self) -> None:
        from dxf_preview_fast import render_dxf_preview_fast
        from drawing_visual_review import audit_preview_png

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            live_bj = list(
                Path(r'C:\Users\yue\Desktop\text\实机验证-20261121\batch5_full_delivery_live\650H_850_full_delivery_v1\02_公司五张套图').glob(
                    '*钣金图*2026*.dxf'
                )
            )
            if live_bj:
                dxf_path = live_bj[0]
            else:
                dxf_path = base / 'synthetic_banjin.dxf'
                doc = ezdxf.new('R2007')
                doc.units = 4
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (1000, 0), (1000, 300), (0, 300)], close=True, dxfattribs={'layer': '0'})
                msp.add_line((0, 120), (1000, 120), dxfattribs={'layer': '0', 'color': 1})
                msp.add_line((0, 180), (1000, 180), dxfattribs={'layer': '0', 'color': 1})
                doc.saveas(dxf_path)

            png1 = base / 'out_cold.png'
            png2 = base / 'out_hit.png'
            cache_dir = base / 'cache'
            with patch.dict(os.environ, {'SW_AI_PREVIEW_CACHE_DIR': str(cache_dir)}):
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter('always')
                    cold = render_dxf_preview_fast(dxf_path, png1, use_cache=True)
                    hit = render_dxf_preview_fast(dxf_path, png2, use_cache=True)

            mat_warns = [
                w
                for w in caught
                if issubclass(w.category, DeprecationWarning)
                and ('_matrix44' in str(w.filename) or 'NumPy 2.5' in str(w.message))
            ]
            self.assertEqual(mat_warns, [])
            self.assertTrue(cold['ok'])
            self.assertFalse(cold['cached'])
            self.assertTrue(hit['ok'])
            self.assertTrue(hit['cached'])
            self.assertLess(hit['elapsed_ms'], 150.0)
            aud = audit_preview_png(png1, require_red_bend_pixels=True)
            self.assertTrue(aud['passed'], aud)

    def test_full_delivery_pipeline_emits_atomic_progress_json(self) -> None:
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            tpl_dir = detect_default_template_dir() or _make_synthetic_five_tpl(base)
            out_dir = base / 'full_out'
            cache_dir = base / 'cache'
            with patch.dict(os.environ, {'SW_AI_PREVIEW_CACHE_DIR': str(cache_dir)}):
                res = run_full_delivery_pipeline(
                    out_dir,
                    template_dir=tpl_dir,
                    machine_name='0.8米无动力滚筒线',
                    thickness_mm=3.0,
                    order='ORD-B7',
                    revision='R02',
                    sets_qty=2,
                    offline=True,
                    render_preview=True,
                )
            self.assertFalse(res['production_approved'])
            prog_p = out_dir / 'full_delivery_progress.json'
            self.assertTrue(prog_p.is_file())
            prog = json.loads(prog_p.read_text(encoding='utf-8'))
            self.assertTrue(prog['done'])
            for st_key in ('laser_export', 'five_sheets', 'excel_summary', 'visual_review', 'workshop_package'):
                self.assertIn(st_key, prog['stages'])
                self.assertIn(prog['stages'][st_key]['state'], {'done', 'skipped'})

    def test_delivery_subtabs_unified_green_status_stepper_and_ai_overlay_proposal(self) -> None:
        import desktop as desktop_ui
        from five_sheet_drawing import detect_default_template_dir
        from full_delivery_pipeline import run_full_delivery_pipeline
        import user_settings

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            with (
                patch.dict(
                    os.environ,
                    {
                        'LOCALAPPDATA': str(base),
                        'SW_AI_THEME': 'light',
                        'SW_AI_PREVIEW_CACHE_DIR': str(base / 'cache'),
                    },
                ),
                patch.object(user_settings, 'settings_path', lambda: base / 'settings.json'),
                patch.object(desktop_ui, '_THEME_PREFS', base / 'theme'),
                patch.object(desktop_ui, 'remember_theme', lambda _t: None),
            ):
                root = tk.Tk()
                try:
                    view = desktop_ui.Workbench(root)
                    root.geometry('1280x820+40+30')
                    root.update()

                    delivery = view.switch_page('delivery')
                    root.update()
                    self.assertEqual(delivery.active_delivery_tab, 'generate')

                    live_pack = Path(r'C:\Users\yue\Desktop\text\实机验证-20261121\batch5_full_delivery_live\650H_850_full_delivery_v1')
                    if (live_pack / 'full_delivery_manifest.json').is_file():
                        delivery.load_existing_pack_dir(live_pack)
                    else:
                        tpl_dir = detect_default_template_dir()
                        if tpl_dir is None:
                            self.skipTest('未找到模板目录且无实机交付样本')
                        pack_out = base / 'offline_full_pack'
                        run_full_delivery_pipeline(
                            pack_out,
                            template_dir=tpl_dir,
                            machine_name='1.0米无动力滚筒线',
                            thickness_mm=4.0,
                            order='ORD-MOCK',
                            revision='R01',
                            offline=True,
                            render_preview=True,
                        )
                        delivery.load_existing_pack_dir(pack_out)
                    root.update()

                    # 验证表格状态全部统一为绿色 '自检通过·待放行' / 'passed'
                    cids = delivery.draw_tree.get_children()
                    self.assertGreaterEqual(len(cids), 5)
                    for cid in cids:
                        vals = delivery.draw_tree.item(cid, 'values')
                        tags = delivery.draw_tree.item(cid, 'tags')
                        self.assertEqual(vals[2], '自检通过·待放行')
                        self.assertIn('passed', tags)
                        self.assertNotIn('合格', vals[2])

                    # 验证 5 阶段步进条已同步完成状态
                    self.assertIn('5张套图', delivery._stepper_nodes['five_sheets'][2].cget('text'))

                    # 点击五图胶囊自动跳转到 ② 五图核验与 BOM 编辑 子标签
                    delivery._sheet_pill_buttons['总图'].invoke()
                    root.update()
                    self.assertEqual(delivery.active_delivery_tab, 'inspect')
                    self.assertIn('总图', delivery.preview_title_var.get())

                    delivery.switch_delivery_tab('workshop')
                    root.update()
                    self.assertEqual(delivery.active_delivery_tab, 'workshop')
                    self.assertIn('production_approved = False', delivery.release_guard_var.get())

                    # 响应式 AI 抽屉：1280px 悬浮不挤占表单；1440px 并排停靠
                    view.ai_drawer_btn.invoke()
                    root.update()
                    self.assertTrue(view.ai_drawer.winfo_ismapped())
                    self.assertEqual(view.ai_drawer_mode, 'overlay')

                    root.geometry('1440x820+20+20')
                    root.update()
                    self.assertEqual(view.ai_drawer_mode, 'docked')

                    root.geometry('1280x820+40+30')
                    root.update()
                    self.assertEqual(view.ai_drawer_mode, 'overlay')

                    # AI 参数回填提案闭环：不写 CAD，仅亮出差异卡并人工点击确认才改写界面表单
                    view.ai_drawer_input.delete('1.0', 'end')
                    view.ai_drawer_input.insert('1.0', '订单号设为 ORD-AI-77，套数改为 3 套，板厚改成 3mm')
                    view._send_drawer_ai()
                    root.update()

                    self.assertTrue(view.ai_proposal_frame.winfo_ismapped())
                    diff_txt = view.ai_proposal_diff_var.get()
                    self.assertIn('ORD-AI-77', diff_txt)
                    self.assertIn('→ 3', diff_txt)

                    view.ai_apply_proposal_btn.invoke()
                    root.update()
                    self.assertFalse(view.ai_proposal_frame.winfo_ismapped())
                    self.assertEqual(delivery.shop_order_var.get(), 'ORD-AI-77')
                    self.assertEqual(delivery.sets_qty_var.get(), '3')
                    self.assertEqual(delivery.five_thickness_var.get(), '3')
                    self.assertFalse(delivery.is_busy())
                finally:
                    try:
                        view.close()
                    except Exception:
                        pass
                    try:
                        if root.winfo_exists():
                            root.destroy()
                    except Exception:
                        pass


if __name__ == '__main__':
    unittest.main()
