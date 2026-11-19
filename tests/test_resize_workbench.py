# -*- coding: utf-8 -*-
"""改型闭环桌面工作台（F1–F5 串联）无头逻辑与 Tk 界面测试。"""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if str(_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(_ROOT / "src"))

from ui.resize_workbench import (
    run_drawing_bom_sync,
    run_feature_plan_and_verify,
    run_mate_diagnosis_and_proposals,
    run_rules_and_impact,
    sample_ql5050px_widening_fixture,
    save_json_report,
)


def test_sample_fixture_rules_and_impact_closed_loop():
    fx = sample_ql5050px_widening_fixture()
    assert fx["sample_only"] is True
    res = run_rules_and_impact(fx["ruleset"], fx["catalog"], fx["before_inputs"], fx["after_inputs"])
    assert res["cad_executed"] is False
    assert res["production_approved"] is False
    assert res["evaluation"]["status"] == "ok"
    affected_ids = {row["id"] for row in res["impact"]["affected_parts"]}
    assert {"beam_left", "beam_right", "roller_main"} <= affected_ids
    reusable_ids = {row["id"] for row in res["impact"]["reusable_parts"]}
    assert "motor_std" in reusable_ids
    assert "变更影响分析报告" in res["report_text"]


def test_run_feature_plan_and_verify_reports_both():
    before = {
        "part_id": "QL-BEAM-L",
        "configuration": "默认",
        "rebuilt": True,
        "features": [
            {"name": "横梁基体", "type": "BaseFlange", "suppressed": False, "error_code": 0, "dimensions": {"D1@横梁基体": 600.0}},
            {"name": "折弯1", "type": "SketchedBend", "suppressed": False, "error_code": 0, "dimensions": {}},
        ],
        "holes": [
            {"id": "H1", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [25.0, 25.0, 0.0]},
            {"id": "H2", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [675.0, 25.0, 0.0]},
        ],
        "bends": [{"id": "折弯1", "direction": "up", "angle_deg": 90.0, "radius_mm": 1.0, "position_mm": 50.0}],
    }
    after = dict(before)
    req = {
        "part_id": "QL-BEAM-L",
        "configuration": "默认",
        "preserve_features": ["横梁基体", "折弯1"],
        "modifications": [
            {
                "id": "m1",
                "kind": "dimension",
                "feature": "横梁基体",
                "parameter": "D1@横梁基体",
                "expected_before": 600.0,
                "target_value": 700.0,
                "unit": "mm",
                "confirmed": True,
            }
        ],
    }
    res = run_feature_plan_and_verify(
        req,
        before,
        after,
        expectations={"expected_pitches": [{"hole_a": "H1", "hole_b": "H2", "expected_mm": 650.0, "axis": "x"}]},
    )
    assert res["plan"]["status"] == "ready"
    assert res["verification"]["status"] == "verified_pending_engineering"
    assert res["cad_executed"] is False
    assert res["production_approved"] is False
    assert "特征修改规划摘要" in res["report_text"]
    assert "特征级核验报告" in res["report_text"]


def test_run_mate_diagnosis_preserves_ambiguity():
    asm_state = {
        "assembly_id": "QL-ASM",
        "components": [
            {"id": "frame", "fixed": True, "entities": {"F1": {"type": "FACE", "geometry": "plane"}}},
            {
                "id": "beam",
                "fixed": False,
                "entities": {
                    "Cand_A": {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 100.0]},
                    "Cand_B": {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [1.0, 0.0, 100.0]},
                },
            },
        ],
        "mates": [
            {
                "id": "M1",
                "type": "coincident",
                "references": [
                    {"component": "frame", "entity": "F1", "entity_type": "FACE"},
                    {
                        "component": "beam",
                        "entity": "OldFace",
                        "entity_type": "FACE",
                        "last_known_geometry": {"geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 100.0]},
                    },
                ],
                "error_code": 0,
            }
        ],
    }
    res = run_mate_diagnosis_and_proposals(asm_state, replaced_components=["beam"])
    assert res["proposals"]["status"] == "review_required"
    assert res["proposals"]["ambiguous_count"] == 1
    assert res["cad_executed"] is False
    assert res["production_approved"] is False
    assert "装配配合诊断报告" in res["report_text"]


def test_run_drawing_bom_sync_flags_stale_mismatch():
    payload = {
        "model_parts": [{"part_id": "beam", "part_number": "PN-1", "dimensions_mm": {"length": 700.0}, "material": "Q235", "modified_at": "2026-11-19"}],
        "drawing_parts": [{"part_id": "beam", "part_number": "PN-1", "annotated_dimensions_mm": {"length": 600.0}, "title_block": {"material": "Q235", "part_number": "PN-1", "modified_date": "2026-11-10"}}],
        "bom_entries": [{"part_number": "PN-1", "description": "横梁", "quantity": 2}],
        "assembly_parts": [{"part_number": "PN-1", "description": "横梁", "quantity": 2, "type": "part", "module": "frame", "modified_at": "2026-11-19"}],
        "available_drawings": [{"part_number": "PN-1", "drawing_path": "PN-1.SLDDRW", "modified_at": "2026-11-19"}],
    }
    res = run_drawing_bom_sync(payload)
    assert res["sync"]["status"] == "out_of_sync"
    assert res["sync"]["summary"]["dimension_mismatch"] == 1
    assert res["production_approved"] is False
    assert "图纸/BOM 同步检查报告" in res["report_text"]


def test_save_json_report_refuses_overwrite():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "report.json"
        save_json_report({"ok": True, "production_approved": False}, out)
        assert out.is_file()
        with pytest.raises(FileExistsError):
            save_json_report({"ok": False}, out)


def test_ui_module_has_no_top_level_tk_or_com_import():
    spec = importlib.util.spec_from_file_location("_test_resize_workbench_clean", _ROOT / "ui/resize_workbench.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {"tkinter": None, "win32com": None, "win32com.client": None, "pythoncom": None, "win32api": None, "solidworks_generator": None},
    ):
        spec.loader.exec_module(mod)
    assert hasattr(mod, "open_resize_workbench")


@unittest.skipUnless(os.environ.get("DISPLAY") or os.name == "nt", "desktop display unavailable")
class ResizeWorkbenchTkTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench

        self.root = tk.Tk()
        self.view = Workbench(self.root)
        self.root.update()
        self.addCleanup(self.view.close)

    def test_sidebar_reorganization_keeps_all_nav_buttons_mapped(self):
        expected_keys = {"unified", "sheet", "ql5050px", "parametric", "existing_part_resize", "resize_workbench"}
        self.assertTrue(expected_keys <= set(self.view.nav_buttons))
        for key in expected_keys:
            btn = self.view.nav_buttons[key]
            self.assertTrue(btn.winfo_ismapped(), f"{key} 侧栏按钮未映射")

    def test_open_resize_workbench_and_run_sample_without_cad_job(self):
        self.view.nav_buttons["resize_workbench"].invoke()
        self.root.update()
        win = self.view.resize_workbench_window
        self.assertEqual(win.title(), "改型闭环核验")
        controls = win._workbench_controls
        controls["load_sample"]()
        res = controls["run_rules"]()
        self.root.update()
        self.assertIsNotNone(res)
        self.assertFalse(res["production_approved"])
        self.assertIn("变更影响分析报告", controls["t1_text"].get("1.0", "end"))
        self.assertEqual(self.view.state["jobs"], [])
        win.destroy()
