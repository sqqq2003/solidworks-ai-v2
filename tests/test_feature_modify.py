# -*- coding: utf-8 -*-
"""F2 特征级修改与受控回滚离线测试（无实机 SolidWorks 会话）。"""
from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from feature_modify import (
    MockFeaturePort,
    SolidWorksFeaturePort,
    classify_rebuild_errors,
    execute_feature_modifications,
    format_modification_report,
    plan_feature_modifications,
    validate_modification_request,
)


def _sample_snapshot():
    return {
        "configuration": "默认",
        "features": [
            {
                "name": "基体法兰1",
                "type": "BaseFlange",
                "suppressed": False,
                "error_code": 0,
                "dimensions": {"D1@基体法兰1": 2.0},
            },
            {
                "name": "折弯1",
                "type": "SketchedBend",
                "suppressed": False,
                "error_code": 0,
                "dimensions": {"D1@折弯1": 45.0, "D2@折弯1": 90.0},
            },
            {
                "name": "安装孔阵列",
                "type": "HoleWzd",
                "suppressed": False,
                "error_code": 0,
                "dimensions": {"D1@安装孔阵列": 100.0},
            },
            {
                "name": "滑槽切除",
                "type": "Cut",
                "suppressed": False,
                "error_code": 0,
                "dimensions": {"D1@滑槽切除": 30.0},
            },
        ],
    }


def _sample_request(*, confirmed: bool = True):
    return {
        "part_id": "QL-SIDE-PLATE-01",
        "configuration": "默认",
        "source_sha256": "a" * 64,
        "preserve_features": ["基体法兰1", "折弯1"],
        "modifications": [
            {
                "id": "m_slot",
                "kind": "slot_length",
                "feature": "滑槽切除",
                "parameter": "D1@滑槽切除",
                "expected_before": 30.0,
                "target_value": 45.0,
                "unit": "mm",
                "allowed_range": [20.0, 80.0],
                "confirmed": confirmed,
            },
            {
                "id": "m_pitch",
                "kind": "hole_pitch",
                "feature": "安装孔阵列",
                "parameter": "D1@安装孔阵列",
                "expected_before": 100.0,
                "target_value": 120.0,
                "unit": "mm",
                "allowed_range": [50.0, 200.0],
                "confirmed": confirmed,
            },
            {
                "id": "m_thick",
                "kind": "thickness",
                "feature": "基体法兰1",
                "parameter": "D1@基体法兰1",
                "expected_before": 2.0,
                "target_value": 2.5,
                "unit": "mm",
                "allowed_range": [1.0, 6.0],
                "confirmed": confirmed,
            },
            {
                "id": "m_bend_pos",
                "kind": "bend_position",
                "feature": "折弯1",
                "parameter": "D1@折弯1",
                "expected_before": 45.0,
                "target_value": 55.0,
                "unit": "mm",
                "confirmed": confirmed,
            },
        ],
    }


def test_validate_request_boundaries_and_rejections():
    ok = validate_modification_request(_sample_request())
    assert ok["valid"] is True
    assert ok["status"] == "ready"
    assert ok["errors"] == []

    bad = {
        "part_id": "P1",
        "configuration": "默认",
        "modifications": [
            {
                "id": "dup",
                "kind": "thickness",
                "feature": "F1",
                "parameter": "D1@F1",
                "target_value": True,
                "unit": "mm",
                "confirmed": True,
            },
            {
                "id": "dup",
                "kind": "bend_angle",
                "feature": "F2",
                "parameter": "D1@F2",
                "target_value": 180.0,
                "unit": "deg",
                "confirmed": True,
            },
            {
                "id": "nan_slot",
                "kind": "slot_length",
                "feature": "F3",
                "parameter": "D1@F3",
                "target_value": float("nan"),
                "unit": "mm",
                "confirmed": True,
            },
            {
                "id": "oob_pitch",
                "kind": "hole_pitch",
                "feature": "F4",
                "parameter": "D1@F4",
                "target_value": 250.0,
                "unit": "mm",
                "allowed_range": [20.0, 200.0],
                "confirmed": True,
            },
        ],
    }
    res = validate_modification_request(bad)
    assert res["valid"] is False
    assert res["status"] == "invalid"
    text = "\n".join(res["errors"])
    assert "布尔" in text
    assert "重复" in text
    assert "180" in text
    assert "有限" in text
    assert "超出允许范围" in text


def test_unconfirmed_modification_goes_pending_and_executor_refuses():
    plan = plan_feature_modifications(_sample_request(confirmed=False), _sample_snapshot())
    assert plan["status"] == "pending_confirmation"
    assert len(plan["pending_confirmation"]) == 4
    assert plan["production_approved"] is False
    assert plan["cad_executed"] is False

    port = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
    )
    with pytest.raises(ValueError, match="未就绪"):
        execute_feature_modifications(plan, port)


