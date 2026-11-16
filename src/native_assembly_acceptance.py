# -*- coding: utf-8 -*-
"""焊件分组、整机参数联动改型、原生配合求解、干涉检测、运动范围与保存重开验收（T-ASM-01..08）。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def _sha256(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def preview_conveyor_assembly_resize(
    *,
    base_roller_length_mm: float,
    target_roller_length_mm: float,
    rail_length_mm: float = 1100.0,
    rail_section_mm: tuple[float, float, float] = (50.0, 50.0, 3.0),
    axial_clearance_each_side_mm: float = 5.0,
) -> dict[str, Any]:
    """T-ASM-08 预览阶段：不启动 SolidWorks，校验改型范围并生成联动参数差分表。"""
    for name, val in (
        ("base_roller_length_mm", base_roller_length_mm),
        ("target_roller_length_mm", target_roller_length_mm),
        ("rail_length_mm", rail_length_mm),
        ("axial_clearance_each_side_mm", axial_clearance_each_side_mm),
    ):
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) <= 0:
            raise ValueError(f"{name} 必须是大于 0 的有限数值")
    if not (300.0 <= float(target_roller_length_mm) <= 1600.0):
        raise ValueError(f"目标滚筒长度 {target_roller_length_mm:g} mm 超出已确认安全改型范围 [300, 1600] mm")

    rail_w = float(rail_section_mm[0])
    clear_gap_before = float(base_roller_length_mm) + 2.0 * float(axial_clearance_each_side_mm)
    clear_gap_after = float(target_roller_length_mm) + 2.0 * float(axial_clearance_each_side_mm)
    center_dist_before = clear_gap_before + rail_w
    center_dist_after = clear_gap_after + rail_w
    outer_width_before = clear_gap_before + 2.0 * rail_w
    outer_width_after = clear_gap_after + 2.0 * rail_w
    delta_w = outer_width_after - outer_width_before

    return {
        "status": "preview_ready",
        "cad_executed": False,
        "production_approved": False,
        "base_roller_length_mm": float(base_roller_length_mm),
        "target_roller_length_mm": float(target_roller_length_mm),
        "rail_length_mm": float(rail_length_mm),
        "delta_width_mm": round(delta_w, 4),
        "linked_parameters": [
            {
                "component": "动力滚筒 (x2 + 1 备用配置)",
                "parameter": "overall_length_mm",
                "before_mm": float(base_roller_length_mm),
                "after_mm": float(target_roller_length_mm),
                "rule": "筒长随整机内宽调整，Ø15/M10 轴端配合接口保持不变",
            },
            {
                "component": "右纵梁_方管50x50x3",
                "parameter": "rail_center_distance_mm",
                "before_mm": round(center_dist_before, 4),
                "after_mm": round(center_dist_after, 4),
                "rule": "纵梁中心距 = 滚筒总长 + 2×轴向间隙 + 纵梁截面宽",
            },
            {
                "component": "右侧钣金连接角码",
                "parameter": "bracket_right_offset_mm",
                "before_mm": round(center_dist_before, 4),
                "after_mm": round(center_dist_after, 4),
                "rule": "随右纵梁同步外移，保持贴合面重合配合",
            },
            {
                "component": "整机外包总宽",
                "parameter": "envelope_width_mm",
                "before_mm": round(outer_width_before, 4),
                "after_mm": round(outer_width_after, 4),
                "rule": "两侧纵梁外缘跨距",
            },
        ],
    }


def classify_weldment_groups(components: list[dict[str, Any]]) -> dict[str, Any]:
    """T-ASM-02 按钣金、滚筒/车件、方管统计与核对装配分组。"""
    groups: dict[str, list[dict[str, Any]]] = {
        "钣金": [],
        "滚筒_车件": [],
        "方管": [],
        "未分类": [],
    }
    for comp in components:
        if comp.get("suppressed"):
            continue
        cat = str(comp.get("category", "")).strip()
        name = str(comp.get("name", ""))
        path_name = Path(str(comp.get("path", ""))).stem
        if cat == "方管" or "方管" in name or "方管" in path_name:
            groups["方管"].append(comp)
        elif cat == "钣金" or "钣金" in name or "角码" in path_name or "折弯" in path_name:
            groups["钣金"].append(comp)
        elif cat in {"滚筒", "车件", "滚筒_车件"} or any(k in path_name or k in name for k in ("滚筒", "销轴", "车件")):
            groups["滚筒_车件"].append(comp)
        else:
            groups["未分类"].append(comp)

    counts = {k: len(v) for k, v in groups.items()}
    return {
        "counts": counts,
        "total_active": sum(counts.values()),
        "unclassified_count": counts["未分类"],
        "all_classified": counts["未分类"] == 0 and counts["钣金"] > 0 and counts["滚筒_车件"] > 0 and counts["方管"] > 0,
        "groups": {
            key: [{"name": c["name"], "path": Path(c["path"]).name, "position_mm": c.get("position_mm")} for c in items]
            for key, items in groups.items()
            if items
        },
    }


def audit_assembly_references_native(
    app,
    module,
    assembly_path: str | Path,
    *,
    expected_root: str | Path | None = None,
) -> dict[str, Any]:
    """T-ASM-01 只读检查装配体引用依赖、真实缺件与越界外部引用，绝不创建虚构零件替代缺件。"""
    asm_file = Path(assembly_path).expanduser().resolve(strict=True)
    root_bound = Path(expected_root).expanduser().resolve() if expected_root is not None else None
    raw_deps = list(app.GetDocumentDependencies2(str(asm_file), True, False, False) or ())
    # GetDocumentDependencies2 返回 [name0, path0, name1, path1, ...]
    pairs: list[dict[str, Any]] = []
    missing: list[dict[str, str]] = []
    present: list[dict[str, str]] = []
    external: list[dict[str, str]] = []
    for idx in range(0, len(raw_deps) - 1, 2):
        dep_name = str(raw_deps[idx])
        dep_path = Path(str(raw_deps[idx + 1]))
        exists = dep_path.is_file()
        is_external = bool(root_bound is not None and not dep_path.resolve().is_relative_to(root_bound))
        entry = {"name": dep_name, "path": str(dep_path), "exists": exists, "external": is_external}
        pairs.append(entry)
        if not exists:
            missing.append({"name": dep_name, "path": str(dep_path)})
        else:
            present.append({"name": dep_name, "path": str(dep_path)})
            if is_external:
                external.append({"name": dep_name, "path": str(dep_path)})

    status = (
        "missing_references_detected"
        if missing
        else ("external_references_detected" if external else "all_references_present")
    )
    return {
        "assembly_path": str(asm_file),
        "dependency_count": len(pairs),
        "present_count": len(present),
        "missing_count": len(missing),
        "external_count": len(external),
        "missing_references": missing,
        "external_references": external,
        "present_references": present,
        "fabricated_substitutes": 0,
        "status": status,
    }


def _comp_standard_planes(comp, module) -> dict[str, Any]:
    import solidworks_generator as sw

    by_axis: dict[str, Any] = {}
    feat_raw = comp.FirstFeature()
    seen = 0
    while feat_raw is not None and seen < 64:
        seen += 1
        feat = sw._as_interface(module, feat_raw, "IFeature")
        if str(sw._com_read(feat, "GetTypeName2")) == "RefPlane":
            try:
                ref_plane = sw._as_interface(module, feat.GetSpecificFeature2(), "IRefPlane")
                arr = list(ref_plane.Transform.ArrayData)
                nx, ny, nz = abs(float(arr[6])), abs(float(arr[7])), abs(float(arr[8]))
                if nz > 0.9 and "xy" not in by_axis:
                    by_axis["xy"] = feat
                elif ny > 0.9 and "xz" not in by_axis:
                    by_axis["xz"] = feat
                elif nx > 0.9 and "yz" not in by_axis:
                    by_axis["yz"] = feat
            except Exception:
                pass
            name = str(getattr(feat, "Name", "") or "")
            low = name.casefold()
            if "xy" not in by_axis and ("前视" in name or "front" in low):
                by_axis["xy"] = feat
            elif "xz" not in by_axis and ("上视" in name or "top" in low):
                by_axis["xz"] = feat
            elif "yz" not in by_axis and ("右视" in name or "right" in low):
                by_axis["yz"] = feat
        feat_raw = feat.GetNextFeature()
    if set(by_axis) != {"xy", "xz", "yz"}:
        raise RuntimeError(f"组件 {comp.Name2} 未能解析齐 3 个标准基准面：{list(by_axis)}")
    return by_axis


def _find_comp_cylindrical_face(
    comp,
    module,
    *,
    target_radius_mm: float,
    target_z_mm: float | None = None,
    tol_mm: float = 0.6,
):
    import solidworks_generator as sw

    for raw_body in comp.GetBodies2(0) or ():
        body = sw._as_interface(module, raw_body, "IBody2")
        for raw_face in body.GetFaces() or ():
            face = sw._as_interface(module, raw_face, "IFace2")
            surf = sw._as_interface(module, face.GetSurface(), "ISurface")
            if not surf.IsCylinder():
                continue
            params = list(surf.CylinderParams)
            radius_mm = abs(float(params[6])) * 1000.0
            if abs(radius_mm - target_radius_mm) > tol_mm:
                continue
            if target_z_mm is not None:
                box = [float(v) * 1000.0 for v in face.GetBox()]
                z_lo, z_hi = min(box[2], box[5]), max(box[2], box[5])
                if not (z_lo - 5.0 <= target_z_mm <= z_hi + 5.0):
                    continue
            return face
    raise RuntimeError(f"组件 {comp.Name2} 未找到半径 {target_radius_mm:g} mm 的圆柱配合面")


def _select_entities_for_mate(model, module, entities: list[Any]) -> None:
    import solidworks_generator as sw

    model.ClearSelection2(True)
    sel_data = model.SelectionManager.CreateSelectData
    sel_data.Mark = 1
    for idx, ent_raw in enumerate(entities):
        ent = sw._as_interface(module, ent_raw, "IEntity")
        if not ent.Select4(idx > 0, sel_data):
            raise RuntimeError(f"配合实体 #{idx + 1} 选择失败")


def _add_mate_checked(
    model,
    asm,
    module,
    *,
    name: str,
    mate_type: int,
    entities: list[Any],
    alignment: int = 0,
    flip: bool = False,
    distance_mm: float = 0.0,
    angle_deg: float = 0.0,
    allow_error: bool = False,
) -> tuple[Any, int]:
    import solidworks_generator as sw
    from src.a01_next.native_production import feature_error

    _select_entities_for_mate(model, module, entities)
    d_m = float(distance_mm) / 1000.0
    a_rad = math.radians(float(angle_deg))
    res = asm.AddMate5(
        int(mate_type),
        int(alignment),
        bool(flip),
        d_m,
        d_m,
        d_m,
        0.0,
        0.0,
        a_rad,
        a_rad,
        a_rad,
        False,
        False,
        0,
    )
    mate_obj = res[0] if isinstance(res, tuple) else res
    # SolidWorks swAddMateError_e: swAddMateError_NoError == 1 (0 is ErrorUnknown, 5 is OverDefinedAssembly)
    err_code = int(res[1]) if isinstance(res, tuple) and len(res) > 1 else (1 if mate_obj is not None else 0)
    model.ClearSelection2(True)
    model.EditRebuild3()

    add_ok = (mate_obj is not None) and (err_code == 1)
    feat = None
    feat_err = 0
    if mate_obj is not None:
        feat = sw._as_interface(module, mate_obj, "IFeature")
        try:
            feat.Name = name
        except Exception:
            pass
        feat_err = feature_error(feat)

    effective_error = 0 if (add_ok and feat_err == 0) else (feat_err if feat_err != 0 else (err_code if err_code != 1 else -1))
    if not allow_error and effective_error != 0:
        raise RuntimeError(f"配合 {name} 求解失败：AddMate5 status={err_code} (1=NoError), feature_err={feat_err}")
    return feat, effective_error


def inspect_assembly_mates_and_interferences(model, module) -> dict[str, Any]:
    """扫描当前打开装配体的 MateGroup 全部配合错误码及 InterferenceDetectionManager 体积干涉。"""
    import solidworks_generator as sw
    from src.a01_next.native_production import feature_error
    from ql5050px.native_machine import read_member

    rebuilt = bool(read_member(model, "EditRebuild3"))
    mates: list[dict[str, Any]] = []
    mate_errors: list[dict[str, Any]] = []

    def _walk_sub(sub_raw):
        cur = sub_raw
        seen = 0
        while cur is not None and seen < 512:
            seen += 1
            feat = sw._as_interface(module, cur, "IFeature")
            kind = str(read_member(feat, "GetTypeName2"))
            if kind.startswith("Mate"):
                code = feature_error(feat)
                rec = {"name": str(feat.Name), "type": kind, "error_code": code}
                mates.append(rec)
                if code != 0:
                    mate_errors.append(rec)
            cur = read_member(feat, "GetNextSubFeature")

    top = read_member(model, "FirstFeature")
    seen_top = 0
    while top is not None and seen_top < 512:
        seen_top += 1
        t_feat = sw._as_interface(module, top, "IFeature")
        if str(read_member(t_feat, "GetTypeName2")) == "MateGroup":
            _walk_sub(read_member(t_feat, "GetFirstSubFeature"))
        top = read_member(t_feat, "GetNextFeature")

    asm = sw._as_interface(module, model, "IAssemblyDoc")
    mgr = sw._as_interface(module, asm.InterferenceDetectionManager, "IInterferenceDetectionMgr")
    interferences: list[dict[str, Any]] = []
    try:
        mgr.TreatCoincidenceAsInterference = False
        mgr.TreatSubAssembliesAsComponents = False
        mgr.IncludeMultibodyPartInterferences = True
        raw_hits = list(mgr.GetInterferences() or ())
        for raw_hit in raw_hits:
            hit = sw._as_interface(module, raw_hit, "IInterference")
            vol_mm3 = float(hit.Volume) * 1e9
            comp_names = []
            for raw_c in list(hit.Components or ()):
                c = sw._as_interface(module, raw_c, "IComponent2")
                comp_names.append(str(c.Name2))
            interferences.append(
                {
                    "components": comp_names,
                    "volume_mm3": round(vol_mm3, 4),
                    "is_fastener": bool(hit.IsFastener),
                }
            )
    finally:
        try:
            mgr.Done()
        except Exception:
            pass

    box_raw = asm.GetBox(0)
    envelope_mm = None
    if box_raw and len(box_raw) == 6:
        b = [float(v) * 1000.0 for v in box_raw]
        envelope_mm = {
            "bounds_mm": [round(v, 3) for v in b],
            "size_xyz_mm": [round(b[3] - b[0], 3), round(b[4] - b[1], 3), round(b[5] - b[2], 3)],
        }

    comp_rows: list[dict[str, Any]] = []
    for raw_c in list(asm.GetComponents(True) or ()):
        comp = sw._as_interface(module, raw_c, "IComponent2")
        suppressed = bool(comp.IsSuppressed())
        c_path = str(comp.GetPathName() or "")
        pos_mm = None
        rot_matrix = None
        if not suppressed and comp.Transform2 is not None:
            arr = [float(v) for v in comp.Transform2.ArrayData]
            pos_mm = [round(arr[9] * 1000.0, 3), round(arr[10] * 1000.0, 3), round(arr[11] * 1000.0, 3)]
            rot_matrix = [round(v, 6) for v in arr[:9]]
        category = ""
        if not suppressed:
            try:
                c_doc = comp.GetModelDoc2()
                if c_doc is not None:
                    c_model = sw._as_interface(module, c_doc, "IModelDoc2")
                    val_res = c_model.Extension.CustomPropertyManager("").Get5("PartCategory", False)
                    if isinstance(val_res, tuple) and len(val_res) >= 2:
                        category = str(val_res[1] or "")
            except Exception:
                category = ""
        comp_rows.append(
            {
                "name": str(comp.Name2),
                "path": c_path,
                "suppressed": suppressed,
                "category": category,
                "position_mm": pos_mm,
                "rotation": rot_matrix,
            }
        )

    return {
        "rebuilt": rebuilt,
        "mate_count": len(mates),
        "mates": mates,
        "mate_error_count": len(mate_errors),
        "mate_errors": mate_errors,
        "mates_solved": rebuilt and len(mates) > 0 and len(mate_errors) == 0,
        "interference_count": len(interferences),
        "interferences": interferences,
        "envelope": envelope_mm,
        "components": comp_rows,
        "weldment_groups": classify_weldment_groups(comp_rows),
    }


def check_native_assembly_mates(
    plan: dict[str, Any],
    *,
    assembly_path: str | Path,
    sw_exe: str | Path | None = None,
    active_session: tuple[Any, Any, Any] | None = None,
) -> dict[str, Any]:
    """供 a01_next.mate_check.check_mates(plan, checker=...) 调用的真实 Windows 原生配合检查器。"""
    from sw_owned_launch import owned_solidworks
    from sw_session import close_owned_document, require_model_write, run_on_task_sta
    import solidworks_generator as sw

    asm_file = Path(assembly_path).expanduser().resolve(strict=True)

    def _inspect_with_app(app, module, lease) -> dict[str, Any]:
        opened = app.OpenDoc6(str(asm_file), 2, 1, "", 0, 0)
        raw = opened[0] if isinstance(opened, tuple) else opened
        if raw is None:
            raise RuntimeError(f"无法打开装配体进行配合求解核验：{asm_file}")
        model = sw._as_interface(module, raw, "IModelDoc2")
        title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(title, handle_id=id(raw))
        try:
            inspection = inspect_assembly_mates_and_interferences(model, module)
        finally:
            close_owned_document(lease, app, title)
            for child_t in list(lease.owned_docs):
                close_owned_document(lease, app, child_t)
        rows = []
        for row in plan.get("interface_checks", []):
            rows.append(
                {
                    "parameter": row["parameter"],
                    "rule": row["rule"],
                    "mate_status": "solved" if inspection["mates_solved"] else "mate_error",
                    "reason": f"SolidWorks native rebuild={inspection['rebuilt']}, mates={inspection['mate_count']}, errors={inspection['mate_error_count']}, interferences={inspection['interference_count']}",
                }
            )
        return {
            "status": "native_mates_verified" if inspection["mates_solved"] and inspection["interference_count"] == 0 else "native_check_failed",
            "backend": "solidworks_native",
            "track": "next",
            "mates_solved": inspection["mates_solved"],
            "cad_executed": True,
            "sw_live": "verified_on_windows_sw2025",
            "assembly_path": str(asm_file),
            "mate_count": inspection["mate_count"],
            "mate_error_count": inspection["mate_error_count"],
            "interference_count": inspection["interference_count"],
            "rows": rows,
            "production_approved": False,
        }

    if active_session is not None:
        app, module, lease = active_session
        return _inspect_with_app(app, module, lease)
    if sw_exe is None:
        raise ValueError("check_native_assembly_mates 需要提供 sw_exe 或 active_session")

    def _job():
        with owned_solidworks(Path(sw_exe)) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, "ISldWorks")
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            return _inspect_with_app(app, module, lease)

    return run_on_task_sta(_job, timeout=300, task_name="check-native-assembly-mates")


def _delete_mate_feature(model, module, feat) -> None:
    import solidworks_generator as sw

    model.ClearSelection2(True)
    selected = False
    try:
        selected = bool(sw._as_interface(module, feat, "IEntity").Select4(False, None))
    except Exception:
        selected = False
    if not selected:
        try:
            f_name = str(feat.Name)
            selected = bool(model.Extension.SelectByID2(f_name, "MATE", 0.0, 0.0, 0.0, False, 0, None, 0))
        except Exception:
            selected = False
    if selected:
        try:
            model.Extension.DeleteSelection2(0)
        except Exception:
            pass
    model.ClearSelection2(True)
    model.EditRebuild3()


def _find_feature_first_dimension(feat, module):
    import solidworks_generator as sw
    from src.ql5050px.native_machine import read_member

    disp_raw = None
    for candidate in (feat, read_member(feat, "GetSpecificFeature2") if hasattr(feat, "GetSpecificFeature2") else None):
        if candidate is None:
            continue
        try:
            mate_iface = sw._as_interface(module, candidate, "IMate2")
            disp_raw = mate_iface.DisplayDimension2(0) or mate_iface.DisplayDimension
            if disp_raw is not None:
                break
        except Exception:
            pass
    if disp_raw is None:
        try:
            disp_raw = read_member(feat, "GetFirstDisplayDimension")
        except Exception:
            disp_raw = None
    if disp_raw is None:
        return None
    try:
        disp = sw._as_interface(module, disp_raw, "IDisplayDimension")
        dim_raw = disp.GetDimension2(0)
        if dim_raw is None:
            return None
        return sw._as_interface(module, dim_raw, "IDimension")
    except Exception:
        return None


def run_assembly_acceptance_suite(
    output_dir: str | Path,
    *,
    sw_exe: str | Path,
) -> dict[str, Any]:
    """在隔离目录完整执行 T-ASM-01..08 全部正反例实机验证并保存模型与证据。"""
    import ezdxf
    from bend_allowance import resolve_fixed_bend_deduction
    from cad_analyzer import analyze_dxf
    from ql5050px.native_machine import math_transform
    from roller_spec import RollerSpec
    import solidworks_generator as sw
    from square_tube_part import SquareTubeHole, SquareTubeSpec, generate_square_tube_part
    from sw_owned_launch import owned_solidworks
    from sw_session import close_owned_document, require_model_write, run_on_task_sta
    from turned_part import TurnedPartPlan, generate_turned_part

    root = Path(output_dir).expanduser().resolve()
    if root.exists():
        raise FileExistsError(f"整机验收输出目录已存在：{root}")
    root.mkdir(parents=True, exist_ok=False)
    models_dir = root / "models_800"
    models_680_dir = root / "models_680"
    neg_dir = root / "negative_cases"
    for folder in (models_dir, models_680_dir, neg_dir):
        folder.mkdir(parents=True, exist_ok=True)

    preview = preview_conveyor_assembly_resize(
        base_roller_length_mm=680.0,
        target_roller_length_mm=800.0,
        rail_length_mm=1100.0,
    )
    invalid_preview_blocked = False
    try:
        preview_conveyor_assembly_resize(base_roller_length_mm=680.0, target_roller_length_mm=-50.0)
    except ValueError:
        invalid_preview_blocked = True

    def _job() -> dict[str, Any]:
        report: dict[str, Any] = {
            "scope": "isolated_conveyor_subassembly_acceptance",
            "production_approved": False,
            "preview_680_to_800": preview,
            "invalid_preview_blocked": invalid_preview_blocked,
        }
        with owned_solidworks(Path(sw_exe)) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, "ISldWorks")
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            math_util = sw._as_interface(module, app.GetMathUtility(), "IMathUtility")

            # --- 1. 生成全部四类零件（方管纵梁、方管导向臂、t3折弯角码、车件销轴、680与800动力滚筒） ---
            rail_spec = SquareTubeSpec(
                outer_width_mm=50.0,
                outer_height_mm=50.0,
                wall_thickness_mm=3.0,
                length_mm=1100.0,
                miter_start_deg=45.0,
                miter_end_deg=45.0,
                holes=(
                    SquareTubeHole(shape="circle", x_mm=160.0, offset_mm=0.0, diameter_mm=20.0, face="side", through_both_walls=True),
                    SquareTubeHole(shape="circle", x_mm=340.0, offset_mm=0.0, diameter_mm=20.0, face="side", through_both_walls=True),
                    SquareTubeHole(shape="circle", x_mm=550.0, offset_mm=0.0, diameter_mm=20.0, face="side", through_both_walls=True),
                    SquareTubeHole(shape="circle", x_mm=800.0, offset_mm=0.0, diameter_mm=20.0, face="side", through_both_walls=True),
                ),
                label="机架纵梁",
            )
            arm_spec = SquareTubeSpec(
                outer_width_mm=40.0,
                outer_height_mm=30.0,
                wall_thickness_mm=2.0,
                length_mm=120.0,
                miter_start_deg=0.0,
                miter_end_deg=30.0,
                holes=(SquareTubeHole(shape="circle", x_mm=30.0, offset_mm=0.0, diameter_mm=16.0, face="side", through_both_walls=True),),
                label="导向挡臂",
            )

            # 钣金 L 角码 DXF (80×50, t=3, R=1, 90°, BD=5.0)
            bracket_dxf = root / "bracket_t3_source.dxf"
            doc = ezdxf.new()
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0.0, 0.0), (80.0, 0.0), (80.0, 50.0), (0.0, 50.0)], close=True)
            msp.add_circle((20.0, 25.0), 5.0)
            msp.add_circle((60.0, 25.0), 5.0)
            doc.layers.new("BEND", dxfattribs={"color": 1})
            msp.add_line((40.0, 0.0), (40.0, 50.0), dxfattribs={"layer": "BEND", "color": 1})
            doc.saveas(bracket_dxf)
            bracket_analysis = analyze_dxf(bracket_dxf)
            bracket_outer = next(i for i, p in enumerate(bracket_analysis.profiles) if p.kind != "CIRCLE")
            bd_t3, _ = resolve_fixed_bend_deduction(
                thickness_mm=3.0, radius_mm=1.0, angle_degrees=90.0, deduction_mm=5.0, material_name="explicit_operator_material_unconfirmed"
            )

            # 车件定位台阶销轴 (Ø16 主体穿过 Ø20 纵梁孔 + Ø24 轴肩限位在左纵梁外侧)
            pin_plan = TurnedPartPlan(
                axis="horizontal",
                axis_position=0.0,
                axis_source="centerline",
                profile=(
                    (0.0, 0.0),
                    (0.0, 12.0),
                    (15.0, 12.0),
                    (15.0, 8.0),
                    (85.0, 8.0),
                    (85.0, 0.0),
                    (0.0, 0.0),
                ),
                threads=(),
                holes=(),
                label="定位台阶销轴",
            )

            def _make_roller_spec(length_mm: float) -> RollerSpec:
                return RollerSpec(
                    roller_type="动力滚筒",
                    overall_length_mm=length_mm,
                    outer_diameter_mm=50.0,
                    wall_thickness_mm=1.5,
                    shaft_diameter_mm=12.0,
                    shaft_projection_mm=18.0,
                    shaft_step_diameter_mm=None,
                    shaft_thread_designation="M8",
                    sprocket_teeth=14,
                    chain_pitch_mm=12.7,
                )

            # 生成 800 系列隔离零件集
            rail_800 = generate_square_tube_part(rail_spec, models_dir / "机架纵梁_方管50x50x3.SLDPRT")
            arm_800 = generate_square_tube_part(arm_spec, models_dir / "导向挡臂_方管40x20x2.SLDPRT")
            brk_800 = sw.generate_sheet_metal_with_relief_retries(
                bracket_analysis,
                bracket_outer,
                [0],
                3.0,
                1.0,
                90.0,
                models_dir / "端联接角码_钣金t3.SLDPRT",
                bend_allowance=bd_t3,
                cad_import=False,
            )
            # 补充钣金自定义属性 PartCategory=钣金
            pin_800_path = Path(generate_turned_part(pin_plan, models_dir / "定位台阶销轴_车件.SLDPRT"))
            rol_800 = sw.generate_roller_part(_make_roller_spec(800.0), models_dir / "动力滚筒_L800.SLDPRT")

            # 复制基础件到 680 目录并生成 680 滚筒
            import shutil

            for src_f in (rail_800.path, arm_800.path, Path(brk_800.path), pin_800_path):
                shutil.copy2(src_f, models_680_dir / src_f.name)
            rol_680 = sw.generate_roller_part(_make_roller_spec(680.0), models_680_dir / "动力滚筒_L680.SLDPRT")

            asm_template = app.GetUserPreferenceStringValue(9)
            if not asm_template or not Path(asm_template).is_file():
                asm_template = r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2025\templates\gb_assembly.asmdot"

            def _open_part_owned(p_path: Path):
                opened = app.OpenDoc6(str(p_path), 1, 1, "", 0, 0)
                raw_p = opened[0] if isinstance(opened, tuple) else opened
                if raw_p is None:
                    raise RuntimeError(f"无法打开零件用于总装插入：{p_path}")
                p_doc = sw._as_interface(module, raw_p, "IModelDoc2")
                p_title = str(sw._com_read(p_doc, "GetTitle"))
                lease.note_owned_document(p_title, handle_id=id(raw_p))
                return p_doc, p_title

            def _build_conveyor_assembly(
                folder: Path,
                asm_filename: str,
                roller_path: Path,
                roller_len_mm: float,
                *,
                create_suppressed_config: bool = False,
            ) -> dict[str, Any]:
                part_files = [
                    folder / "机架纵梁_方管50x50x3.SLDPRT",
                    folder / "导向挡臂_方管40x20x2.SLDPRT",
                    folder / "端联接角码_钣金t3.SLDPRT",
                    folder / "定位台阶销轴_车件.SLDPRT",
                    roller_path,
                ]
                opened_titles: list[str] = []
                raw_asm = None
                asm_title = None
                try:
                    for pf in part_files:
                        p_doc, pt = _open_part_owned(pf)
                        opened_titles.append(pt)
                        # 为钣金/滚筒/车件写入 PartCategory 自定义属性以便 BOM 与分组直接读取
                        cat = (
                            "方管"
                            if "方管" in pf.stem
                            else "钣金"
                            if "钣金" in pf.stem
                            else "滚筒"
                            if "滚筒" in pf.stem
                            else "车件"
                        )
                        try:
                            p_doc.Extension.CustomPropertyManager("").Add3("PartCategory", 30, cat, 2)
                            p_doc.Save3(1, 0, 0)
                        except Exception:
                            pass

                    raw_asm = app.NewDocument(asm_template, 0, 0.0, 0.0)
                    if raw_asm is None:
                        raise RuntimeError("创建装配体文档失败")
                    model = sw._as_interface(module, raw_asm, "IModelDoc2")
                    asm = sw._as_interface(module, raw_asm, "IAssemblyDoc")
                    asm_title = str(sw._com_read(model, "GetTitle"))
                    lease.note_owned_document(asm_title, handle_id=id(raw_asm))
                    app.ActivateDoc3(asm_title, False, 0, 0)

                    # 几何布局：
                    # left_rail 中心在 X=0, Y=0, Z∈[0,1100]（内侧面 X=+25，外侧面 X=-25）
                    # 滚筒总长 L_r，两侧各留 5 mm 轴向间隙，因此滚筒中心在 X_mid = 25 + 5 + L_r/2 = 30 + L_r/2
                    # right_rail 内侧面在 X = 25 + 5 + L_r + 5 = 35 + L_r，中心在 X_right = 60 + L_r
                    rail_center_dist = roller_len_mm + 60.0
                    roller_mid_x = 30.0 + roller_len_mm / 2.0

                    def _insert(p_file: Path, x_mm: float, y_mm: float, z_mm: float, fix: bool = False):
                        app.ActivateDoc3(asm_title, False, 0, 0)
                        raw_c = asm.AddComponent5(str(p_file), 0, "", False, "", x_mm / 1000.0, y_mm / 1000.0, z_mm / 1000.0)
                        if raw_c is None:
                            raise RuntimeError(f"AddComponent5 插入组件失败：{p_file.name}")
                        comp = sw._as_interface(module, raw_c, "IComponent2")
                        arr = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, x_mm / 1000.0, y_mm / 1000.0, z_mm / 1000.0, 1.0, 0.0, 0.0, 0.0]
                        comp.Transform2 = math_transform(math_util, arr)
                        model.ClearSelection2(True)
                        comp.Select4(False, None, False)
                        if fix:
                            asm.FixComponent()
                        else:
                            asm.UnfixComponent()
                        model.ClearSelection2(True)
                        return comp

                    c_left = _insert(part_files[0], 0.0, 0.0, 0.0, fix=True)
                    c_right = _insert(part_files[0], rail_center_dist, 0.0, 0.0, fix=False)
                    c_rol1 = _insert(roller_path, roller_mid_x, 0.0, 340.0, fix=False)
                    c_rol2 = _insert(roller_path, roller_mid_x, 0.0, 800.0, fix=False)
                    c_rol_spare = _insert(roller_path, roller_mid_x, 0.0, 980.0, fix=False)
                    # 台阶销轴 X∈[-45, +40]，轴肩 Ø24 在 X∈[-45, -30] 位于左纵梁外侧面 X=-25 之外 5mm，Ø16 杆穿过 Ø20 孔 (Z=550)
                    c_pin = _insert(part_files[3], -45.0, 0.0, 550.0, fix=False)
                    # 钣金角码位于两根纵梁顶部上方 Y=+60 mm, Z=60 mm 处，横向外侧贴合，与所有件保持净空
                    c_brk_l = _insert(part_files[2], -50.0, 60.0, 60.0, fix=False)
                    c_brk_r = _insert(part_files[2], rail_center_dist + 10.0, 60.0, 60.0, fix=False)
                    # 导向挡臂位于机架内侧通道 X=+65 mm，与左纵梁 Z=160 mm 侧孔同轴铰接（预倾 10° 避免零角二面角退化）
                    c_arm = _insert(part_files[1], 65.0, 0.0, 130.0, fix=False)
                    rad10 = math.radians(10.0)
                    c10, s10 = math.cos(rad10), math.sin(rad10)
                    # 绕 X 轴预旋 10° 并令局部孔 (0, 0, 30) 落在 (65, 0, 160)
                    c_arm.Transform2 = math_transform(
                        math_util,
                        [
                            1.0, 0.0, 0.0,
                            0.0, c10, s10,
                            0.0, -s10, c10,
                            0.065, (30.0 * s10) / 1000.0, (160.0 - 30.0 * c10) / 1000.0,
                            1.0, 0.0, 0.0, 0.0,
                        ],
                    )

                    p_left = _comp_standard_planes(c_left, module)
                    p_right = _comp_standard_planes(c_right, module)
                    p_rol1 = _comp_standard_planes(c_rol1, module)
                    p_rol2 = _comp_standard_planes(c_rol2, module)
                    p_rol_s = _comp_standard_planes(c_rol_spare, module)
                    p_pin = _comp_standard_planes(c_pin, module)
                    p_brk_l = _comp_standard_planes(c_brk_l, module)
                    p_brk_r = _comp_standard_planes(c_brk_r, module)
                    p_arm = _comp_standard_planes(c_arm, module)

                    # 原生配合：COINCIDENT(0), CONCENTRIC(1), DISTANCE(5), ANGLE(6)
                    # 1) 右纵梁完全定位（XY重合、XZ重合、YZ间距 = rail_center_dist）
                    _add_mate_checked(model, asm, module, name="右纵梁_Z对齐", mate_type=0, entities=[p_left["xy"], p_right["xy"]], alignment=0)
                    _add_mate_checked(model, asm, module, name="右纵梁_Y对齐", mate_type=0, entities=[p_left["xz"], p_right["xz"]], alignment=0)
                    _add_mate_checked(
                        model, asm, module, name="左右纵梁中心距", mate_type=5, entities=[p_left["yz"], p_right["yz"]], alignment=0, distance_mm=rail_center_dist
                    )

                    # 2) 3 根滚筒定位
                    for label_r, pl_r, z_pos in (
                        ("滚筒1", p_rol1, 340.0),
                        ("滚筒2", p_rol2, 800.0),
                        ("备用滚筒", p_rol_s, 980.0),
                    ):
                        _add_mate_checked(model, asm, module, name=f"{label_r}_高度对齐", mate_type=0, entities=[p_left["xz"], pl_r["xz"]], alignment=0)
                        _add_mate_checked(model, asm, module, name=f"{label_r}_轴向居中", mate_type=5, entities=[p_left["yz"], pl_r["yz"]], alignment=0, distance_mm=roller_mid_x)
                        _add_mate_checked(model, asm, module, name=f"{label_r}_纵向节距", mate_type=5, entities=[p_left["xy"], pl_r["xy"]], alignment=0, distance_mm=z_pos)

                    # 3) 台阶销轴与左纵梁 Ø20 侧孔原生同轴心配合 (CONCENTRIC=1) + 轴向距离定位
                    hole_cyl = _find_comp_cylindrical_face(c_left, module, target_radius_mm=10.0, target_z_mm=550.0)
                    pin_cyl = _find_comp_cylindrical_face(c_pin, module, target_radius_mm=8.0)
                    _add_mate_checked(model, asm, module, name="销轴_孔同心配合", mate_type=1, entities=[hole_cyl, pin_cyl], alignment=0)
                    _add_mate_checked(model, asm, module, name="销轴_轴向限位", mate_type=5, entities=[p_left["yz"], p_pin["yz"]], alignment=0, distance_mm=45.0)

                    # 4) 左右钣金角码定位（跟随各自纵梁 YZ 平面，因此在纵梁间距变化时自动联动）
                    _add_mate_checked(model, asm, module, name="左角码_横向贴合", mate_type=5, entities=[p_left["yz"], p_brk_l["yz"]], alignment=0, distance_mm=50.0)
                    _add_mate_checked(model, asm, module, name="左角码_顶面间距", mate_type=5, entities=[p_left["xz"], p_brk_l["xz"]], alignment=0, distance_mm=60.0)
                    _add_mate_checked(model, asm, module, name="左角码_纵向定位", mate_type=5, entities=[p_left["xy"], p_brk_l["xy"]], alignment=0, distance_mm=60.0)

                    _add_mate_checked(model, asm, module, name="右角码_横向贴合", mate_type=5, entities=[p_right["yz"], p_brk_r["yz"]], alignment=0, distance_mm=10.0)
                    _add_mate_checked(model, asm, module, name="右角码_顶面间距", mate_type=5, entities=[p_left["xz"], p_brk_r["xz"]], alignment=0, distance_mm=60.0)
                    _add_mate_checked(model, asm, module, name="右角码_纵向定位", mate_type=5, entities=[p_left["xy"], p_brk_r["xy"]], alignment=0, distance_mm=60.0)

                    # 5) 导向挡臂真实单自由度铰接机构：同轴心(CONCENTRIC) + 轴向距离(DISTANCE=65mm) + 摆角配合(ANGLE=10°..85°)
                    hinge_rail_cyl = _find_comp_cylindrical_face(c_left, module, target_radius_mm=10.0, target_z_mm=160.0)
                    hinge_arm_cyl = _find_comp_cylindrical_face(c_arm, module, target_radius_mm=8.0)
                    _add_mate_checked(model, asm, module, name="导向臂_铰接同心", mate_type=1, entities=[hinge_rail_cyl, hinge_arm_cyl], alignment=0)
                    _add_mate_checked(model, asm, module, name="导向臂_轴向定位", mate_type=5, entities=[p_left["yz"], p_arm["yz"]], alignment=0, distance_mm=65.0)
                    angle_feat, _ = _add_mate_checked(
                        model, asm, module, name="导向臂摆角配合", mate_type=6, entities=[p_left["xz"], p_arm["xz"]], alignment=0, angle_deg=10.0
                    )

                    default_cfg = str(model.ConfigurationManager.ActiveConfiguration.Name)
                    inspection_default = inspect_assembly_mates_and_interferences(model, module)

                    # T-ASM-06 在 800 总成上执行 10°, 35°, 60°, 85° 四档真实铰接摆角运动范围扫掠
                    motion_sweep: list[dict[str, Any]] = []
                    if create_suppressed_config:
                        angle_dim = _find_feature_first_dimension(angle_feat, module)
                        for deg in (10.0, 35.0, 60.0, 85.0):
                            if angle_dim is not None and deg > 10.0:
                                angle_dim.SetSystemValue3(math.radians(deg), 1, None)
                            elif deg > 10.0:
                                _delete_mate_feature(model, module, angle_feat)
                                angle_feat, _ = _add_mate_checked(
                                    model, asm, module, name="导向臂摆角配合", mate_type=6, entities=[p_left["xz"], p_arm["xz"]], alignment=0, angle_deg=deg
                                )
                            model.EditRebuild3()
                            step_check = inspect_assembly_mates_and_interferences(model, module)
                            arm_row = next(r for r in step_check["components"] if r["name"] == str(c_arm.Name2))
                            rot = arm_row["rotation"]
                            # 绕 X 轴铰接旋转矩阵主对角 rot[4] = cos(theta)
                            measured_deg = round(math.degrees(math.acos(max(-1.0, min(1.0, abs(rot[4]))))), 2)
                            if not step_check["mates_solved"] or step_check["interference_count"] != 0:
                                raise RuntimeError(f"运动范围扫掠在 {deg}° 发生配合错误或干涉：{step_check}")
                            if abs(measured_deg - deg) > 0.5:
                                raise RuntimeError(f"运动范围扫掠在 {deg}° 实测转角 {measured_deg}° 不符")
                            motion_sweep.append(
                                {
                                    "requested_deg": deg,
                                    "measured_tilt_deg": measured_deg,
                                    "mates_solved": step_check["mates_solved"],
                                    "mate_error_count": step_check["mate_error_count"],
                                    "interference_count": step_check["interference_count"],
                                }
                            )
                        # 恢复 10° 标准位
                        if angle_dim is not None:
                            angle_dim.SetSystemValue3(math.radians(10.0), 1, None)
                            model.EditRebuild3()
                        else:
                            _delete_mate_feature(model, module, angle_feat)
                            angle_feat, _ = _add_mate_checked(
                                model, asm, module, name="导向臂摆角配合", mate_type=6, entities=[p_left["xz"], p_arm["xz"]], alignment=0, angle_deg=10.0
                            )

                        # 创建第二配置“带抑制备用件”，在该配置下抑制备用滚筒 (供 T-ASM-07 与 T-DRW-04 BOM 核验)
                        sup_cfg = "带抑制备用件"
                        spare_name = str(c_rol_spare.Name2)
                        model.AddConfiguration3(sup_cfg, "抑制备用滚筒配置", "", 0)
                        model.ShowConfiguration2(sup_cfg)
                        spare_in_cfg = sw._as_interface(module, asm.GetComponentByName(spare_name), "IComponent2")
                        spare_in_cfg.SetSuppression2(0)  # swComponentSuppressed = 0
                        model.EditRebuild3()
                        sup_check = inspect_assembly_mates_and_interferences(model, module)
                        model.ShowConfiguration2(default_cfg)
                        default_spare = sw._as_interface(module, asm.GetComponentByName(spare_name), "IComponent2")
                        if bool(default_spare.IsSuppressed()):
                            default_spare.SetSuppression2(2)  # swComponentFullyResolved = 2
                        model.EditRebuild3()
                    else:
                        sup_cfg = None
                        sup_check = None

                    out_asm = folder / asm_filename
                    save_err = int(model.SaveAs3(str(out_asm), 0, 2))
                    if save_err != 0 or not out_asm.is_file():
                        raise RuntimeError(f"装配体保存失败：{out_asm} (err={save_err})")
                    new_title = str(sw._com_read(model, "GetTitle"))
                    if new_title and new_title != asm_title:
                        lease.rename_owned(asm_title, new_title)
                        asm_title = new_title

                    return {
                        "assembly_path": str(out_asm),
                        "assembly_sha256": _sha256(out_asm),
                        "default_configuration": default_cfg,
                        "suppressed_configuration": sup_cfg,
                        "default_inspection": inspection_default,
                        "suppressed_inspection": sup_check,
                        "motion_sweep": motion_sweep,
                    }
                finally:
                    if asm_title:
                        close_owned_document(lease, app, asm_title)
                    for pt in reversed(opened_titles):
                        if pt in lease.owned_docs:
                            close_owned_document(lease, app, pt)

            built_680 = _build_conveyor_assembly(models_680_dir, "输送机机架总成_W680.SLDASM", Path(rol_680.path), 680.0, create_suppressed_config=False)
            built_800 = _build_conveyor_assembly(models_dir, "输送机机架总成_W800.SLDASM", Path(rol_800.path), 800.0, create_suppressed_config=True)

            report["assembly_680"] = built_680
            report["assembly_800"] = built_800

            # 核对 680 -> 800 联动改型外包宽度增量 = +120.0 mm
            w680 = built_680["default_inspection"]["envelope"]["size_xyz_mm"][0]
            w800 = built_800["default_inspection"]["envelope"]["size_xyz_mm"][0]
            width_delta = round(w800 - w680, 3)
            if not math.isclose(width_delta, 120.0, abs_tol=0.5):
                raise RuntimeError(f"整机改宽联动外包增量异常：w680={w680}, w800={w800}, delta={width_delta} (期望 +120.0 mm)")
            report["resize_verification"] = {
                "width_680_mm": w680,
                "width_800_mm": w800,
                "measured_delta_mm": width_delta,
                "expected_delta_mm": 120.0,
                "passed": True,
            }

            # --- T-ASM-07 关闭全部文档后重开验证双配置、零断链与零配合错误 ---
            ref_audit_800 = audit_assembly_references_native(app, module, built_800["assembly_path"])
            reopen_opened = app.OpenDoc6(built_800["assembly_path"], 2, 1, "", 0, 0)
            reopen_raw = reopen_opened[0] if isinstance(reopen_opened, tuple) else reopen_opened
            reopen_code = int(reopen_opened[1]) if isinstance(reopen_opened, tuple) and len(reopen_opened) > 1 else 0
            if reopen_raw is None or reopen_code != 0:
                raise RuntimeError(f"重开 800 装配体失败：code={reopen_code}")
            reopen_model = sw._as_interface(module, reopen_raw, "IModelDoc2")
            reopen_title = str(sw._com_read(reopen_model, "GetTitle"))
            lease.note_owned_document(reopen_title, handle_id=id(reopen_raw))
            try:
                reopen_model.ShowConfiguration2(built_800["default_configuration"])
                reopen_default = inspect_assembly_mates_and_interferences(reopen_model, module)
                reopen_model.ShowConfiguration2(built_800["suppressed_configuration"])
                reopen_suppressed = inspect_assembly_mates_and_interferences(reopen_model, module)
                reopen_model.ShowConfiguration2(built_800["default_configuration"])
            finally:
                close_owned_document(lease, app, reopen_title)

            report["reopen_verification"] = {
                "reference_audit": ref_audit_800,
                "default_active_count": sum(not c["suppressed"] for c in reopen_default["components"]),
                "suppressed_active_count": sum(not c["suppressed"] for c in reopen_suppressed["components"]),
                "suppressed_count_in_alt_config": sum(c["suppressed"] for c in reopen_suppressed["components"]),
                "default_mates_solved": reopen_default["mates_solved"],
                "suppressed_mates_solved": reopen_suppressed["mates_solved"],
                "passed": (
                    ref_audit_800["missing_count"] == 0
                    and sum(not c["suppressed"] for c in reopen_default["components"]) == 9
                    and sum(not c["suppressed"] for c in reopen_suppressed["components"]) == 8
                    and reopen_default["mates_solved"]
                    and reopen_suppressed["mates_solved"]
                ),
            }
            if not report["reopen_verification"]["passed"]:
                raise RuntimeError(f"装配体保存重开核验未通过：{report['reopen_verification']}")

            # --- T-ASM-01 负例：隔离副本缺少一个被引用零件时真实检出缺件，不伪造补齐 ---
            neg_missing_dir = neg_dir / "missing_part_case"
            shutil.copytree(models_680_dir, neg_missing_dir)
            neg_missing_asm = neg_missing_dir / "输送机机架总成_W680.SLDASM"
            for dep_f in models_680_dir.glob("*.SLDPRT"):
                app.ReplaceReferencedDocument(str(neg_missing_asm), str(dep_f), str(neg_missing_dir / dep_f.name))
            removed_part = neg_missing_dir / "定位台阶销轴_车件.SLDPRT"
            removed_part.unlink()
            missing_audit = audit_assembly_references_native(
                app, module, neg_missing_asm, expected_root=neg_missing_dir
            )
            if missing_audit["missing_count"] < 1 or removed_part.exists():
                raise RuntimeError(f"缺件负例未能检出缺失的组件依赖：{missing_audit}")
            report["negative_missing_reference_test"] = missing_audit

            # --- T-ASM-04 & T-ASM-05 负例：过定义冲突配合检出 + 故意碰撞体积干涉检出 ---
            neg_conflict_dir = neg_dir / "conflict_and_collision_case"
            shutil.copytree(models_680_dir, neg_conflict_dir)
            neg_asm_path = neg_conflict_dir / "输送机机架总成_W680.SLDASM"
            for dep_f in models_680_dir.glob("*.SLDPRT"):
                app.ReplaceReferencedDocument(str(neg_asm_path), str(dep_f), str(neg_conflict_dir / dep_f.name))
            opened_neg = app.OpenDoc6(str(neg_asm_path), 2, 1, "", 0, 0)
            raw_neg = opened_neg[0] if isinstance(opened_neg, tuple) else opened_neg
            neg_model = sw._as_interface(module, raw_neg, "IModelDoc2")
            neg_asm = sw._as_interface(module, raw_neg, "IAssemblyDoc")
            neg_title = str(sw._com_read(neg_model, "GetTitle"))
            lease.note_owned_document(neg_title, handle_id=id(raw_neg))
            try:
                app.ActivateDoc3(neg_title, False, 0, 0)
                comps = [sw._as_interface(module, rc, "IComponent2") for rc in (neg_asm.GetComponents(True) or ())]
                rails = [c for c in comps if "机架纵梁" in str(c.Name2)]
                pl_0 = _comp_standard_planes(rails[0], module)
                pl_1 = _comp_standard_planes(rails[1], module)
                # 1) 添加与现有“左右纵梁中心距=740mm”矛盾的距离配合 (100mm)
                bad_feat, bad_err = _add_mate_checked(
                    neg_model,
                    neg_asm,
                    module,
                    name="矛盾距离配合_负例",
                    mate_type=5,
                    entities=[pl_0["yz"], pl_1["yz"]],
                    distance_mm=100.0,
                    allow_error=True,
                )
                conflict_scan = inspect_assembly_mates_and_interferences(neg_model, module)
                conflict_detected = (bad_err != 0) or (not conflict_scan["mates_solved"]) or (conflict_scan["mate_error_count"] > 0)
                if bad_feat is not None:
                    _delete_mate_feature(neg_model, module, bad_feat)

                # 2) 插入一根故意与左纵梁重叠 15 mm 的碰撞件检测体积干涉
                collider_path = neg_conflict_dir / "导向挡臂_方管40x20x2.SLDPRT"
                p_doc_col, p_col_title = _open_part_owned(collider_path)
                app.ActivateDoc3(neg_title, False, 0, 0)
                raw_col = neg_asm.AddComponent5(str(collider_path), 0, "", False, "", 0.0, 0.0, 0.200)
                col_comp = sw._as_interface(module, raw_col, "IComponent2")
                # 放置在 (X=10mm, Y=20mm, Z=200mm)，与左纵梁 [-25..25, -25..25, 0..1100] 侧壁实心区直接相交
                col_comp.Transform2 = math_transform(
                    math_util,
                    [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.010, 0.020, 0.200, 1.0, 0.0, 0.0, 0.0],
                )
                neg_model.ClearSelection2(True)
                col_comp.Select4(False, None, False)
                neg_asm.FixComponent()
                neg_model.ClearSelection2(True)
                neg_model.EditRebuild3()
                collision_scan = inspect_assembly_mates_and_interferences(neg_model, module)
            finally:
                close_owned_document(lease, app, neg_title)
                if "p_col_title" in locals() and p_col_title in lease.owned_docs:
                    close_owned_document(lease, app, p_col_title)
                # 关闭装配体自动加载的其余隔离子件
                for extra_title in list(lease.owned_docs):
                    close_owned_document(lease, app, extra_title)

            if not conflict_detected:
                raise RuntimeError("过定义冲突配合负例未被检出")
            if collision_scan["interference_count"] < 1 or any(h["volume_mm3"] <= 0 for h in collision_scan["interferences"]):
                raise RuntimeError(f"故意碰撞负例未检出有效体积干涉：{collision_scan['interferences']}")

            report["negative_mate_conflict_test"] = {
                "add_mate_error_code": bad_err,
                "mate_error_count": conflict_scan["mate_error_count"],
                "mates_solved": conflict_scan["mates_solved"],
                "conflict_detected": conflict_detected,
            }
            report["negative_collision_test"] = {
                "interference_count": collision_scan["interference_count"],
                "interferences": collision_scan["interferences"],
                "collision_detected": True,
            }
            from src.a01_next.mate_check import check_mates
            from src.a01_parametric.solver import solve_spec

            plan = solve_spec()
            mate_bridge = check_mates(
                plan,
                checker=lambda p: check_native_assembly_mates(
                    p,
                    assembly_path=built_800["assembly_path"],
                    active_session=(app, module, lease),
                ),
            )
            if not mate_bridge["mates_solved"]:
                raise RuntimeError(f"a01_next.mate_check 桥接核验失败：{mate_bridge}")
            report["a01_mate_check_bridge"] = mate_bridge
            report["session"] = binding.evidence()
        report["session_after_exit"] = binding.evidence()
        report["status"] = "passed"
        return report

    final_report = run_on_task_sta(_job, timeout=900, task_name="assembly-acceptance-suite")

    (root / "assembly_acceptance_results.json").write_text(
        json.dumps(final_report, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return final_report
