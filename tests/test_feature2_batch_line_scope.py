# -*- coding: utf-8 -*-
"""功能 2 专项测试：特殊工艺文字空间作用域分析与一屏批量无注记件逐线审核。"""

from pathlib import Path
import sys
import tempfile
import time
import unittest

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


class BatchLineScopeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dxf_path = self.root / "multi_part_special_note.dxf"
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        # Part 1 (left, x=0..100): has a local marking/weld note next to its bend line
        msp.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
        msp.add_line((50, 0), (50, 60), dxfattribs={"color": 1})
        msp.add_text("激光打码做焊接定位线，不折弯", dxfattribs={"insert": (52, 70), "height": 5})

        # Part 2 (middle, x=500..620) & Part 3 (right, x=900..1020): plain bend parts far from the note
        for bx in (500, 900):
            msp.add_lwpolyline([(bx, 0), (bx + 120, 0), (bx + 120, 60), (bx, 60)], close=True)
            msp.add_line((bx + 60, 0), (bx + 60, 60), dxfattribs={"color": 1})
        doc.saveas(self.dxf_path)

    def test_spatial_scope_distinguishes_local_note_part_vs_plain_parts(self):
        from batch_line_reviews import load_batch_line_reviews
        from batch_line_scope import analyze_special_note_spatial_scope, save_batch_profile_reviews
        from cad_analyzer import analyze_cad_file
        from line_role_review import candidate_indices
        from sheet_batch_review import inspect_sheet_batch

        analysis = analyze_cad_file(self.dxf_path)
        scope = analyze_special_note_spatial_scope(analysis)
        self.assertFalse(scope["scope_auto_approved"])
        self.assertTrue(scope["proximity_is_evidence_not_proof"])
        self.assertEqual(scope["global_unpositioned_special_notes"], [])
        self.assertEqual(scope["positioned_special_note_count"], 1)

        profiles = scope["profiles"]
        local_true = [idx for idx, info in profiles.items() if info["has_local_special_note"]]
        local_false = [idx for idx, info in profiles.items() if not info["has_local_special_note"]]
        self.assertEqual(len(local_true), 1)
        self.assertEqual(len(local_false), 2)

        batch_report = inspect_sheet_batch(self.dxf_path)
        self.assertIn("special_note_scope", batch_report)
        flagged = [c for c in batch_report["candidates"] if c["has_local_special_note"]]
        self.assertEqual(len(flagged), 1)

        # Save batch reviews ONLY for the 2 plain parts
        roles_map = {idx: {bi: "bend" for bi in candidate_indices(analysis, idx)} for idx in local_false}
        entries = save_batch_profile_reviews(analysis, roles_map, self.root / "batch_reviews", confirmed_by="王工")
        self.assertEqual(len(entries), 2)
        loaded = load_batch_line_reviews(analysis, entries)
        self.assertEqual(set(loaded.keys()), set(local_false))

    def test_gui_batch_line_window_blocks_local_note_and_allows_plain_multi_confirm(self):
        import tkinter as tk
        from ui.batch_line_roles import BatchLineRoleWindow

        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("Tk display unavailable")
        root.withdraw()
        self.addCleanup(root.destroy)

        win = BatchLineRoleWindow(
            root,
            self.dxf_path,
            lambda data: True,
            batch_review_dir=self.root / "ui_batch_reviews",
        )
        self.addCleanup(win.close)
        deadline = time.monotonic() + 10.0
        while win.busy and time.monotonic() < deadline:
            root.update()
            time.sleep(0.01)

        self.assertIsNotNone(win.scope_info)
        flagged_iid = next(idx for idx, row in win.scope_info["profiles"].items() if row["has_local_special_note"])
        plain_iids = [idx for idx, row in win.scope_info["profiles"].items() if not row["has_local_special_note"]]

        # Refuses batch-confirming a profile that has a local special note
        win.batch_reviewer.set("王工")
        win.batch_confirmed.set(True)
        win.tree.selection_set([str(flagged_iid), str(plain_iids[0])])
        self.assertFalse(win.batch_confirm_plain_bends())
        self.assertIn("局部注记", win.status.get())

        # Allows batch-confirming the plain profiles together
        win.tree.selection_set([str(i) for i in plain_iids])
        self.assertTrue(win.batch_confirm_plain_bends())
        self.assertEqual(len(win.entries), 2)
        self.assertFalse(win.batch_confirmed.get())


if __name__ == "__main__":
    unittest.main()