def test_snapshot_conflicts_detected():
    # 1. 配置不匹配 + 压缩特征 + 改前值漂移
    snap = _sample_snapshot()
    snap["configuration"] = "配置A"
    snap["features"][2]["suppressed"] = True
    snap["features"][0]["dimensions"]["D1@基体法兰1"] = 3.0  # stale vs 2.0
    plan = plan_feature_modifications(_sample_request(), snap)
    assert plan["status"] == "blocked"
    conflict_types = {c["type"] for c in plan["conflicts"]}
    assert {"configuration_mismatch", "feature_suppressed", "stale_expected_before"} <= conflict_types

    # 2. 缺失特征报错
    snap2 = _sample_snapshot()
    snap2["features"] = [f for f in snap2["features"] if f["name"] != "滑槽切除"]
    plan2 = plan_feature_modifications(_sample_request(), snap2)
    assert plan2["status"] == "blocked"
    assert any("滑槽切除" in err for err in plan2["errors"])


def test_safe_execution_ordering():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    assert plan["status"] == "ready"
    ids = [m["id"] for m in plan["ordered_modifications"]]
    # thickness(1) -> bend_position(2) -> slot_length(3) -> hole_pitch(3)
    assert ids[0] == "m_thick"
    assert ids[1] == "m_bend_pos"
    assert ids[2:] == ["m_slot", "m_pitch"]


def test_classify_rebuild_errors_and_preserved_features():
    states = [
        {"name": "基体法兰1", "type": "BaseFlange", "error_code": 0, "warning": False, "suppressed": False},
        {"name": "折弯1", "type": "SketchedBend", "error_code": 12, "warning": False, "suppressed": False},
        {"name": "倒角1", "type": "Chamfer", "error_code": 4, "warning": True, "suppressed": False},
        {"name": "基准孔", "type": "HoleWzd", "error_code": 0, "warning": False, "suppressed": True},
    ]
    res = classify_rebuild_errors(states, preserve_features=["基体法兰1", "基准孔", "失踪特征"])
    assert res["rebuild_ok"] is False
    assert res["error_count"] == 1
    assert res["warning_count"] == 1
    assert res["first_failed_feature"] == "折弯1"
    assert "折弯半径" in res["errors"][0]["diagnosis"]
    assert res["warnings"][0]["feature"] == "倒角1"
    issues = {i["feature"]: i["issue"] for i in res["preserved_issues"]}
    assert issues == {"基准孔": "suppressed", "失踪特征": "missing"}


def test_mock_port_execute_success_and_report():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    port = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
    )
    res = execute_feature_modifications(plan, port)
    assert res["status"] == "applied_pending_verification"
    assert res["rebuild_status"] == "success"
    assert res["preserved_features_ok"] is True
    assert res["rollback_executed"] is False
    assert res["simulated_only"] is True
    assert res["cad_executed"] is False
    assert res["production_approved"] is False
    assert port.read_parameter("D1@基体法兰1", "mm") == pytest.approx(2.5)
    assert port.read_parameter("D1@安装孔阵列", "mm") == pytest.approx(120.0)
    assert port.read_parameter("D1@滑槽切除", "mm") == pytest.approx(45.0)
    assert port.read_parameter("D1@折弯1", "mm") == pytest.approx(55.0)

    report_text = format_modification_report(res)
    assert "特征级修改执行报告" in report_text
    assert "投产批准：False" in report_text


def test_mock_port_rollback_on_rebuild_failure():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    port = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
        rebuild_succeeds=False,
    )
    res = execute_feature_modifications(plan, port, rollback_on_error=True)
    assert res["status"] == "rolled_back"
    assert res["rollback_executed"] is True
    assert res["rollback_succeeded"] is True
    assert res["production_approved"] is False
    # 参数必须恢复到改前值
    assert port.read_parameter("D1@基体法兰1", "mm") == pytest.approx(2.0)
    assert port.read_parameter("D1@安装孔阵列", "mm") == pytest.approx(100.0)


def test_mock_port_rollback_on_feature_error_or_keep_errors():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    bad_features = _sample_snapshot()["features"]
    bad_features[1]["error_code"] = 99
    port = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
        post_rebuild_features=bad_features,
    )
    res = execute_feature_modifications(plan, port, rollback_on_error=True)
    assert res["status"] == "rolled_back"
    assert res["rebuild_errors"][0]["feature"] == "折弯1"
    assert port.read_parameter("D1@基体法兰1", "mm") == pytest.approx(2.0)

    # rollback_on_error=False 保留现场以便人工排查
    port2 = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
        post_rebuild_features=bad_features,
    )
    res2 = execute_feature_modifications(plan, port2, rollback_on_error=False)
    assert res2["status"] == "errors_found"
    assert res2["rollback_executed"] is False
    assert port2.read_parameter("D1@基体法兰1", "mm") == pytest.approx(2.5)


