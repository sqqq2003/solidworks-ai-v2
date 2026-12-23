# -*- coding: utf-8 -*-
"""Priority 3 回归测试：内置 AI 工具统一、首页/抽屉同步、唯一主题色表与去硬编码模板路径。"""

from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import ezdxf

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(_ROOT / 'src'))
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))


def _tk_usable() -> bool:
    if 'conda' in sys.version.lower() or os.path.exists(os.path.join(sys.base_prefix, 'conda-meta')):
        return False
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.update_idletasks()
        r.destroy()
        return True
    except Exception:
        return False


class Priority3AIToolsAndThemeUnitTests(unittest.TestCase):
    def test_cylinder_removed_and_new_readonly_mcp_parity_tools_work(self):
        from ai_assistant.tools import CALCULATIONS, call_readonly_tool

        self.assertNotIn('cylinder', CALCULATIONS)
        with self.assertRaises(ValueError):
            call_readonly_tool('calculate_mechanics', {'kind': 'cylinder', 'inputs_json': '{}'})

        # 1. Craft config tool
        craft = call_readonly_tool('get_factory_craft_config', {})
        self.assertFalse(craft['cad_executed'])
        self.assertFalse(craft['native_write_allowed'])
        self.assertFalse(craft['production_approved'])
        self.assertTrue(craft['active_bend_table_sha256'])
        self.assertIn('bend_rules', craft['config'])

        # 2. Smart drawing layout recommendation tool
        rec = call_readonly_tool(
            'recommend_drawing_layout',
            {'length_mm': 1000, 'width_mm': 600, 'height_mm': 700, 'preferred_sheet': 'A3'},
        )
        self.assertFalse(rec['cad_executed'])
        self.assertFalse(rec['production_approved'])
        self.assertIn(rec['sheet'], {'A4', 'A3', 'A2', 'A1', 'A0'})

        # 3 & 4. Selected DXF DFM & layout collision tools (strictly bound to selected_drawing)
        with self.assertRaises(ValueError):
            call_readonly_tool('inspect_selected_dxf_dfm', {'thickness_mm': 2.0, 'radius_mm': 1.0})
        with self.assertRaises(ValueError):
            call_readonly_tool('inspect_selected_dxf_layout_collisions', {'path': 'C:/evil.dxf'})

        with tempfile.TemporaryDirectory() as tmp:
            dxf_p = Path(tmp) / 'part.dxf'
            doc = ezdxf.new('R2010')
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100), (0, 0)])
            msp.add_circle((50, 50), 6.0)
            msp.add_text('NOTE_A', dxfattribs={'height': 4.0, 'insert': (20, 20)})
            msp.add_text('NOTE_B', dxfattribs={'height': 4.0, 'insert': (21, 21)})
            doc.saveas(str(dxf_p))

            dfm = call_readonly_tool(
                'inspect_selected_dxf_dfm',
                {'thickness_mm': 2.0, 'radius_mm': 1.0},
                selected_drawing=str(dxf_p),
            )
            self.assertFalse(dfm['cad_executed'])
            self.assertFalse(dfm['production_approved'])
            self.assertEqual(dfm['source_name'], 'part.dxf')

            lay = call_readonly_tool(
                'inspect_selected_dxf_layout_collisions',
                {},
                selected_drawing=str(dxf_p),
            )
            self.assertFalse(lay['cad_executed'])
            self.assertFalse(lay['production_approved'])
            self.assertNotIn('dxf_path', lay)
            self.assertGreaterEqual(lay['before_overlaps'], 1)
            self.assertEqual(lay['after_overlaps'], 0)

    def test_theme_palette_single_source_of_truth(self):
        import ui.desktop as desktop
        import ui.workbench_context as wc

        self.assertIs(desktop._THEMES, wc.THEME_PALETTES)
        for mode in ('light', 'dark'):
            pal = wc.get_palette(mode)
            for token in ('SURFACE_ELEVATED', 'STRIPE', 'SHADOW', 'NAV', 'AI_BG', 'ACCENT'):
                self.assertIn(token, pal)

    def test_chutu_template_dir_discovery_respects_env_and_degrades_gracefully(self):
        import five_sheet_drawing as fsd
        import factory_craft_settings as fcs

        with tempfile.TemporaryDirectory() as tmp:
            tdir = Path(tmp) / 'tpl_env'
            tdir.mkdir()
            (tdir / 'reference_写全.dxf').write_text('0\nEOF\n', encoding='utf-8')
            (tdir / 'banjin_template.dxf').write_text('0\nEOF\n', encoding='utf-8')

            with patch.dict(os.environ, {'SW_AI_CHUTU_TEMPLATE_DIR': str(tdir)}):
                self.assertEqual(fsd.detect_default_template_dir(), tdir)
                self.assertEqual(fcs._detect_initial_chutu_template_dir(), str(tdir))

        # 无模板目录时不残留不存在的硬编码路径
        with patch.dict(os.environ, {'SW_AI_CHUTU_TEMPLATE_DIR': ''}), \
             patch.object(Path, 'is_dir', return_value=False):
            self.assertEqual(fcs._detect_initial_chutu_template_dir(), '')


