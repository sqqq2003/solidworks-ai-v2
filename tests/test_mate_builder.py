# -*- coding: utf-8 -*-
"""F3 装配配合创建/修复执行与 F1-F5 端到端闭环离线测试。"""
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

from design_rules import compare_resize, evaluate_rules, resolve_variables
from drawing_bom_sync import full_sync_check
from feature_modify import MockFeaturePort, execute_feature_modifications, plan_feature_modifications
from feature_verify import verify_part_features
from impact_analysis import analyze_impact
from mate_builder import (
    MockMateBuilderPort,
    SolidWorksMateBuilderPort,
    execute_mate_plan,
    format_mate_builder_report,
    plan_assembly_mate_operations,
    rebuild_mates_after_replacement,
    validate_mate_spec,
)


def _sample_state():
    return {
        "assembly_id": "QL-5050PX-SUB",
        "components": [
            {
                "id": "frame",
                "fixed": True,
                "entities": {
                    "TopPlane": {"type": "PLANE", "geometry": "plane", "normal": [0.0, 0.0, 1.0]},
                    "AxisLeft": {"type": "AXIS", "geometry": "cylinder", "axis": [1.0, 0.0, 0.0], "radius_mm": 7.5},
                    "InnerFace": {"type": "FACE", "geometry": "plane", "normal": [1.0, 0.0, 0.0]},
                },
            },
            {
                "id": "beam_left",
                "fixed": False,
                "expected_dof": 0,
                "entities": {
                    "AxisMain": {"type": "AXIS", "geometry": "cylinder", "axis": [1.0, 0.0, 0.0], "radius_mm": 7.5},
                    "EndFace": {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0]},
                    "BottomFace": {"type": "FACE", "geometry": "plane", "normal": [0.0, 0.0, -1.0]},
                },
            },
        ],
        "mates": [
            {
                "id": "M_Conc",
                "type": "concentric",
                "references": [
                    {"component": "frame", "entity": "AxisLeft", "entity_type": "AXIS"},
                    {"component": "beam_left", "entity": "AxisMain", "entity_type": "AXIS"},
                ],
                "error_code": 0,
            },
            {
                "id": "M_Face",
                "type": "coincident",
                "references": [
                    {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                    {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
                ],
                "error_code": 0,
            },
            {
                "id": "M_Plane",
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


def test_validate_mate_spec_rules():
    assert (
        validate_mate_spec(
            {
                "id": "M1",
                "type": "distance",
                "distance_mm": 10.0,
                "references": [
                    {"component": "frame", "entity": "F1", "entity_type": "FACE"},
                    {"component": "beam", "entity": "F2", "entity_type": "FACE"},
                ],
            },
            valid_components={"frame", "beam"},
        )
        == []
    )
    errs = validate_mate_spec(
        {
            "id": "M_BAD",
            "type": "distance",
            "distance_mm": -5.0,
            "alignment": True,
            "references": [
                {"component": "frame", "entity": "F1", "entity_type": "FACE"},
                {"component": "frame", "entity": "F2", "entity_type": "FACE"},
            ],
        },
        valid_components={"frame", "beam"},
    )
    joined = "\n".join(errs)
    assert "不能为负数" in joined
    assert "alignment" in joined
    assert "同一组件" in joined


def test_plan_ordering_and_duplicate_or_missing_checks():
    identity_tf = [1, 0, 0, 0, 1, 0, 0, 0, 1, 100, 0, 0, 1, 0, 0, 0]
    plan = plan_assembly_mate_operations(
        "ASM-1",
        component_ops=[
            {"op": "replace", "component": "beam_left", "path": "beam_v2.SLDPRT", "confirmed": True},
            {"op": "insert", "component": "guard_new", "path": "guard.SLDPRT", "transform_mm": identity_tf, "confirmed": True},
        ],
        mate_ops=[
            {
                "op": "create",
                "mate": {
                    "id": "M_New",
                    "type": "coincident",
                    "references": [
                        {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                        {"component": "guard_new", "entity": "MountFace", "entity_type": "FACE"},
                    ],
                },
                "confirmed": True,
            },
            {"op": "suppress", "mate_id": "M_Plane", "confirmed": True},
            {
                "op": "repair",
                "mate": {
                    "id": "M_Conc",
                    "type": "concentric",
                    "references": [
                        {"component": "frame", "entity": "AxisLeft", "entity_type": "AXIS"},
                        {"component": "beam_left", "entity": "AxisMain", "entity_type": "AXIS"},
                    ],
                },
                "confirmed": True,
            },
        ],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    assert plan["status"] == "ready"
    assert [op["op"] for op in plan["ordered_component_ops"]] == ["insert", "replace"]
    assert [op["op"] for op in plan["ordered_mate_ops"]] == ["suppress", "repair", "create"]

    bad_plan = plan_assembly_mate_operations(
        "ASM-1",
        mate_ops=[
            {"op": "create", "mate": {"id": "M_Conc", "type": "lock", "references": [
                {"component": "frame", "entity": "A", "entity_type": "FACE"},
                {"component": "beam_left", "entity": "B", "entity_type": "FACE"},
            ]}, "confirmed": True},
            {"op": "suppress", "mate_id": "NO_SUCH_MATE", "confirmed": True},
        ],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc"},
    )
    assert bad_plan["status"] == "invalid"
    assert len(bad_plan["errors"]) == 2


def test_plan_unconfirmed_goes_pending_and_executor_refuses():
    plan = plan_assembly_mate_operations(
        "ASM-1",
        mate_ops=[{"op": "suppress", "mate_id": "M_Plane", "confirmed": False}],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    assert plan["status"] == "pending_confirmation"
    port = MockMateBuilderPort(_sample_state())
    with pytest.raises(ValueError, match="未就绪"):
        execute_mate_plan(plan, port)


def test_mock_port_execute_insert_replace_create_repair_suppress():
    state = _sample_state()
    port = MockMateBuilderPort(state)
    new_entities = {
        "AxisMain_v2": {"type": "AXIS", "geometry": "cylinder"},
        "EndFace": {"type": "FACE", "geometry": "plane"},
        "BottomFace": {"type": "FACE", "geometry": "plane"},
    }
    plan = plan_assembly_mate_operations(
        "QL-5050PX-SUB",
        component_ops=[
            {"op": "replace", "component": "beam_left", "path": "beam_L700.SLDPRT", "entities": new_entities, "confirmed": True},
            {"op": "insert", "component": "bracket_r", "path": "bracket.SLDPRT", "entities": {"Mount": {"type": "FACE"}, "Seat": {"type": "FACE"}}, "confirmed": True},
        ],
        mate_ops=[
            {
                "op": "repair",
                "mate": {
                    "id": "M_Conc",
                    "type": "concentric",
                    "references": [
                        {"component": "frame", "entity": "AxisLeft", "entity_type": "AXIS"},
                        {"component": "beam_left", "entity": "AxisMain_v2", "entity_type": "AXIS"},
                    ],
                },
                "confirmed": True,
            },
            {
                "op": "create",
                "mate": {
                    "id": "M_Brk_Fixed",
                    "type": "concentric",
                    "references": [
                        {"component": "frame", "entity": "AxisLeft", "entity_type": "AXIS"},
                        {"component": "bracket_r", "entity": "Mount", "entity_type": "FACE"},
                    ],
                },
                "confirmed": True,
            },
            {
                "op": "create",
                "mate": {
                    "id": "M_Brk_Plane",
                    "type": "parallel",
                    "references": [
                        {"component": "frame", "entity": "TopPlane", "entity_type": "PLANE"},
                        {"component": "bracket_r", "entity": "Seat", "entity_type": "FACE"},
                    ],
                },
                "confirmed": True,
            },
        ],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    res = execute_mate_plan(plan, port)
    assert res["status"] == "applied_pending_verification"
    assert res["replaced_components"] == ["beam_left"]
    assert res["inserted_components"] == ["bracket_r"]
    assert res["repaired_mates"] == ["M_Conc"]
    assert res["created_mates"] == ["M_Brk_Fixed", "M_Brk_Plane"]
    assert res["broken_mates"] == []
    assert res["over_constrained"] is False
    assert res["interference_check"] == "passed"
    assert res["production_approved"] is False
    assert res["cad_executed"] is False
    assert "装配配合重建与修复报告" in format_mate_builder_report(res)


def test_mock_port_rollback_on_overdefined_solve_failure():
    state = _sample_state()
    port = MockMateBuilderPort(state, solve_failures={"M_Extra": 5})
    plan = plan_assembly_mate_operations(
        "QL-5050PX-SUB",
        mate_ops=[
            {
                "op": "create",
                "mate": {
                    "id": "M_Extra",
                    "type": "distance",
                    "distance_mm": 25.0,
                    "references": [
                        {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                        {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
                    ],
                },
                "confirmed": True,
            }
        ],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    res = execute_mate_plan(plan, port, rollback_on_error=True)
    assert res["status"] == "rolled_back"
    assert res["rollback_executed"] is True
    assert res["rollback_succeeded"] is True
    assert len(port.get_assembly_state()["mates"]) == 3


def test_mock_port_rollback_on_interference():
    state = _sample_state()
    port = MockMateBuilderPort(
        state,
        interferences=[{"components": ["frame", "beam_left"], "volume_mm3": 85.0}],
    )
    plan = plan_assembly_mate_operations(
        "QL-5050PX-SUB",
        mate_ops=[{"op": "suppress", "mate_id": "M_Plane", "confirmed": True}],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    res = execute_mate_plan(plan, port, rollback_on_error=True, fail_on_interference=True)
    assert res["status"] == "rolled_back"
    assert res["interference_check"] == "interferences_detected"
    assert not port.get_assembly_state()["mates"][2].get("suppressed", False)


def test_rebuild_mates_after_replacement_pauses_on_ambiguity_and_executes_when_clear():
    # 1. 多候选歧义时必须停下等待人工选择
    amb_state = _sample_state()
    del amb_state["components"][1]["entities"]["EndFace"]
    amb_state["components"][1]["entities"]["Face_A"] = {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 150.0]}
    amb_state["components"][1]["entities"]["Face_B"] = {"type": "FACE", "geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [1.0, 0.0, 150.0]}
    amb_state["mates"][1]["references"][1]["last_known_geometry"] = {"geometry": "plane", "normal": [-1.0, 0.0, 0.0], "origin_mm": [0.0, 0.0, 150.0]}
    port_amb = MockMateBuilderPort(amb_state)
    res_amb = rebuild_mates_after_replacement(amb_state, ["beam_left"], port_amb, auto_confirm_unambiguous=True)
    assert res_amb["status"] == "review_required"
    assert res_amb["executed"] is False
    assert res_amb["cad_executed"] is False

    # 2. 存在显式唯一映射且授权时可执行修复
    clr_state = _sample_state()
    clr_state["components"][1]["entities"]["EndFace_NEW"] = clr_state["components"][1]["entities"].pop("EndFace")
    port_clr = MockMateBuilderPort(clr_state)
    res_clr = rebuild_mates_after_replacement(
        clr_state,
        ["beam_left"],
        port_clr,
        replaced_entities_map={"beam_left": {"EndFace": "EndFace_NEW"}},
        auto_confirm_unambiguous=True,
    )
    assert res_clr["status"] == "applied_pending_verification"
    assert res_clr["executed"] is True
    assert res_clr["execution"]["repaired_mates"] == ["M_Face"]


def test_solidworks_mate_builder_port_addmate5_codes_and_done_cleanup():
    class FakeExt:
        def SelectByID2(self, *args):
            return True

        def DeleteSelection2(self, opt):
            return True

    class FakeInterfMgr:
        def __init__(self, raise_on_get=False):
            self.TreatCoincidenceAsInterference = True
            self.TreatSubAssembliesAsComponents = True
            self.IncludeMultibodyPartInterferences = False
            self.raise_on_get = raise_on_get
            self.done_called = 0

        def GetInterferences(self):
            if self.raise_on_get:
                raise RuntimeError("模拟干涉管理器内部异常")
            return []

        def Done(self):
            self.done_called += 1

    class FakeAsmModel:
        def __init__(self, add_mate_code=1, raise_interf=False):
            self.Extension = FakeExt()
            self.add_mate_code = add_mate_code
            self.interf_mgr = FakeInterfMgr(raise_on_get=raise_interf)
            self.add_mate_calls = []

        @property
        def InterferenceDetectionManager(self):
            return self.interf_mgr

        def GetTitle(self):
            return "QL-TEST.SLDASM"

        def ClearSelection2(self, all_sel):
            pass

        def EditRebuild3(self):
            return True

        def AddMate5(self, *args):
            self.add_mate_calls.append(args)
            if self.add_mate_code == 1:
                feat = SimpleNamespace(Name="MateTemp")
                return (feat, 1)
            return (SimpleNamespace(Name="MateErr"), self.add_mate_code)

        def FeatureByName(self, name):
            return None

    # 1. SW2025 AddMate5 返回码 1 == NoError 正常通过
    fake_ok = FakeAsmModel(add_mate_code=1)
    port_ok = SolidWorksMateBuilderPort(fake_ok)
    port_ok.create_mate(
        {
            "id": "M_SW_1",
            "type": "distance",
            "distance_mm": 50.0,
            "references": [
                {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
            ],
        }
    )
    assert len(fake_ok.add_mate_calls) == 1
    assert fake_ok.add_mate_calls[0][3] == pytest.approx(0.05)

    # 2. SW2025 返回码 0 与 5 均视为失败并抛错
    for err_code in (0, 5):
        fake_bad = FakeAsmModel(add_mate_code=err_code)
        port_bad = SolidWorksMateBuilderPort(fake_bad)
        with pytest.raises(RuntimeError, match=f"status={err_code}"):
            port_bad.create_mate(
                {
                    "id": "M_SW_BAD",
                    "type": "coincident",
                    "references": [
                        {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                        {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
                    ],
                }
            )

    # 3. GetInterferences 抛异常时 finally 仍必须调用 Done()
    fake_err_interf = FakeAsmModel(raise_interf=True)
    port_interf = SolidWorksMateBuilderPort(fake_err_interf)
    with pytest.raises(RuntimeError, match="干涉管理器"):
        port_interf.check_interferences()
    assert fake_err_interf.interf_mgr.done_called == 1


def test_tampered_mate_plan_sha256_rejected():
    plan = plan_assembly_mate_operations(
        "QL-5050PX-SUB",
        mate_ops=[{"op": "suppress", "mate_id": "M_Plane", "confirmed": True}],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    plan["assembly_id"] = "TAMPERED"
    with pytest.raises(ValueError, match="校验和"):
        execute_mate_plan(plan, MockMateBuilderPort(_sample_state()))


def test_solidworks_port_suppress_and_replace_and_insert():
    created_comp = SimpleNamespace(Name2="", Transform2=None, Select4=lambda *a: True)
    replaced_comp = SimpleNamespace(Select4=lambda *a: True)
    mate_feat = SimpleNamespace(SetSuppression2=lambda *a: True)

    class FakeAsm:
        def __init__(self):
            self.replaced_args = None
            self.fixed = False

        def AddComponent5(self, *args):
            return created_comp

        def FixComponent(self):
            self.fixed = True

        def GetComponentByName(self, name):
            return replaced_comp if name == "beam_left" else None

        def ReplaceComponents2(self, *args):
            self.replaced_args = args
            return True

        def FeatureByName(self, name):
            return mate_feat if name == "M_Plane" else None

        def ClearSelection2(self, flag):
            pass

        def EditRebuild3(self):
            return True

    fake = FakeAsm()
    port = SolidWorksMateBuilderPort(fake)
    port.insert_component({"op": "insert", "component": "pin_1", "path": "pin.SLDPRT", "fixed": True})
    assert created_comp.Name2 == "pin_1"
    assert fake.fixed is True
    port.replace_component({"op": "replace", "component": "beam_left", "path": "beam_new.SLDPRT"})
    assert fake.replaced_args[0] == "beam_new.SLDPRT"
    port.suppress_mate("M_Plane")


def test_rollback_failure_reported_when_restore_raises():
    class BrokenRestorePort(MockMateBuilderPort):
        def restore(self, checkpoint):
            raise RuntimeError("副本恢复权限被拒")

    port = BrokenRestorePort(_sample_state(), solve_failures={"M_New": 5})
    plan = plan_assembly_mate_operations(
        "ASM-1",
        mate_ops=[
            {
                "op": "create",
                "mate": {
                    "id": "M_New",
                    "type": "coincident",
                    "references": [
                        {"component": "frame", "entity": "InnerFace", "entity_type": "FACE"},
                        {"component": "beam_left", "entity": "EndFace", "entity_type": "FACE"},
                    ],
                },
                "confirmed": True,
            }
        ],
        existing_components={"frame", "beam_left"},
        existing_mates={"M_Conc", "M_Face", "M_Plane"},
    )
    res = execute_mate_plan(plan, port, rollback_on_error=True)
    assert res["status"] == "rollback_failed"
    assert res["rollback_succeeded"] is False
    assert "权限被拒" in res["rollback_error"]


def test_no_top_level_com_import():
    spec = importlib.util.spec_from_file_location("_test_mate_builder_nocom", _ROOT / "src/mate_builder.py")
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(
        sys.modules,
        {"win32com": None, "win32com.client": None, "pythoncom": None, "win32api": None, "solidworks_generator": None},
    ):
        spec.loader.exec_module(mod)
    assert hasattr(mod, "execute_mate_plan")


def test_validate_mate_spec_angle_range_and_nonexistent_component():
    errs = validate_mate_spec(
        {
            "id": "M_ANG",
            "type": "angle",
            "angle_deg": 200.0,
            "references": [
                {"component": "frame", "entity": "F1", "entity_type": "FACE"},
                {"component": "unknown_comp", "entity": "F2", "entity_type": "FACE"},
            ],
        },
        valid_components={"frame", "beam"},
    )
    joined = "\n".join(errs)
    assert "[0, 180]" in joined
    assert "unknown_comp" in joined


def test_plan_invalid_transform_and_empty_assembly_id():
    with pytest.raises(ValueError, match="assembly_id"):
        plan_assembly_mate_operations("")

    bad_tf_plan = plan_assembly_mate_operations(
        "ASM-1",
        component_ops=[
            {
                "op": "insert",
                "component": "new_part",
                "path": "part.SLDPRT",
                "transform_mm": [1, 0, 0],  # 长度非16，必被 validate_transform 拒绝
                "confirmed": True,
            }
        ],
        existing_components={"frame"},
    )
    assert bad_tf_plan["status"] == "invalid"
    assert any("transform_mm" in e for e in bad_tf_plan["errors"])


def test_end_to_end_ql5050px_widening_pipeline():
    """F1-F5 五功能端到端离线闭环联调：QL-5050PX 改宽（500 -> 600mm）。"""
    # --- F4: 设计规则求解 ---
    ruleset = {
        "machine": "QL-5050PX",
        "variables": {
            "box_width": {"label": "箱宽", "unit": "mm"},
            "end_clearance": {"label": "端距", "unit": "mm", "default": 50.0},
            "roller_gap": {"label": "滚筒间隙", "unit": "mm", "default": 10.0},
        },
        "rules": [
            {
                "id": "beam_length",
                "name": "横梁长度",
                "targets": ["beam_left", "beam_right"],
                "formula": "linear",
                "expression": "box_width + 2 * end_clearance",
                "depends_on": ["box_width", "end_clearance"],
            },
            {
                "id": "roller_length",
                "name": "滚筒长度",
                "targets": ["roller_main"],
                "formula": "linear",
                "expression": "box_width - 2 * roller_gap",
                "depends_on": ["box_width", "roller_gap"],
            },
        ],
    }
    before_inputs = {"box_width": 500.0}
    after_inputs = {"box_width": 600.0}
    resolved_after = resolve_variables(ruleset, after_inputs)
    eval_after = evaluate_rules(ruleset, resolved_after["resolved"])
    resize_cmp = compare_resize(ruleset, before_inputs, after_inputs)
    assert eval_after["status"] == "ok"
    assert resize_cmp["status"] == "ok"
    new_vals = {r["rule_id"]: r["computed_value"] for r in eval_after["results"]}
    assert new_vals["beam_length"] == pytest.approx(700.0)
    assert new_vals["roller_length"] == pytest.approx(580.0)

    # --- F1: 变更影响分析 ---
    catalog = {
        "machine": {"id": "machine", "type": "assembly", "module": "machine", "component_kind": "editable", "children": [
            {"id": "beam_left", "ref": "beam_left"},
            {"id": "roller_main", "ref": "roller_main"},
            {"id": "motor_std", "ref": "motor_std"},
        ]},
        "beam_left": {"id": "beam_left", "type": "part", "module": "frame", "component_kind": "editable", "children": []},
        "roller_main": {"id": "roller_main", "type": "part", "module": "conveyor", "component_kind": "editable", "children": []},
        "motor_std": {"id": "motor_std", "type": "part", "module": "left_drive", "component_kind": "purchased", "children": []},
    }
    impact_rules = [
        {"id": "beam_length", "name": "横梁长度", "targets": ["beam_left"], "change_type": "dimension", "depends_on": []},
        {"id": "roller_length", "name": "滚筒长度", "targets": ["roller_main"], "change_type": "dimension", "depends_on": []},
    ]
    impact = analyze_impact(catalog, impact_rules, resize_cmp["changes"])
    assert {p["id"] for p in impact["affected_parts"]} == {"beam_left", "roller_main"}
    assert any(p["id"] == "motor_std" for p in impact["reusable_parts"])
    assert impact["production_approved"] is False

    # --- F2: 特征级修改 + 特征级核验 ---
    beam_snap = {
        "configuration": "默认",
        "features": [
            {"name": "横梁基体", "type": "BaseFlange", "suppressed": False, "error_code": 0, "dimensions": {"L@横梁基体": 600.0}},
            {"name": "折弯1", "type": "SketchedBend", "suppressed": False, "error_code": 0, "dimensions": {"Pos@折弯1": 50.0}},
        ],
    }
    mod_req = {
        "part_id": "beam_left",
        "configuration": "默认",
        "preserve_features": ["横梁基体", "折弯1"],
        "modifications": [
            {
                "id": "widen_beam",
                "kind": "dimension",
                "feature": "横梁基体",
                "parameter": "L@横梁基体",
                "expected_before": 600.0,
                "target_value": new_vals["beam_length"],
                "unit": "mm",
                "confirmed": True,
            }
        ],
    }
    mod_plan = plan_feature_modifications(mod_req, beam_snap)
    mod_port = MockFeaturePort(
        configuration="默认",
        parameters={"L@横梁基体": 600.0},
        features=beam_snap["features"],
    )
    mod_res = execute_feature_modifications(mod_plan, mod_port)
    assert mod_res["status"] == "applied_pending_verification"
    assert mod_port.read_parameter("L@横梁基体", "mm") == pytest.approx(700.0)

    part_before = {
        "part_id": "beam_left",
        "configuration": "默认",
        "rebuilt": True,
        "features": beam_snap["features"],
        "holes": [
            {"id": "H1", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [25.0, 25.0, 0.0]},
            {"id": "H2", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [675.0, 25.0, 0.0]},
        ],
        "bends": [{"id": "折弯1", "direction": "up", "angle_deg": 90.0, "radius_mm": 1.0, "position_mm": 50.0}],
    }
    part_after = {
        **part_before,
        "holes": [
            {"id": "H1", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [25.0, 25.0, 0.0]},
            {"id": "H2", "face_id": "TopFace", "through_all": True, "penetrated": True, "center_mm": [675.0, 25.0, 0.0]},
        ],
    }
    verify_res = verify_part_features(
        part_before,
        part_after,
        expectations={
            "expected_configuration": "默认",
            "expected_faces": {"H1": "TopFace", "H2": "TopFace"},
            "expected_pitches": [{"hole_a": "H1", "hole_b": "H2", "expected_mm": 650.0, "axis": "x"}],
        },
    )
    assert verify_res["status"] == "verified_pending_engineering"

    # --- F3: 装配配合修复 ---
    asm_state = _sample_state()
    asm_state["components"][1]["entities"]["EndFace_R700"] = asm_state["components"][1]["entities"].pop("EndFace")
    mate_port = MockMateBuilderPort(asm_state)
    mate_res = rebuild_mates_after_replacement(
        asm_state,
        ["beam_left"],
        mate_port,
        replaced_entities_map={"beam_left": {"EndFace": "EndFace_R700"}},
        auto_confirm_unambiguous=True,
    )
    assert mate_res["status"] == "applied_pending_verification"
    assert mate_res["execution"]["repaired_mates"] == ["M_Face"]

    # --- F5: 制造资料同步检查 ---
    # 假设图纸尚未更新（仍标 600mm），同步检查应精确检出差异
    sync_stale = full_sync_check(
        model_parts=[{"part_id": "beam_left", "part_number": "QL-BEAM-L", "dimensions_mm": {"length": 700.0}, "material": "Q235", "modified_at": "2026-11-19"}],
        drawing_parts=[{"part_id": "beam_left", "part_number": "QL-BEAM-L", "annotated_dimensions_mm": {"length": 600.0}, "title_block": {"material": "Q235", "part_number": "QL-BEAM-L", "modified_date": "2026-11-10"}}],
        bom_entries=[{"part_number": "QL-BEAM-L", "description": "横梁", "quantity": 1, "material": "Q235"}],
        assembly_parts=[{"part_number": "QL-BEAM-L", "description": "横梁", "quantity": 1, "material": "Q235", "type": "part", "module": "frame", "modified_at": "2026-11-19"}],
        available_drawings=[{"part_number": "QL-BEAM-L", "drawing_path": "QL-BEAM-L.SLDDRW", "modified_at": "2026-11-19"}],
    )
    assert sync_stale["status"] == "out_of_sync"
    assert sync_stale["summary"]["dimension_mismatch"] == 1
    assert sync_stale["production_approved"] is False

    # 图纸同步更新为 700mm 后，全闭环同步通过且始终未越权放行
    sync_ok = full_sync_check(
        model_parts=[{"part_id": "beam_left", "part_number": "QL-BEAM-L", "dimensions_mm": {"length": 700.0}, "material": "Q235", "modified_at": "2026-11-19"}],
        drawing_parts=[{"part_id": "beam_left", "part_number": "QL-BEAM-L", "annotated_dimensions_mm": {"length": 700.0}, "title_block": {"material": "Q235", "part_number": "QL-BEAM-L", "modified_date": "2026-11-19"}}],
        bom_entries=[{"part_number": "QL-BEAM-L", "description": "横梁", "quantity": 1, "material": "Q235"}],
        assembly_parts=[{"part_number": "QL-BEAM-L", "description": "横梁", "quantity": 1, "material": "Q235", "type": "part", "module": "frame", "modified_at": "2026-11-19"}],
        available_drawings=[{"part_number": "QL-BEAM-L", "drawing_path": "QL-BEAM-L.SLDDRW", "modified_at": "2026-11-19"}],
    )
    assert sync_ok["status"] == "synced"
    assert sync_ok["cad_executed"] is False
    assert sync_ok["production_approved"] is False


def test_solidworks_port_get_assembly_state_extracts_references_and_diagnoses_cleanly():
    from mate_repair import diagnose_assembly_mates

    class FakeMateEntity:
        def __init__(self, comp_name, ref_type, ref_obj):
            self.ReferenceComponent = SimpleNamespace(Name2=lambda: comp_name)
            self.ReferenceType2 = ref_type
            self.Reference = ref_obj

    class FakeMateSpec:
        def __init__(self, entities):
            self._entities = entities

        def GetMateEntityCount(self):
            return len(self._entities)

        def MateEntity(self, idx):
            return self._entities[idx]

    class FakeFeat:
        def __init__(self, name, ftype, *, suppressed=False, err=0, spec=None, sub=None, nxt=None):
            self.Name = name
            self._ftype = ftype
            self._suppressed = suppressed
            self._err = err
            self._spec = spec
            self._sub = sub
            self._next = nxt

        def GetTypeName2(self):
            return self._ftype

        def IsSuppressed2(self, opt, cfgs):
            return (self._suppressed,)

        def GetErrorCode2(self, warn):
            return (self._err, False)

        def GetSpecificFeature2(self):
            return self._spec

        def GetFirstSubFeature(self):
            return self._sub

        def GetNextSubFeature(self):
            return self._next

        def GetNextFeature(self):
            return self._next

    m1 = FakeFeat(
        "左右纵梁中心距",
        "MateDistanceDim",
        spec=FakeMateSpec([
            FakeMateEntity("rail-1", 4, SimpleNamespace(Name="右视基准面")),
            FakeMateEntity("rail-2", 4, SimpleNamespace(Name="右视基准面")),
        ]),
    )
    m2 = FakeFeat(
        "备用配合_已压缩",
        "MatePlanarAngleDim",
        suppressed=True,
        spec=FakeMateSpec([
            FakeMateEntity("rail-1", 4, None),
            FakeMateEntity("arm-1", 4, None),
        ]),
    )
    m1._next = m2
    mate_group = FakeFeat("配合", "MateGroup", sub=m1)

    c1 = SimpleNamespace(Name2="rail-1", IsSuppressed=lambda: False, IsFixed=lambda: True)
    c2 = SimpleNamespace(Name2="rail-2", IsSuppressed=lambda: False, IsFixed=lambda: False)
    c3 = SimpleNamespace(Name2="arm-1", IsSuppressed=lambda: False, IsFixed=lambda: False)

    fake_asm = SimpleNamespace(
        GetTitle=lambda: "TEST_ASM.SLDASM",
        GetComponents=lambda top_only: [c1, c2, c3],
        FirstFeature=lambda: mate_group,
    )

    port = SolidWorksMateBuilderPort(fake_asm)
    state = port.get_assembly_state()
    assert state["assembly_id"] == "TEST_ASM.SLDASM"
    assert len(state["mates"]) == 2
    assert state["mates"][0]["type"] == "distance"
    assert state["mates"][1]["type"] == "angle"
    assert state["mates"][0]["suppressed"] is False
    assert [r["entity_type"] for r in state["mates"][0]["references"]] == ["PLANE", "PLANE"]
    assert state["mates"][1]["suppressed"] is True

    diag = diagnose_assembly_mates(state)
    assert diag["broken_mates"] == []
    assert diag["over_constrained"] is False


def test_solidworks_port_create_mate_deletes_leftover_on_overdefined_error():
    deleted = []
    select_by_id_calls = []

    class _FakeFeat:
        def __init__(self, name, ftype, *, err=0, select2_ok=True, nxt=None, sub=None):
            self.Name = name
            self._ftype = ftype
            self._err = err
            self._select2_ok = select2_ok
            self._next = nxt
            self._sub = sub

        def GetTypeName2(self):
            return self._ftype

        def Select2(self, _append, _mark):
            return self._select2_ok

        def GetErrorCode2(self, _warn):
            return (self._err, False)

        def GetFirstSubFeature(self):
            return self._sub

        def GetNextSubFeature(self):
            return self._next

        def GetNextFeature(self):
            return self._next

    existing_mate = _FakeFeat("角度2", "MatePlanarAngleDim", err=0)
    bad_group_feat = _FakeFeat("重合6", "MateCoincident", err=1, select2_ok=False)
    mate_group = _FakeFeat("配合", "MateGroup", sub=existing_mate)

    class _FakeExt:
        def SelectByID2(self, name, etype, *args):
            select_by_id_calls.append((name, etype))
            return True

        def DeleteSelection2(self, opt):
            deleted.append(opt)
            return True

    def _fake_add_mate5(*_args):
        # 模拟 SW2025 AddMate5 返回不带 Name/Select2 的裸 IMate2，并在 MateGroup 插入 '重合6'
        existing_mate._next = bad_group_feat
        return (SimpleNamespace(), 5)

    asm = SimpleNamespace(
        Extension=_FakeExt(),
        GetTitle=lambda: "ASM.SLDASM",
        ClearSelection2=lambda _all: None,
        EditRebuild3=lambda: True,
        FirstFeature=lambda: mate_group,
        AddMate5=_fake_add_mate5,
    )
    port = SolidWorksMateBuilderPort(asm)
    with pytest.raises(RuntimeError, match="status=5"):
        port.create_mate(
            {
                "id": "M_OVER",
                "type": "coincident",
                "references": [
                    {"component": "a", "entity": "上视基准面", "entity_type": "PLANE"},
                    {"component": "b", "entity": "上视基准面", "entity_type": "PLANE"},
                ],
            }
        )
    assert deleted == [0]
    assert ("重合6", "MATE") in select_by_id_calls