def test_mock_port_rollback_on_readback_mismatch_and_preserved_damage():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    port_rb = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
        readback_overrides={"D1@基体法兰1": 2.1},
    )
    res_rb = execute_feature_modifications(plan, port_rb, rollback_on_error=True)
    assert res_rb["status"] == "rolled_back"
    assert port_rb.read_parameter("D1@基体法兰1", "mm") == pytest.approx(2.0)

    damaged_features = [f for f in _sample_snapshot()["features"] if f["name"] != "基体法兰1"]
    port_pres = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
        post_rebuild_features=damaged_features,
    )
    res_pres = execute_feature_modifications(plan, port_pres, rollback_on_error=True)
    assert res_pres["status"] == "rolled_back"
    assert res_pres["preserved_features_ok"] is False


def test_solidworks_feature_port_fake_com_multiconfig_and_rollback():
    class FakeDim:
        def __init__(self, si_val: float, reject: bool = False):
            self.SystemValue = si_val
            self.reject = reject
            self.set_calls = []

        def SetSystemValue3(self, val, opt, cfgs):
            self.set_calls.append((val, opt, list(cfgs)))
            if self.reject:
                return 2
            self.SystemValue = val
            return 0

    class FakeFeat:
        def __init__(self, name, ftype, code=0, suppressed=False):
            self.Name = name
            self._ftype = ftype
            self._code = code
            self._suppressed = suppressed
            self._next = None

        def GetTypeName2(self):
            return self._ftype

        def IsSuppressed(self):
            return self._suppressed

        def GetErrorCode2(self, warning_var):
            return (self._code, False)

        def GetNextFeature(self):
            return self._next

    class FakeModel:
        def __init__(self, configs=("默认", "变型"), force_rebuild_ok=True):
            self._configs = configs
            self._force_rebuild_ok = force_rebuild_ok
            self.ConfigurationManager = SimpleNamespace(ActiveConfiguration=SimpleNamespace(Name="默认"))
            self.dims = {
                "D1@基体法兰1": FakeDim(0.002),
                "D1@折弯1": FakeDim(math.radians(90.0)),
            }
            self.f1 = FakeFeat("基体法兰1", "BaseFlange")
            self.f2 = FakeFeat("折弯1", "SketchedBend")
            self.f1._next = self.f2

        def Parameter(self, name):
            return self.dims.get(name)

        def GetConfigurationNames(self):
            return self._configs

        def ForceRebuild3(self, top_only):
            return self._force_rebuild_ok

        def FirstFeature(self):
            return self.f1

    req = {
        "part_id": "SW-PART-01",
        "configuration": "默认",
        "preserve_features": ["基体法兰1", "折弯1"],
        "modifications": [
            {
                "id": "t1",
                "kind": "thickness",
                "feature": "基体法兰1",
                "parameter": "D1@基体法兰1",
                "expected_before": 2.0,
                "target_value": 3.0,
                "unit": "mm",
                "confirmed": True,
            },
            {
                "id": "a1",
                "kind": "bend_angle",
                "feature": "折弯1",
                "parameter": "D1@折弯1",
                "expected_before": 90.0,
                "target_value": 120.0,
                "unit": "deg",
                "confirmed": True,
            },
        ],
    }
    plan = plan_feature_modifications(req)
    fake_model = FakeModel(configs=("默认", "变型"), force_rebuild_ok=True)
    port = SolidWorksFeaturePort(fake_model)

    res = execute_feature_modifications(plan, port)
    assert res["status"] == "applied_native_pending_review"
    assert res["cad_executed"] is True
    assert res["production_approved"] is False
    assert fake_model.dims["D1@基体法兰1"].SystemValue == pytest.approx(0.003)
    assert fake_model.dims["D1@折弯1"].SystemValue == pytest.approx(math.radians(120.0))
    assert fake_model.dims["D1@基体法兰1"].set_calls[0][1] == 3

    # 验证单配置且重建失败时自动写回检查点
    class RecoverableModel(FakeModel):
        def __init__(self):
            super().__init__(configs=("默认",), force_rebuild_ok=False)
            self.rebuild_count = 0

        def ForceRebuild3(self, top_only):
            self.rebuild_count += 1
            return self.rebuild_count > 1

    rec_model = RecoverableModel()
    port_rec = SolidWorksFeaturePort(rec_model)
    rb_res = execute_feature_modifications(plan, port_rec, rollback_on_error=True)
    assert rb_res["status"] == "rolled_back"
    assert rb_res["rollback_succeeded"] is True
    assert rec_model.dims["D1@基体法兰1"].SystemValue == pytest.approx(0.002)
    assert rec_model.dims["D1@折弯1"].SystemValue == pytest.approx(math.radians(90.0))


