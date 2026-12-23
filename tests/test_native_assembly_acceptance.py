# -*- coding: utf-8 -*-
"""Offline unit tests for assembly resize preview, weldment grouping, missing-part audit, and mate_check bridge."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from a01_next.mate_check import check_mates
from a01_parametric.solver import solve_spec
from native_assembly_acceptance import (
    audit_assembly_references_native,
    classify_weldment_groups,
    preview_conveyor_assembly_resize,
)


class NativeAssemblyAcceptanceOfflineTests(unittest.TestCase):
    def test_preview_linked_parameters_and_bounds_guard(self):
        preview = preview_conveyor_assembly_resize(
            base_roller_length_mm=680.0,
            target_roller_length_mm=800.0,
            rail_length_mm=1100.0,
        )
        self.assertEqual(preview["status"], "preview_ready")
        self.assertFalse(preview["cad_executed"])
        self.assertFalse(preview["production_approved"])
        self.assertEqual(preview["delta_width_mm"], 120.0)
        self.assertEqual(len(preview["linked_parameters"]), 4)

        for invalid in (-10.0, 0.0, 150.0, 2500.0, float("nan")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                preview_conveyor_assembly_resize(base_roller_length_mm=680.0, target_roller_length_mm=invalid)

    def test_weldment_grouping_excludes_suppressed_and_classifies_all(self):
        rows = [
            {"name": "机架纵梁-1", "path": "C:/iso/机架纵梁_方管50x50x3.SLDPRT", "suppressed": False, "category": "方管", "position_mm": [0, 0, 0]},
            {"name": "机架纵梁-2", "path": "C:/iso/机架纵梁_方管50x50x3.SLDPRT", "suppressed": False, "category": "方管", "position_mm": [860, 0, 0]},
            {"name": "端联接角码-1", "path": "C:/iso/端联接角码_钣金t3.SLDPRT", "suppressed": False, "category": "钣金", "position_mm": [-40, 55, 60]},
            {"name": "动力滚筒-1", "path": "C:/iso/动力滚筒_L800.SLDPRT", "suppressed": False, "category": "滚筒", "position_mm": [430, 0, 300]},
            {"name": "动力滚筒-2", "path": "C:/iso/动力滚筒_L800.SLDPRT", "suppressed": True, "category": "滚筒", "position_mm": None},
        ]
        grouped = classify_weldment_groups(rows)
        self.assertTrue(grouped["all_classified"])
        self.assertEqual(grouped["counts"], {"钣金": 1, "滚筒_车件": 1, "方管": 2, "未分类": 0})
        self.assertEqual(grouped["total_active"], 4)

    def test_reference_audit_detects_missing_part_without_fake_substitute(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            asm = folder / "test.SLDASM"
            part_ok = folder / "rail.SLDPRT"
            part_missing = folder / "missing_pin.SLDPRT"
            asm.write_bytes(b"asm")
            part_ok.write_bytes(b"prt")

            fake_app = SimpleNamespace(
                GetDocumentDependencies2=lambda _doc, _trav, _search, _ro: [
                    "rail",
                    str(part_ok),
                    "missing_pin",
                    str(part_missing),
                ]
            )
            audit = audit_assembly_references_native(fake_app, None, asm)
            self.assertEqual(audit["status"], "missing_references_detected")
            self.assertEqual(audit["present_count"], 1)
            self.assertEqual(audit["missing_count"], 1)
            self.assertEqual(audit["fabricated_substitutes"], 0)
            self.assertFalse(part_missing.exists())

    def test_mate_check_default_remains_scaffold_until_native_requested(self):
        plan = solve_spec()
        default_res = check_mates(plan)
        self.assertEqual(default_res["status"], "scaffold")
        self.assertFalse(default_res["mates_solved"])
        custom = check_mates(plan, checker=lambda _p: {"status": "native_mates_verified", "mates_solved": True, "cad_executed": True, "sw_live": "verified_on_windows_sw2025"})
        self.assertTrue(custom["mates_solved"])
        self.assertEqual(custom["sw_live"], "verified_on_windows_sw2025")


if __name__ == "__main__":
    unittest.main()