@unittest.skipUnless(_tk_usable(), '当前环境不支持 Tk GUI 测试')
class Priority3HomeDrawerSyncUITests(unittest.TestCase):
    def test_home_proposal_syncs_drawer_persists_and_clears_on_new_task(self):
        import tkinter as tk
        from ui.desktop import Workbench
        from workbench_state import WorkspaceStore

        with tempfile.TemporaryDirectory() as tmp:
            store = WorkspaceStore(Path(tmp) / 'workbench.sqlite3')
            root = tk.Tk()
            root.withdraw()
            view = Workbench(root)
            view.workspace_store = store
            try:
                view._composer_focus()
                view.composer.insert('1.0', '订单号改为 ORD-2026-99，生产套数改为 3')
                view.send_instruction()
                root.update_idletasks()

                # 首页输入框也触发 AI 提案卡片并同步到 AI 侧栏与持久化
                self.assertTrue(view.ai_drawer_open)
                self.assertTrue(len(view._pending_ai_proposals) >= 2)
                drawer_txt = view.ai_drawer_log.get('1.0', 'end')
                self.assertIn('ORD-2026-99', drawer_txt)
                self.assertTrue(len(view.saved_drawer_messages) >= 2)

                # 应用提案写入表单（预览态，未启动 CAD）
                view.apply_pending_ai_proposals()
                self.assertEqual(view.pages['delivery'].shop_order_var.get(), 'ORD-2026-99')
                self.assertEqual(view.pages['delivery'].sets_qty_var.get(), '3')
                self.assertIn('已回填表单', view.ai_drawer_log.get('1.0', 'end'))

                # 持久化恢复时同时恢复首页与抽屉记录
                saved_state = store.load()
                self.assertTrue(saved_state.get('drawer_messages'))

                # 新建任务同步清空首页对话、抽屉日志与待确认提案
                view.new_task()
                root.update_idletasks()
                self.assertEqual(view.saved_messages, [])
                self.assertEqual(view.saved_drawer_messages, [])
                self.assertEqual(view.ai_drawer_log.get('1.0', 'end').strip(), '')
                self.assertEqual(view._pending_ai_proposals, [])

                # 归档前记录可通过 restore_workspace 还原回抽屉
                archived = store.conversations()
                self.assertTrue(archived)
                view.restore_workspace(store, archived[0]['id'])
                root.update_idletasks()
                self.assertIn('ORD-2026-99', view.ai_drawer_log.get('1.0', 'end'))
            finally:
                try:
                    view.ctx.release_cad_lock()
                    view.close()
                except Exception:
                    try:
                        root.destroy()
                    except Exception:
                        pass


if __name__ == '__main__':
    unittest.main()
