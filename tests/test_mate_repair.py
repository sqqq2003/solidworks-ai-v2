# -*- coding: utf-8 -*-
"""F3 装配配合诊断与无歧义修复建议离线测试。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from mate_repair import (
    diagnose_assembly_mates,
    format_mate_diagnosis_report,
    propose_mate_repairs,
)


def _healthy_assembly():
    return {
        "assembly_id": "QL-CONVEYOR-SUB",
        "components": [
            {
                "id": "frame",
                "fixed": True,
                "bbox_mm": [-50.0, -50.0, 0.0, 0.0, 50.0, 1000.0],
                "entities": {
                    "TopPlane": {"type": "PLANE", "geometry": "plane", "normal": [0.0, 0.0, 1.0], "origin_mm": [-25.0, 0.0, 500.0]},
                    "AxisLeft": {"type": "AXIS", "geometry": "cylinder", "axis": [1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 200.0], "radius_mm": 7.5},
                    "InnerFace": {"type": "FACE", "geometry": "plane", "normal": [1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 500.0]},
                },
            },
            {
                "id": "beam_left",
                "fixed": False,
                "expected_dof": 0,
                "bbox_mm": [0.0, -25.0, 100.0, 600.0, 25.0, 200.0],
                "entities": {
                    "AxisMain": {"type": "AXIS", "geometry": "cylinder", "axis": [1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 200.0], "radius_mm": 7.5},
                    "EndFace": {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 150.0]},
                    "BottomFace": {"type": "FACE", "geometry": "plane", "normal": [0.0, 0.0, -1.0], "origin_mm": [300.0, 0.0, 100.0]},
                },
            },
        ],
        "mates": [
            {
                "id": "Mate_Concentric_1",
                "type": "concentric",
                "references": [
                    {"component": "frame", "entity": "AxisLeft", "entity_type": "AXIS"},
                    {"component": "beam_left", "entity": "AxisMain", "entity_type": "AXIS"},
                ],
                "error_code": 0,
            },
            {
                "id": "Mate_Coincident_1",
                "type": "coincident",
                "references": [
                    {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                    {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
                ],
                "error_code": 0,
            },
            {
                "id": "Mate_Coincident_2",
                "type": "coincident",
                "references": [
                    {"component": "frame", "entity": "TopPlane", "entity_type": "PLANE"},
                    {"component": "beam_left", "entity": "BottomFace", "entity_type": "FACE"},
                ],
                "error_code": 0,
            },
        ],
        "interferences": [],
    }


def test_healthy_assembly_diagnosis_passes():
    diag = diagnose_assembly_mates(_healthy_assembly())
    assert diag["status"] == "healthy"
    assert diag["healthy_count"] == 3
    assert diag["broken_mates"] == []
    assert diag["over_constrained"] is False
    assert diag["under_constrained"] == []
    assert diag["interference_summary"]["status"] == "passed"
    assert diag["cad_executed"] is False
    assert diag["production_approved"] is False


def test_dangling_entity_after_component_replacement():
    asm = _healthy_assembly()
    asm["components"][1]["entities"] = {
        "AxisMain_v2": {"type": "AXIS", "geometry": "cylinder", "axis": [1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 200.0], "radius_mm": 7.5},
        "EndFace": asm["components"][1]["entities"]["EndFace"],
        "BottomFace": asm["components"][1]["entities"]["BottomFace"],
    }
    asm["mates"][0]["references"][1]["last_known_geometry"] = {
        "geometry": "cylinder",
        "axis": [1.0, 0.0, 0.0],
        "origin_mm": [0.0, 0.0, 200.0],
        "radius_mm": 7.5,
    }
    diag = diagnose_assembly_mates(asm, replaced_components=["beam_left"])
    assert diag["status"] == "needs_repair"
    assert len(diag["broken_mates"]) == 1
    assert diag["broken_mates"][0]["id"] == "Mate_Concentric_1"
    assert diag["broken_mates"][0]["issue"] == "component_replaced"


def test_missing_and_suppressed_component_detected():
    asm = _healthy_assembly()
    asm["components"][1]["suppressed"] = True
    diag_sup = diagnose_assembly_mates(asm)
    assert len(diag_sup["broken_mates"]) == 3
    assert diag_sup["broken_mates"][0]["issue"] == "component_suppressed"

    asm2 = _healthy_assembly()
    asm2["components"] = [asm2["components"][0]]
    diag_missing = diagnose_assembly_mates(asm2)
    assert diag_missing["broken_mates"][0]["issue"] == "component_missing"


def test_over_defined_error_code_5_detected():
    asm = _healthy_assembly()
    asm["mates"].append(
        {
            "id": "Mate_Redundant",
            "type": "distance",
            "distance_mm": 100.0,
            "references": [
                {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
            ],
            "error_code": 5,
        }
    )
    diag = diagnose_assembly_mates(asm)
    assert diag["over_constrained"] is True
    assert diag["status"] == "over_constrained"
    assert any(d["kind"] == "mate_over_defined" and d["mate_id"] == "Mate_Redundant" for d in diag["over_constrained_details"])
    assert any(b["id"] == "Mate_Redundant" and b["issue"] == "over_defined" for b in diag["broken_mates"])


def test_excess_dof_and_two_fixed_components_overconstrained():
    asm = _healthy_assembly()
    asm["components"][1]["fixed"] = True
    diag = diagnose_assembly_mates(asm)
    assert diag["over_constrained"] is True
    assert any(d["kind"] == "mate_between_two_fixed_components" for d in diag["over_constrained_details"])


def test_under_constrained_and_unanchored_detection():
    asm = _healthy_assembly()
    # 移除两条共面配合且新增一个完全无配合的自由组件
    asm["mates"] = [asm["mates"][0]]
    asm["components"].append({"id": "floating_guard", "fixed": False, "entities": {}})
    diag = diagnose_assembly_mates(asm)
    kinds = {u["component"]: u["kind"] for u in diag["under_constrained"]}
    assert kinds["beam_left"] == "remaining_dof"
    assert kinds["floating_guard"] == "unanchored"


def test_native_volume_and_offline_aabb_interference_summaries():
    asm_native = _healthy_assembly()
    asm_native["interferences"] = [{"components": ["frame", "beam_left"], "volume_mm3": 12.5}]
    diag_nat = diagnose_assembly_mates(asm_native)
    assert diag_nat["interference_summary"]["mode"] == "native_volume"
    assert diag_nat["interference_summary"]["status"] == "interferences_detected"
    assert diag_nat["interference_summary"]["interference_count"] == 1

    asm_aabb = _healthy_assembly()
    del asm_aabb["interferences"]
    # 令两组件包络明显重叠
    asm_aabb["components"][0]["bbox_mm"] = [-50.0, -50.0, 0.0, 50.0, 50.0, 1000.0]
    asm_aabb["components"][1]["bbox_mm"] = [10.0, -25.0, 100.0, 600.0, 25.0, 200.0]
    diag_aabb = diagnose_assembly_mates(asm_aabb)
    assert diag_aabb["interference_summary"]["mode"] == "offline_aabb_heuristic"
    assert diag_aabb["interference_summary"]["status"] == "candidates_detected"


def test_propose_repairs_with_explicit_mapping():
    asm = _healthy_assembly()
    asm["components"][1]["entities"]["AxisMain_NEW"] = asm["components"][1]["entities"].pop("AxisMain")
    diag = diagnose_assembly_mates(asm, replaced_components=["beam_left"])
    props = propose_mate_repairs(
        asm,
        diag,
        replaced_entities_map={"beam_left": {"AxisMain": "AxisMain_NEW"}},
    )
    assert props["status"] == "candidates_ready_for_confirmation"
    assert props["auto_repairable_count"] == 1
    assert props["ambiguous_count"] == 0
    assert props["repair_proposals"][0]["suggested_mate"]["references"][1]["entity"] == "AxisMain_NEW"
    assert props["production_approved"] is False


def test_propose_repairs_unique_geometry_match():
    asm = _healthy_assembly()
    asm["components"][1]["entities"]["RenamedFace"] = asm["components"][1]["entities"].pop("EndFace")
    asm["mates"][1]["references"][1]["last_known_geometry"] = {
        "geometry": "plane",
        "normal": [-1.0, 0.0, 0.0],
        "origin_mm": [0.0, 0.0, 150.0],
    }
    diag = diagnose_assembly_mates(asm, replaced_components=["beam_left"])
    props = propose_mate_repairs(asm, diag)
    assert props["status"] == "candidates_ready_for_confirmation"
    assert props["auto_repairable_count"] == 1
    assert props["repair_proposals"][0]["suggested_mate"]["references"][1]["entity"] == "RenamedFace"


def test_propose_repairs_ambiguous_candidates_never_guessed():
    asm = _healthy_assembly()
    del asm["components"][1]["entities"]["EndFace"]
    asm["components"][1]["entities"]["Face_Cand_A"] = {
        "type": "FACE",
        "geometry": "plane",
        "normal": [-1.0, 0.0, 0.0],
        "origin_mm": [0.0, 0.0, 150.0],
    }
    asm["components"][1]["entities"]["Face_Cand_B"] = {
        "type": "FACE",
        "geometry": "plane",
        "normal": [-1.0, 0.0, 0.0],
        "origin_mm": [1.0, 0.0, 151.0],
    }
    asm["mates"][1]["references"][1]["last_known_geometry"] = {
        "geometry": "plane",
        "normal": [-1.0, 0.0, 0.0],
        "origin_mm": [0.0, 0.0, 150.0],
    }
    diag = diagnose_assembly_mates(asm, replaced_components=["beam_left"])
    props = propose_mate_repairs(asm, diag)
    assert props["status"] == "review_required"
    assert props["ambiguous_count"] == 1
    assert props["auto_repairable_count"] == 0
    prop = props["repair_proposals"][0]
    assert prop["auto_repairable"] is False
    assert prop["status"] == "ambiguous_candidates"
    assert prop["suggested_mate"] is None
    assert len(prop["reference_proposals"][0]["candidates"]) == 2


def test_propose_repairs_zero_match_and_overdefined_review():
    asm = _healthy_assembly()
    del asm["components"][1]["entities"]["EndFace"]
    asm["mates"].append(
        {
            "id": "Mate_Extra",
            "type": "distance",
            "distance_mm": 10.0,
            "references": [
                {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                {"component": "beam_left", "entity": "BottomFace", "entity_type": "FACE"},
            ],
            "error_code": 5,
        }
    )
    diag = diagnose_assembly_mates(asm)
    props = propose_mate_repairs(asm, diag)
    assert props["status"] == "review_required"
    assert props["manual_review_count"] == 2
    by_id = {p["mate_id"]: p for p in props["repair_proposals"]}
    assert by_id["Mate_Coincident_1"]["status"] == "manual_selection_required"
    assert by_id["Mate_Extra"]["action"] == "suppress_or_review_mate"
    assert by_id["Mate_Extra"]["status"] == "engineering_review_required"


def test_format_mate_diagnosis_report_chinese():
    asm = _healthy_assembly()
    del asm["components"][1]["entities"]["EndFace"]
    diag = diagnose_assembly_mates(asm, replaced_components=["beam_left"])
    props = propose_mate_repairs(asm, diag)
    text = format_mate_diagnosis_report(diag, props)
    assert "装配配合诊断报告" in text
    assert "断裂/异常配合" in text
    assert "投产批准：False" in text


def test_no_top_level_com_import():
    spec = importlib.util.spec_from_file_location("_test_mate_repair_nocom", _ROOT / "src/mate_repair.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {"win32com": None, "win32com.client": None, "pythoncom": None, "win32api": None, "solidworks_generator": None},
    ):
        spec.loader.exec_module(mod)
    assert hasattr(mod, "diagnose_assembly_mates")


def test_duplicate_mate_and_duplicate_component_rejected():
    asm = _healthy_assembly()
    asm["components"].append(dict(asm["components"][0]))
    with pytest.raises(ValueError, match="重复的组件"):
        diagnose_assembly_mates(asm)

    asm2 = _healthy_assembly()
    asm2["mates"].append(dict(asm2["mates"][0]))
    with pytest.raises(ValueError, match="重复的配合"):
        diagnose_assembly_mates(asm2)