def test_no_top_level_com_import():
    spec = importlib.util.spec_from_file_location("_test_feature_modify_nocom", _ROOT / "src/feature_modify.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {"win32com": None, "win32com.client": None, "pythoncom": None, "win32api": None, "solidworks_generator": None},
    ):
        spec.loader.exec_module(mod)
    assert hasattr(mod, "plan_feature_modifications")


def test_validate_invalid_part_hash_and_empty_mods():
    res = validate_modification_request(
        {
            "part_id": "",
            "configuration": "",
            "source_sha256": "not-a-sha",
            "preserve_features": [""],
            "modifications": [],
        }
    )
    assert res["valid"] is False
    assert res["status"] == "invalid"
    assert len(res["errors"]) >= 4


def test_plan_missing_parameter_and_missing_preserved_baseline():
    req = _sample_request()
    req["preserve_features"] = ["不存在的保留特征"]
    snap = _sample_snapshot()
    del snap["features"][0]["dimensions"]["D1@基体法兰1"]
    plan = plan_feature_modifications(req, snap)
    assert plan["status"] == "blocked"
    assert any("D1@基体法兰1" in e for e in plan["errors"])
    assert any(c["type"] == "preserved_feature_missing_in_baseline" for c in plan["conflicts"])


def test_executor_rejects_tampered_plan_sha256():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    plan["ordered_modifications"][0]["target_value"] = 999.0
    port = MockFeaturePort(
        configuration="默认",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
    )
    with pytest.raises(ValueError, match="校验和"):
        execute_feature_modifications(plan, port)


def test_executor_refuses_wrong_active_configuration():
    plan = plan_feature_modifications(_sample_request(), _sample_snapshot())
    port = MockFeaturePort(
        configuration="配置B",
        parameters={"D1@基体法兰1": 2.0, "D1@折弯1": 45.0, "D1@安装孔阵列": 100.0, "D1@滑槽切除": 30.0},
        features=_sample_snapshot()["features"],
    )
    with pytest.raises(RuntimeError, match="不一致"):
        execute_feature_modifications(plan, port)


def test_classify_rebuild_errors_all_feature_families():
    states = [
        {"name": "Hole1", "type": "HoleWzd", "error_code": 7, "warning": False, "suppressed": False},
        {"name": "Fillet1", "type": "Fillet", "error_code": 8, "warning": False, "suppressed": False},
        {"name": "Sketch1", "type": "ProfileFeature", "error_code": 9, "warning": False, "suppressed": False},
        {"name": "BodyMove1", "type": "MoveCopy", "error_code": 10, "warning": False, "suppressed": False},
    ]
    res = classify_rebuild_errors(states)
    assert res["rebuild_ok"] is False
    assert res["error_count"] == 4
    diags = [row["diagnosis"] for row in res["errors"]]
    assert any("草图悬空参考" in d for d in diags)
    assert any("圆角或倒角" in d for d in diags)
    assert any("过定义、欠定义" in d for d in diags)
    assert any("参考面丢失" in d for d in diags)


def test_solidworks_feature_port_list_feature_states_includes_subfeatures():
    class _SubFeat:
        def __init__(self, name, ftype, code=0, sub=None, nxt=None):
            self.Name = name
            self._ftype = ftype
            self._code = code
            self._sub = sub
            self._next = nxt

        def GetTypeName2(self):
            return self._ftype

        def IsSuppressed(self):
            return False

        def GetErrorCode2(self, _warn):
            return (self._code, False)

        def GetFirstSubFeature(self):
            return self._sub

        def GetNextSubFeature(self):
            return self._next

        def GetNextFeature(self):
            return self._next

    sk1 = _SubFeat("草图1", "ProfileFeature", code=0)
    boss = _SubFeat("基体法兰1", "BaseFlange", code=0, sub=sk1)
    model = SimpleNamespace(FirstFeature=lambda: boss)
    port = SolidWorksFeaturePort(model)
    states = port.list_feature_states()
    assert [s["name"] for s in states] == ["基体法兰1", "草图1"]
    assert classify_rebuild_errors(states, preserve_features=["基体法兰1", "草图1"])["rebuild_ok"] is True

