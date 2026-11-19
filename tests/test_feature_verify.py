# -*- coding: utf-8 -*-
"""F2 特征级核验与只读采集离线测试。"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from feature_verify import (
    capture_part_features_native,
    format_verification_report,
    verify_bends,
    verify_configuration_and_tree,
    verify_hole_pitches,
    verify_holes_on_faces,
    verify_part_features,
    verify_slots,
)


def _baseline_part():
    return {
        "part_id": "QL-BRACKET-01",
        "configuration": "默认",
        "rebuilt": True,
        "features": [
            {"name": "基体法兰1", "type": "BaseFlange", "suppressed": False, "error_code": 0},
            {"name": "折弯1", "type": "SketchedBend", "suppressed": False, "error_code": 0},
            {"name": "安装孔1", "type": "HoleWzd", "suppressed": False, "error_code": 0},
        ],
        "holes": [
            {
                "id": "H1",
                "face_id": "FaceTop",
                "face_normal": [0.0, 0.0, 1.0],
                "through_all": True,
                "penetrated": True,
                "depth_mm": 3.0,
                "plate_thickness_mm": 3.0,
                "center_mm": [20.0, 25.0, 0.0],
            },
            {
                "id": "H2",
                "face_id": "FaceTop",
                "face_normal": [0.0, 0.0, 1.0],
                "through_all": True,
                "penetrated": True,
                "depth_mm": 3.0,
                "plate_thickness_mm": 3.0,
                "center_mm": [120.0, 25.0, 0.0],
            },
        ],
        "bends": [
            {"id": "折弯1", "direction": "up", "angle_deg": 90.0, "radius_mm": 1.0, "position_mm": 40.0}
        ],
        "slots": [
            {"id": "S1", "face_id": "FaceFront", "length_mm": 30.0, "width_mm": 8.0, "through_all": True, "penetrated": True}
        ],
        "mate_references": [{"name": "轴线参考1", "present": True}],
    }


def test_holes_on_faces_and_normal_match():
    holes = _baseline_part()["holes"]
    ok = verify_holes_on_faces(holes, expected_faces={"H1": "FaceTop", "H2": [0.0, 0.0, 1.0]})
    assert ok["passed"] is True
    assert ok["holes_on_correct_face"] is True
    assert ok["through_all_penetration"] is True

    bad = verify_holes_on_faces(holes, expected_faces={"H1": "FaceBottom", "H2": [1.0, 0.0, 0.0]})
    assert bad["passed"] is False
    assert bad["holes_on_correct_face"] is False
    kinds = {i["kind"] for i in bad["issues"]}
    assert {"face_id_mismatch", "face_normal_mismatch"} <= kinds


def test_through_all_and_blind_penetration_checks():
    holes = [
        {
            "id": "H_thru_bad",
            "face_id": "FaceA",
            "through_all": True,
            "penetrated": False,
            "depth_mm": 2.0,
            "plate_thickness_mm": 3.0,
        },
        {
            "id": "H_blind_bad",
            "face_id": "FaceA",
            "through_all": False,
            "penetrated": True,
        },
    ]
    res = verify_holes_on_faces(holes)
    assert res["passed"] is False
    assert res["through_all_penetration"] is False
    kinds = {i["kind"] for i in res["issues"]}
    assert "through_hole_not_penetrated" in kinds
    assert "insufficient_through_depth" in kinds
    assert "blind_hole_penetrated" in kinds


def test_hole_pitches_euclidean_and_axis_and_missing():
    holes = _baseline_part()["holes"]
    ok = verify_hole_pitches(
        holes,
        [
            {"hole_a": "H1", "hole_b": "H2", "expected_mm": 100.0, "axis": "x"},
            {"hole_a": "H1", "hole_b": "H2", "expected_mm": 100.0, "axis": "euclidean"},
        ],
    )
    assert ok["passed"] is True

    bad = verify_hole_pitches(
        holes,
        [
            {"hole_a": "H1", "hole_b": "H2", "expected_mm": 110.0, "axis": "x"},
            {"hole_a": "H1", "hole_b": "H_MISSING", "expected_mm": 50.0, "axis": "y"},
        ],
    )
    assert bad["passed"] is False
    kinds = {i["kind"] for i in bad["issues"]}
    assert {"pitch_out_of_tolerance", "missing_hole_center"} == kinds


def test_verify_bends_direction_angle_position_and_count():
    before = _baseline_part()["bends"]
    # 意外翻转折弯方向
    flipped = [{"id": "折弯1", "direction": "down", "angle_deg": 90.0, "radius_mm": 1.0, "position_mm": 40.0}]
    res_flip = verify_bends(before, flipped)
    assert res_flip["passed"] is False
    assert res_flip["bend_direction_preserved"] is False

    # 显式允许修改位置和角度
    moved = [{"id": "折弯1", "direction": "up", "angle_deg": 120.0, "radius_mm": 1.0, "position_mm": 55.0}]
    res_ok = verify_bends(before, moved, expected_changes={"折弯1": {"angle_deg": 120.0, "position_mm": 55.0}})
    assert res_ok["passed"] is True
    assert res_ok["bend_direction_preserved"] is True
    assert res_ok["bend_count_preserved"] is True

    # 折弯条数缺失
    res_missing = verify_bends(before, [])
    assert res_missing["passed"] is False
    assert res_missing["bend_count_preserved"] is False


def test_verify_slots():
    slots = _baseline_part()["slots"]
    assert verify_slots(slots, {"S1": {"length_mm": 30.0, "width_mm": 8.0, "face_id": "FaceFront", "through_all": True}})["passed"] is True

    bad = verify_slots(slots, {"S1": {"length_mm": 45.0, "width_mm": 8.0}})
    assert bad["passed"] is False
    assert bad["issues"][0]["kind"] == "length_mm_mismatch"


def test_verify_configuration_and_tree_failures():
    before = _baseline_part()
    after = _baseline_part()
    after["configuration"] = "错误配置"
    after["rebuilt"] = False
    after["features"] = [
        {"name": "基体法兰1", "type": "BaseFlange", "suppressed": False, "error_code": 0},
        {"name": "折弯1", "type": "SketchedBend", "suppressed": False, "error_code": 15},
        # 安装孔1 丢失
    ]
    after["mate_references"] = [{"name": "轴线参考1", "present": False}]

    res = verify_configuration_and_tree(before, after, expected_configuration="默认", preserve_features=["基体法兰1", "安装孔1"])
    assert res["passed"] is False
    assert res["configuration_ok"] is False
    assert res["feature_tree_ok"] is False
    assert res["mate_references_ok"] is False


def test_verify_part_features_combined_with_geometry_evidence():
    before = _baseline_part()
    after = _baseline_part()
    after["slots"][0]["length_mm"] = 45.0

    geom_before = {
        "schema_version": 1,
        "identity": {"source_sha256": "a" * 64, "document_key": "BRACKET", "configuration": "默认", "document_confirmed": True, "configuration_confirmed": True},
        "rebuilt": True,
        "body_count": 1,
        "bounds_mm": [0.0, 0.0, 0.0, 140.0, 50.0, 3.0],
        "volume_mm3": 20500.0,
        "dimensions_mm": {"slot_len": 30.0},
    }
    geom_after = {
        **geom_before,
        "dimensions_mm": {"slot_len": 45.0},
    }
    checks = [{"field": "dimension:slot_len", "mode": "target", "unit": "mm", "value": 45.0, "tolerance": 0.05}]

    report = verify_part_features(
        before,
        after,
        expectations={
            "expected_configuration": "默认",
            "expected_faces": {"H1": "FaceTop", "H2": "FaceTop"},
            "expected_pitches": [{"hole_a": "H1", "hole_b": "H2", "expected_mm": 100.0, "axis": "x"}],
            "expected_slots": {"S1": {"length_mm": 45.0, "width_mm": 8.0}},
        },
        geometry_before=geom_before,
        geometry_after=geom_after,
        geometry_checks=checks,
        step_id="slot_resize_check",
    )
    assert report["status"] == "verified_pending_engineering"
    assert report["geometry_comparison"]["status"] == "observations_consistent_pending_engineering"
    assert report["production_approved"] is False
    assert report["cad_executed"] is False

    # 包络/体积对比失败必须传导为整体验证失败
    bad_checks = [{"field": "dimension:slot_len", "mode": "target", "unit": "mm", "value": 60.0, "tolerance": 0.05}]
    failed_report = verify_part_features(
        before,
        after,
        expectations={"expected_slots": {"S1": {"length_mm": 45.0}}},
        geometry_before=geom_before,
        geometry_after=geom_after,
        geometry_checks=bad_checks,
        step_id="slot_resize_check_fail",
    )
    assert failed_report["status"] == "failed"
    assert "特征级核验报告" in format_verification_report(report)


def test_capture_part_features_native_readonly():
    class FakeDim:
        def __init__(self, full_name, kind, sys_val):
            self.FullName = full_name
            self._kind = kind
            self.SystemValue = sys_val

        def GetType(self):
            return self._kind

    class FakeDisp:
        def __init__(self, dim):
            self._dim = dim

        def GetDimension2(self, idx):
            return self._dim

    class FakeFeat:
        def __init__(self, name, ftype, dims=(), code=0):
            self.Name = name
            self._ftype = ftype
            self._dims = [FakeDisp(d) for d in dims]
            self._code = code
            self._next = None

        def GetTypeName2(self):
            return self._ftype

        def IsSuppressed(self):
            return False

        def GetFirstDisplayDimension(self):
            return self._dims[0] if self._dims else None

        def GetNextDisplayDimension(self, cur):
            idx = self._dims.index(cur)
            return self._dims[idx + 1] if idx + 1 < len(self._dims) else None

        def GetNextFeature(self):
            return self._next

        def GetErrorCode2(self, warn):
            return (self._code, False)

    class FakeSurf:
        def IsCylinder(self):
            return True

        @property
        def CylinderParams(self):
            return (0.02, 0.025, 0.0, 0.0, 0.0, 1.0, 0.005)

    class FakeBody:
        def GetFaces(self):
            return [SimpleNamespace(GetSurface=lambda: FakeSurf())]

    f0 = FakeFeat("历史记录", "HistoryFolder")
    f1 = FakeFeat("基体法兰1", "BaseFlange", [FakeDim("D1@基体法兰1@part", 0, 0.0025)])
    f2 = FakeFeat("折弯1", "SketchedBend", [FakeDim("D1@折弯1@part", 1, 1.5707963267948966)])
    f0._next = f1
    f1._next = f2
    model = SimpleNamespace(
        ConfigurationManager=SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name="默认")),
        FirstFeature=lambda: f0,
        GetBodies2=lambda kind, include: [FakeBody()],
    )

    snap = capture_part_features_native(model, part_id="PART-RO", expected_configuration="默认")

    assert snap["configuration"] == "默认"
    assert snap["rebuilt"] is True
    assert snap["capture_mode"] == "readonly_native"
    assert snap["cad_executed"] is False
    assert snap["production_approved"] is False
    base_f = next(f for f in snap["features"] if f["name"] == "基体法兰1")
    bend_f = next(f for f in snap["features"] if f["name"] == "折弯1")
    assert base_f["dimensions"]["D1@基体法兰1"] == pytest.approx(2.5)
    assert base_f["dimension_units"]["D1@基体法兰1"] == "mm"
    assert bend_f["dimensions"]["D1@折弯1"] == pytest.approx(90.0)
    assert bend_f["dimension_units"]["D1@折弯1"] == "deg"
    # HistoryFolder 等文件夹绝不能误判为折弯特征
    assert [b["id"] for b in snap["bends"]] == ["折弯1"]
    assert snap["holes"][0]["diameter_mm"] == pytest.approx(10.0)


def test_no_top_level_com_import():
    spec = importlib.util.spec_from_file_location("_test_feature_verify_nocom", _ROOT / "src/feature_verify.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {"win32com": None, "win32com.client": None, "pythoncom": None, "win32api": None, "solidworks_generator": None},
    ):
        spec.loader.exec_module(mod)
    assert hasattr(mod, "verify_part_features")


def test_holes_missing_face_id_and_missing_expected_hole():
    holes = [{"id": "H1", "face_id": "", "through_all": True, "penetrated": True}]
    res = verify_holes_on_faces(holes, expected_faces={"H1": "FaceTop", "H2": "FaceTop"})
    assert res["passed"] is False
    kinds = {i["kind"] for i in res["issues"]}
    assert {"missing_face_id", "face_id_mismatch", "missing_expected_hole"} <= kinds


def test_holes_missing_normal_when_vector_expected():
    holes = [{"id": "H1", "face_id": "FaceTop", "through_all": True, "penetrated": True}]
    res = verify_holes_on_faces(holes, expected_faces={"H1": [0.0, 0.0, 1.0]})
    assert res["passed"] is False
    assert res["issues"][0]["kind"] == "missing_face_normal"


def test_hole_pitches_y_z_and_boolean_rejected():
    holes = [
        {"id": "A", "center_mm": [10.0, 20.0, 5.0]},
        {"id": "B", "center_mm": [10.0, 80.0, 15.0]},
    ]
    ok = verify_hole_pitches(
        holes,
        [
            {"hole_a": "A", "hole_b": "B", "expected_mm": 60.0, "axis": "y"},
            {"hole_a": "A", "hole_b": "B", "expected_mm": 10.0, "axis": "z"},
        ],
    )
    assert ok["passed"] is True
    with pytest.raises(ValueError, match="布尔"):
        verify_hole_pitches(holes, [{"hole_a": "A", "hole_b": "B", "expected_mm": True, "axis": "x"}])


def test_verify_bends_angle_and_radius_mismatch():
    before = [{"id": "B1", "direction": "up", "angle_deg": 90.0, "radius_mm": 1.0, "position_mm": [10.0, 0.0]}]
    after = [{"id": "B1", "direction": "up", "angle_deg": 91.0, "radius_mm": 1.5, "position_mm": [12.0, 0.0]}]
    res = verify_bends(before, after)
    assert res["passed"] is False
    kinds = {i["kind"] for i in res["issues"]}
    assert {"angle_deg_mismatch", "radius_mm_mismatch", "bend_position_mismatch"} <= kinds


def test_verify_slots_invalid_dims_and_not_penetrated():
    slots = [{"id": "S_BAD", "face_id": "", "length_mm": -5.0, "width_mm": 8.0, "through_all": True, "penetrated": False}]
    res = verify_slots(slots)
    assert res["passed"] is False
    kinds = {i["kind"] for i in res["issues"]}
    assert {"invalid_length_mm", "through_slot_not_penetrated", "missing_face_id"} == kinds


def test_verify_configuration_allow_deleted_features():
    before = _baseline_part()
    after = _baseline_part()
    after["features"] = [f for f in after["features"] if f["name"] != "安装孔1"]
    after["allow_deleted_features"] = ["安装孔1"]
    res = verify_configuration_and_tree(before, after, preserve_features=["基体法兰1", "折弯1"])
    assert res["passed"] is True
    assert res["feature_tree_ok"] is True

