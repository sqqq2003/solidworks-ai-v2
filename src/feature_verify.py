# -*- coding: utf-8 -*-
"""特征级核验与只读特征采集模块（F2）。

补齐孔所在面、贯穿状态、孔距、折弯方向与条数、槽尺寸、配置与特征树、
配合参考及与 geometry_evidence 的组合核验。
所有原生 COM 访问均延迟在 capture_part_features_native 内部，绝不写入/保存模型。
"""
from __future__ import annotations

import math
from typing import Any


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值（不能为布尔或字符串）")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} 必须是有限数值")
    return num


def _vec3(value: Any, label: str) -> tuple[float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise ValueError(f"{label} 必须是长度为 3 的坐标/向量")
    return (
        _finite_number(value[0], f"{label}[0]"),
        _finite_number(value[1], f"{label}[1]"),
        _finite_number(value[2], f"{label}[2]"),
    )


def _normalize_vec3(vec: tuple[float, float, float], label: str) -> tuple[float, float, float]:
    norm = math.sqrt(vec[0] ** 2 + vec[1] ** 2 + vec[2] ** 2)
    if norm < 1e-12:
        raise ValueError(f"{label} 零向量无效")
    return (vec[0] / norm, vec[1] / norm, vec[2] / norm)


def verify_holes_on_faces(
    holes: list[dict[str, Any]],
    expected_faces: dict[str, str | list[float] | tuple[float, ...]] | None = None,
    *,
    normal_tol: float = 1e-3,
) -> dict[str, Any]:
    """核对孔附着面（face_id / 单位法向）与贯穿状态（through_all vs penetrated/板厚）。"""
    tol = _finite_number(normal_tol, "normal_tol")
    if tol < 0:
        raise ValueError("normal_tol 不能为负数")

    issues: list[dict[str, Any]] = []
    face_ok = True
    penetration_ok = True
    by_id: dict[str, dict[str, Any]] = {}

    for idx, hole in enumerate(holes or ()):
        if not isinstance(hole, dict):
            raise ValueError(f"holes[{idx}] 必须是字典")
        hid = str(hole.get("id") or f"hole_{idx}")
        by_id[hid] = hole

        face_id = hole.get("face_id")
        if not isinstance(face_id, str) or not face_id.strip():
            face_ok = False
            issues.append(
                {
                    "hole_id": hid,
                    "kind": "missing_face_id",
                    "reason": f"孔 {hid} 缺少有效的附着面标识 face_id",
                }
            )

        if expected_faces and hid in expected_faces:
            exp = expected_faces[hid]
            if isinstance(exp, str):
                if face_id != exp:
                    face_ok = False
                    issues.append(
                        {
                            "hole_id": hid,
                            "kind": "face_id_mismatch",
                            "expected": exp,
                            "actual": face_id,
                            "reason": f"孔 {hid} 所在面 {face_id!r} 与预期 {exp!r} 不一致",
                        }
                    )
            elif isinstance(exp, (list, tuple)):
                exp_n = _normalize_vec3(_vec3(exp, f"expected_faces[{hid}]"), f"expected_faces[{hid}]")
                raw_norm = hole.get("face_normal")
                if raw_norm is None:
                    face_ok = False
                    issues.append(
                        {
                            "hole_id": hid,
                            "kind": "missing_face_normal",
                            "reason": f"孔 {hid} 缺少面法向 face_normal，无法与预期法向比对",
                        }
                    )
                else:
                    act_n = _normalize_vec3(_vec3(raw_norm, f"hole[{hid}].face_normal"), f"hole[{hid}].face_normal")
                    dot = exp_n[0] * act_n[0] + exp_n[1] * act_n[1] + exp_n[2] * act_n[2]
                    if dot < 1.0 - tol:
                        face_ok = False
                        issues.append(
                            {
                                "hole_id": hid,
                                "kind": "face_normal_mismatch",
                                "dot": round(dot, 6),
                                "expected_normal": list(exp_n),
                                "actual_normal": list(act_n),
                                "reason": f"孔 {hid} 所在面法向点积 {dot:.6f} < {1.0 - tol:.6f}",
                            }
                        )
            else:
                raise ValueError(f"expected_faces[{hid}] 仅支持 face_id 字符串或 3D 法向量")

        through_all = hole.get("through_all")
        if through_all is True:
            if hole.get("penetrated") is not True:
                penetration_ok = False
                issues.append(
                    {
                        "hole_id": hid,
                        "kind": "through_hole_not_penetrated",
                        "reason": f"贯穿孔 {hid} 未完全贯穿目标板体（penetrated != True）",
                    }
                )
            if hole.get("depth_mm") is not None and hole.get("plate_thickness_mm") is not None:
                depth = _finite_number(hole["depth_mm"], f"{hid}.depth_mm")
                thick = _finite_number(hole["plate_thickness_mm"], f"{hid}.plate_thickness_mm")
                if depth + 1e-3 < thick:
                    penetration_ok = False
                    issues.append(
                        {
                            "hole_id": hid,
                            "kind": "insufficient_through_depth",
                            "depth_mm": depth,
                            "plate_thickness_mm": thick,
                            "reason": f"贯穿孔 {hid} 深度({depth}mm)小于板厚({thick}mm)",
                        }
                    )
        elif through_all is False and hole.get("penetrated") is True:
            penetration_ok = False
            issues.append(
                {
                    "hole_id": hid,
                    "kind": "blind_hole_penetrated",
                    "reason": f"盲孔 {hid} 出现意外贯穿（penetrated=True）",
                }
            )

    if expected_faces:
        for exp_hid in sorted(expected_faces):
            if exp_hid not in by_id:
                face_ok = False
                issues.append(
                    {
                        "hole_id": exp_hid,
                        "kind": "missing_expected_hole",
                        "reason": f"预期孔 {exp_hid} 在核验对象中缺失",
                    }
                )

    return {
        "passed": face_ok and penetration_ok,
        "holes_on_correct_face": face_ok,
        "through_all_penetration": penetration_ok,
        "checked_count": len(holes or ()),
        "issues": issues,
    }


def verify_hole_pitches(
    holes: list[dict[str, Any]],
    expected_pitches: list[dict[str, Any]],
    *,
    tol_mm: float = 0.05,
) -> dict[str, Any]:
    """核对指定孔对之间的轴向（x/y/z）或欧氏孔距。"""
    tol = _finite_number(tol_mm, "tol_mm")
    if tol < 0:
        raise ValueError("tol_mm 不能为负数")

    centers: dict[str, tuple[float, float, float]] = {}
    for idx, hole in enumerate(holes or ()):
        if not isinstance(hole, dict) or not hole.get("id"):
            raise ValueError(f"holes[{idx}] 缺少有效 id")
        hid = str(hole["id"])
        raw_center = hole.get("center_mm")
        if raw_center is not None:
            if not isinstance(raw_center, (list, tuple)) or len(raw_center) not in (2, 3):
                raise ValueError(f"孔 {hid} center_mm 必须是 2D 或 3D 坐标")
            coords = tuple(_finite_number(v, f"{hid}.center_mm") for v in raw_center)
            centers[hid] = (coords[0], coords[1], coords[2] if len(coords) == 3 else 0.0)

    results: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    axis_map = {"x": 0, "y": 1, "z": 2}

    for idx, spec in enumerate(expected_pitches or ()):
        if not isinstance(spec, dict):
            raise ValueError(f"expected_pitches[{idx}] 必须是字典")
        ha = str(spec.get("hole_a") or "")
        hb = str(spec.get("hole_b") or "")
        axis = str(spec.get("axis") or "euclidean").lower()
        exp_mm = _finite_number(spec.get("expected_mm"), f"expected_pitches[{idx}].expected_mm")
        if exp_mm < 0:
            raise ValueError("expected_mm 不能为负数")
        if axis not in {"x", "y", "z", "euclidean"}:
            raise ValueError(f"不支持的孔距测量轴向：{axis!r}")

        if ha not in centers or hb not in centers:
            missing = [k for k in (ha, hb) if k not in centers]
            issues.append(
                {
                    "hole_a": ha,
                    "hole_b": hb,
                    "kind": "missing_hole_center",
                    "missing": missing,
                    "reason": f"无法测量孔距 {ha}-{hb}：缺失孔坐标 {missing}",
                }
            )
            results.append(
                {
                    "hole_a": ha,
                    "hole_b": hb,
                    "axis": axis,
                    "expected_mm": exp_mm,
                    "actual_mm": None,
                    "passed": False,
                }
            )
            continue

        ca, cb = centers[ha], centers[hb]
        if axis == "euclidean":
            actual_mm = math.dist(ca, cb)
        else:
            ax_i = axis_map[axis]
            actual_mm = abs(cb[ax_i] - ca[ax_i])

        delta_mm = abs(actual_mm - exp_mm)
        ok = delta_mm <= tol
        results.append(
            {
                "hole_a": ha,
                "hole_b": hb,
                "axis": axis,
                "expected_mm": exp_mm,
                "actual_mm": round(actual_mm, 4),
                "delta_mm": round(delta_mm, 4),
                "passed": ok,
            }
        )
        if not ok:
            issues.append(
                {
                    "hole_a": ha,
                    "hole_b": hb,
                    "axis": axis,
                    "kind": "pitch_out_of_tolerance",
                    "expected_mm": exp_mm,
                    "actual_mm": round(actual_mm, 4),
                    "delta_mm": round(delta_mm, 4),
                    "reason": f"孔距 {ha}↔{hb}({axis}) 实测 {actual_mm:.3f}mm 与预期 {exp_mm:.3f}mm 偏差 {delta_mm:.3f}mm > {tol}mm",
                }
            )

    return {
        "passed": len(issues) == 0,
        "checked_count": len(expected_pitches or ()),
        "results": results,
        "issues": issues,
    }


def _position_matches(before_pos: Any, after_pos: Any, tol_mm: float) -> tuple[bool, float | None]:
    if isinstance(before_pos, (list, tuple)) and isinstance(after_pos, (list, tuple)):
        if len(before_pos) != len(after_pos):
            return False, None
        a = [_finite_number(v, "expected_pos") for v in before_pos]
        b = [_finite_number(v, "actual_pos") for v in after_pos]
        delta = math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))
        return delta <= tol_mm, delta
    a_val = _finite_number(before_pos, "expected_pos")
    b_val = _finite_number(after_pos, "actual_pos")
    delta = abs(a_val - b_val)
    return delta <= tol_mm, delta


def verify_bends(
    before_bends: list[dict[str, Any]],
    after_bends: list[dict[str, Any]],
    expected_changes: dict[str, dict[str, Any]] | None = None,
    *,
    angle_tol_deg: float = 0.1,
    pos_tol_mm: float = 0.05,
    radius_tol_mm: float = 0.05,
) -> dict[str, Any]:
    """核对折弯条数、折弯方向（防意外翻转）及角度/半径/位置是否与预期一致。"""
    a_tol = _finite_number(angle_tol_deg, "angle_tol_deg")
    p_tol = _finite_number(pos_tol_mm, "pos_tol_mm")
    r_tol = _finite_number(radius_tol_mm, "radius_tol_mm")
    if min(a_tol, p_tol, r_tol) < 0:
        raise ValueError("折弯校验容差不能为负数")

    before_map = {str(b["id"]): b for b in (before_bends or ()) if isinstance(b, dict) and b.get("id")}
    after_map = {str(b["id"]): b for b in (after_bends or ()) if isinstance(b, dict) and b.get("id")}
    exp_map = dict(expected_changes or {})

    issues: list[dict[str, Any]] = []
    direction_ok = True
    count_ok = True

    missing_ids = sorted(set(before_map) - set(after_map))
    extra_ids = sorted(set(after_map) - set(before_map))
    if missing_ids or extra_ids or len(before_bends or ()) != len(after_bends or ()):
        count_ok = False
        issues.append(
            {
                "kind": "bend_count_or_id_changed",
                "before_count": len(before_bends or ()),
                "after_count": len(after_bends or ()),
                "missing_ids": missing_ids,
                "extra_ids": extra_ids,
                "reason": f"折弯数量或标识发生变化（丢失={missing_ids}，新增={extra_ids}）",
            }
        )

    for exp_id in sorted(set(exp_map) - set(after_map)):
        count_ok = False
        issues.append(
            {
                "bend_id": exp_id,
                "kind": "expected_bend_missing",
                "reason": f"预期变更的折弯 {exp_id} 在改后特征中不存在",
            }
        )

    for bid in sorted(set(before_map) & set(after_map)):
        bb = before_map[bid]
        ab = after_map[bid]
        chg = exp_map.get(bid, {})

        exp_dir = chg.get("direction", bb.get("direction"))
        act_dir = ab.get("direction")
        if exp_dir is not None and act_dir != exp_dir:
            direction_ok = False
            issues.append(
                {
                    "bend_id": bid,
                    "kind": "bend_direction_flipped",
                    "expected": exp_dir,
                    "actual": act_dir,
                    "reason": f"折弯 {bid} 方向从 {exp_dir!r} 变为 {act_dir!r}，疑似意外反向",
                }
            )

        for field, tol, unit in (
            ("angle_deg", a_tol, "deg"),
            ("radius_mm", r_tol, "mm"),
        ):
            exp_val = chg.get(field, bb.get(field))
            act_val = ab.get(field)
            if exp_val is not None:
                if act_val is None:
                    issues.append(
                        {
                            "bend_id": bid,
                            "kind": f"missing_{field}",
                            "reason": f"折弯 {bid} 缺少改后读回字段 {field}",
                        }
                    )
                else:
                    ev = _finite_number(exp_val, f"{bid}.{field}")
                    av = _finite_number(act_val, f"{bid}.{field}")
                    if abs(av - ev) > tol:
                        issues.append(
                            {
                                "bend_id": bid,
                                "kind": f"{field}_mismatch",
                                "expected": ev,
                                "actual": av,
                                "unit": unit,
                                "reason": f"折弯 {bid} {field} 实测 {av}{unit} 与预期 {ev}{unit} 不符",
                            }
                        )

        exp_pos = chg.get("position_mm", bb.get("position_mm"))
        act_pos = ab.get("position_mm")
        if exp_pos is not None:
            if act_pos is None:
                issues.append(
                    {
                        "bend_id": bid,
                        "kind": "missing_position_mm",
                        "reason": f"折弯 {bid} 缺少改后位置 position_mm",
                    }
                )
            else:
                ok_pos, delta_pos = _position_matches(exp_pos, act_pos, p_tol)
                if not ok_pos:
                    issues.append(
                        {
                            "bend_id": bid,
                            "kind": "bend_position_mismatch",
                            "expected": exp_pos,
                            "actual": act_pos,
                            "delta_mm": delta_pos,
                            "reason": f"折弯 {bid} 位置实测 {act_pos} 与预期 {exp_pos} 偏差超出 {p_tol}mm",
                        }
                    )

    return {
        "passed": len(issues) == 0,
        "bend_direction_preserved": direction_ok,
        "bend_count_preserved": count_ok,
        "checked_count": len(after_map),
        "issues": issues,
    }


def verify_slots(
    slots: list[dict[str, Any]],
    expected_slots: dict[str, dict[str, Any]] | None = None,
    *,
    tol_mm: float = 0.05,
) -> dict[str, Any]:
    """核对槽特征长度、宽度、所在面及贯穿状态。"""
    tol = _finite_number(tol_mm, "tol_mm")
    if tol < 0:
        raise ValueError("tol_mm 不能为负数")

    by_id: dict[str, dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    for idx, slot in enumerate(slots or ()):
        if not isinstance(slot, dict):
            raise ValueError(f"slots[{idx}] 必须是字典")
        sid = str(slot.get("id") or f"slot_{idx}")
        by_id[sid] = slot
        for dim_key in ("length_mm", "width_mm"):
            if slot.get(dim_key) is not None:
                val = _finite_number(slot[dim_key], f"{sid}.{dim_key}")
                if val <= 0:
                    issues.append(
                        {
                            "slot_id": sid,
                            "kind": f"invalid_{dim_key}",
                            "reason": f"槽 {sid} 的 {dim_key}={val} 必须大于 0",
                        }
                    )
        if slot.get("through_all") is True and slot.get("penetrated") is not True:
            issues.append(
                {
                    "slot_id": sid,
                    "kind": "through_slot_not_penetrated",
                    "reason": f"贯穿槽 {sid} 未完全贯穿目标板体",
                }
            )
        if not slot.get("face_id"):
            issues.append(
                {
                    "slot_id": sid,
                    "kind": "missing_face_id",
                    "reason": f"槽 {sid} 缺少所在面 face_id",
                }
            )

    for sid, exp in sorted((expected_slots or {}).items()):
        actual = by_id.get(sid)
        if actual is None:
            issues.append(
                {
                    "slot_id": sid,
                    "kind": "missing_slot",
                    "reason": f"预期槽特征 {sid} 缺失",
                }
            )
            continue
        for dim_key in ("length_mm", "width_mm"):
            if exp.get(dim_key) is not None:
                ev = _finite_number(exp[dim_key], f"expected[{sid}].{dim_key}")
                if actual.get(dim_key) is None:
                    issues.append(
                        {
                            "slot_id": sid,
                            "kind": f"missing_{dim_key}",
                            "reason": f"槽 {sid} 缺少实际尺寸 {dim_key}",
                        }
                    )
                else:
                    av = _finite_number(actual[dim_key], f"{sid}.{dim_key}")
                    if abs(av - ev) > tol:
                        issues.append(
                            {
                                "slot_id": sid,
                                "kind": f"{dim_key}_mismatch",
                                "expected": ev,
                                "actual": av,
                                "reason": f"槽 {sid} {dim_key} 实测 {av}mm 与预期 {ev}mm 不符",
                            }
                        )
        if exp.get("face_id") is not None and actual.get("face_id") != exp.get("face_id"):
            issues.append(
                {
                    "slot_id": sid,
                    "kind": "face_id_mismatch",
                    "expected": exp.get("face_id"),
                    "actual": actual.get("face_id"),
                    "reason": f"槽 {sid} 所在面 {actual.get('face_id')!r} 与预期 {exp.get('face_id')!r} 不一致",
                }
            )
        if exp.get("through_all") is not None and actual.get("through_all") != exp.get("through_all"):
            issues.append(
                {
                    "slot_id": sid,
                    "kind": "through_all_mismatch",
                    "expected": exp.get("through_all"),
                    "actual": actual.get("through_all"),
                    "reason": f"槽 {sid} 贯穿标志与预期不一致",
                }
            )

    return {
        "passed": len(issues) == 0,
        "checked_count": len(slots or ()),
        "issues": issues,
    }


def verify_configuration_and_tree(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    expected_configuration: str | None = None,
    preserve_features: list[str] | None = None,
) -> dict[str, Any]:
    """核对配置名、重建标记、特征树错误码、保留特征完整性及配合参考完整性。"""
    issues: list[dict[str, Any]] = []
    config_ok = True
    tree_ok = True
    mate_refs_ok = True

    before_cfg = before.get("configuration")
    after_cfg = after.get("configuration")
    target_cfg = expected_configuration if expected_configuration is not None else before_cfg
    if not after_cfg or (target_cfg is not None and after_cfg != target_cfg):
        config_ok = False
        issues.append(
            {
                "kind": "configuration_mismatch",
                "expected": target_cfg,
                "actual": after_cfg,
                "reason": f"激活配置 {after_cfg!r} 与预期配置 {target_cfg!r} 不一致",
            }
        )

    if after.get("rebuilt") is not True:
        tree_ok = False
        issues.append(
            {
                "kind": "rebuild_not_verified",
                "actual": after.get("rebuilt"),
                "reason": "改后模型未确认成功重建（rebuilt != True）",
            }
        )

    after_feats = {
        str(f["name"]): f for f in (after.get("features") or ()) if isinstance(f, dict) and f.get("name")
    }
    for fname, feat in after_feats.items():
        code = int(feat.get("error_code") or 0)
        if code != 0:
            tree_ok = False
            issues.append(
                {
                    "kind": "feature_error_code",
                    "feature": fname,
                    "error_code": code,
                    "reason": f"特征 {fname!r} 存在 SolidWorks 错误码 {code}",
                }
            )

    allow_deleted = set(after.get("allow_deleted_features") or ())
    required_features: list[str] = list(preserve_features or ())
    for bf in before.get("features") or ():
        if isinstance(bf, dict) and bf.get("name") and not bf.get("suppressed"):
            bname = str(bf["name"])
            if bname not in allow_deleted and bname not in required_features:
                required_features.append(bname)

    for req_name in required_features:
        af = after_feats.get(req_name)
        if af is None:
            tree_ok = False
            issues.append(
                {
                    "kind": "preserved_feature_missing",
                    "feature": req_name,
                    "reason": f"原有/保留特征 {req_name!r} 在改后特征树中丢失",
                }
            )
        elif af.get("suppressed"):
            tree_ok = False
            issues.append(
                {
                    "kind": "preserved_feature_suppressed",
                    "feature": req_name,
                    "reason": f"原有/保留特征 {req_name!r} 被意外压缩",
                }
            )

    for ref in after.get("mate_references") or ():
        if isinstance(ref, dict) and ref.get("present") is not True:
            mate_refs_ok = False
            issues.append(
                {
                    "kind": "mate_reference_missing",
                    "reference": ref.get("name"),
                    "reason": f"配合参考 {ref.get('name')!r} 在改后零件中丢失",
                }
            )

    return {
        "passed": config_ok and tree_ok and mate_refs_ok,
        "configuration_ok": config_ok,
        "feature_tree_ok": tree_ok,
        "mate_references_ok": mate_refs_ok,
        "issues": issues,
    }


def verify_part_features(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    expectations: dict[str, Any] | None = None,
    geometry_before: dict[str, Any] | None = None,
    geometry_after: dict[str, Any] | None = None,
    geometry_checks: list[dict[str, Any]] | None = None,
    step_id: str = "feature_verify",
) -> dict[str, Any]:
    """综合特征级核验入口；可选组合 geometry_evidence.compare_snapshots 进行包络/体积核验。"""
    exp = dict(expectations or {})

    holes_res = verify_holes_on_faces(
        after.get("holes") or [],
        exp.get("expected_faces"),
        normal_tol=exp.get("normal_tol", 1e-3),
    )
    pitches_res = verify_hole_pitches(
        after.get("holes") or [],
        exp.get("expected_pitches") or [],
        tol_mm=exp.get("pitch_tol_mm", 0.05),
    )
    bends_res = verify_bends(
        before.get("bends") or [],
        after.get("bends") or [],
        exp.get("expected_bend_changes"),
        angle_tol_deg=exp.get("angle_tol_deg", 0.1),
        pos_tol_mm=exp.get("bend_pos_tol_mm", 0.05),
        radius_tol_mm=exp.get("bend_radius_tol_mm", 0.05),
    )
    slots_res = verify_slots(
        after.get("slots") or [],
        exp.get("expected_slots"),
        tol_mm=exp.get("slot_tol_mm", 0.05),
    )
    tree_res = verify_configuration_and_tree(
        before,
        after,
        expected_configuration=exp.get("expected_configuration"),
        preserve_features=exp.get("preserve_features"),
    )

    geometry_comparison = None
    if geometry_before is not None and geometry_after is not None:
        from geometry_evidence import compare_snapshots

        geometry_comparison = compare_snapshots(
            geometry_before,
            geometry_after,
            list(geometry_checks or []),
            step_id=step_id,
        )

    all_issues = (
        list(holes_res["issues"])
        + list(pitches_res["issues"])
        + list(bends_res["issues"])
        + list(slots_res["issues"])
        + list(tree_res["issues"])
    )

    feature_failed = any(
        not res["passed"] for res in (holes_res, pitches_res, bends_res, slots_res, tree_res)
    )
    geom_status = geometry_comparison.get("status") if geometry_comparison else None

    if feature_failed or geom_status == "failed":
        status = "failed"
    elif geom_status == "review_required":
        status = "review_required"
    else:
        status = "verified_pending_engineering"

    feature_check = {
        "holes_on_correct_face": holes_res["holes_on_correct_face"],
        "through_all_penetration": holes_res["through_all_penetration"],
        "hole_pitches_ok": pitches_res["passed"],
        "bend_direction_preserved": bends_res["bend_direction_preserved"],
        "bend_count_preserved": bends_res["bend_count_preserved"],
        "slots_ok": slots_res["passed"],
        "configuration_ok": tree_res["configuration_ok"],
        "feature_tree_ok": tree_res["feature_tree_ok"],
        "mate_references_ok": tree_res["mate_references_ok"],
    }

    return {
        "schema_version": 1,
        "kind": "feature_level_verification",
        "part_id": str(after.get("part_id") or before.get("part_id") or ""),
        "configuration": after.get("configuration"),
        "status": status,
        "feature_check": feature_check,
        "details": {
            "holes": holes_res,
            "hole_pitches": pitches_res,
            "bends": bends_res,
            "slots": slots_res,
            "configuration_and_tree": tree_res,
        },
        "geometry_comparison": geometry_comparison,
        "issues": all_issues,
        "cad_executed": False,
        "production_approved": False,
    }


def _typed_if_com(obj: Any, interface: str) -> Any:
    if obj is not None and hasattr(obj, "_oleobj_"):
        import solidworks_generator as sw

        return sw._as_interface(sw.ensure_solidworks_typelib(), obj, interface)
    return obj


def _read_active_cfg(model: Any) -> str | None:
    from ql5050px.native_machine import read_member

    model2 = _typed_if_com(model, "IModelDoc2")
    mgr = _typed_if_com(read_member(model2, "ConfigurationManager"), "IConfigurationManager")
    if mgr is None:
        return None
    cfg = _typed_if_com(read_member(mgr, "ActiveConfiguration"), "IConfiguration")
    if cfg is None:
        return None
    val = read_member(cfg, "Name")
    return str(val).strip() if val else None


def capture_part_features_native(
    model: Any,
    *,
    part_id: str,
    expected_configuration: str | None = None,
) -> dict[str, Any]:
    """从已打开的 SolidWorks 零件对象只读采集配置、特征树、圆柱孔候选与折弯信息。

    绝不修改、重建保存或关闭客户原件；COM 接口按需延迟读取，支持离线打桩对象测试。
    """
    from feature_modify import _read_feature_error_code
    from ql5050px.native_machine import read_member

    if not isinstance(part_id, str) or not part_id.strip():
        raise ValueError("part_id 必须是非空字符串")

    model2 = _typed_if_com(model, "IModelDoc2")
    active_cfg = _read_active_cfg(model2)
    if expected_configuration is not None and active_cfg != expected_configuration:
        raise RuntimeError(
            f"当前激活配置 {active_cfg!r} 与预期配置 {expected_configuration!r} 不一致"
        )

    features: list[dict[str, Any]] = []
    bends: list[dict[str, Any]] = []
    bend_tokens = ("bend", "fold", "sketchedbend", "edgeflange", "miterflange", "sweptflange")
    seen_keys: set[tuple[str, str]] = set()

    def _collect_feature(raw_feat: Any, *, parent_name: str | None = None) -> Any:
        nonlocal features, bends
        f_obj = _typed_if_com(raw_feat, "IFeature")
        fname = str(read_member(f_obj, "Name") or "")
        ftype = str(read_member(f_obj, "GetTypeName2") or "")
        dedup_key = (fname, ftype)
        if dedup_key in seen_keys:
            return f_obj
        seen_keys.add(dedup_key)

        suppressed = False
        if hasattr(f_obj, "IsSuppressed2"):
            try:
                raw_sup = f_obj.IsSuppressed2(1, None)
                suppressed = bool(raw_sup[0] if isinstance(raw_sup, (tuple, list)) and raw_sup else raw_sup)
            except Exception:
                try:
                    suppressed = bool(read_member(f_obj, "IsSuppressed")) if hasattr(f_obj, "IsSuppressed") else False
                except Exception:
                    suppressed = False
        elif hasattr(f_obj, "IsSuppressed"):
            suppressed = bool(read_member(f_obj, "IsSuppressed"))

        code = _read_feature_error_code(f_obj)

        dims: dict[str, float] = {}
        dim_units: dict[str, str] = {}
        disp = read_member(f_obj, "GetFirstDisplayDimension") if hasattr(f_obj, "GetFirstDisplayDimension") else None
        d_steps = 0
        while disp is not None and d_steps < 128:
            d_steps += 1
            disp = _typed_if_com(disp, "IDisplayDimension")
            try:
                raw_dim = disp.GetDimension2(0) if hasattr(disp, "GetDimension2") else None
                dim_obj = _typed_if_com(raw_dim, "IDimension")
                if dim_obj is not None:
                    full_name = str(read_member(dim_obj, "FullName") or "")
                    dim_type = int(read_member(dim_obj, "GetType"))
                    sys_val = float(read_member(dim_obj, "SystemValue"))
                    if math.isfinite(sys_val):
                        key = "@".join(full_name.split("@")[:2]) if "@" in full_name else full_name
                        if dim_type == 0:
                            dims[key] = round(sys_val * 1000.0, 6)
                            dim_units[key] = "mm"
                        elif dim_type == 1:
                            dims[key] = round(math.degrees(sys_val), 6)
                            dim_units[key] = "deg"
                        else:
                            dims[key] = round(sys_val, 6)
                            dim_units[key] = "raw"
            except Exception:
                pass
            try:
                disp = f_obj.GetNextDisplayDimension(disp)
            except TypeError:
                disp = read_member(f_obj, "GetNextDisplayDimension")
            except Exception:
                disp = None

        row: dict[str, Any] = {
            "name": fname,
            "type": ftype,
            "suppressed": suppressed,
            "error_code": code,
            "dimensions": dims,
            "dimension_units": dim_units,
        }
        if parent_name:
            row["parent_feature"] = parent_name
        features.append(row)

        ft_low = ftype.casefold()
        if "folder" not in ft_low and any(tok in ft_low for tok in bend_tokens):
            bends.append(
                {
                    "id": fname,
                    "type": ftype,
                    "suppressed": suppressed,
                    "error_code": code,
                }
            )
        return f_obj

    feat = read_member(model2, "FirstFeature")
    steps = 0
    while feat is not None and steps < 1024:
        steps += 1
        feat_typed = _collect_feature(feat)
        parent_nm = str(read_member(feat_typed, "Name") or "")
        if hasattr(feat_typed, "GetFirstSubFeature"):
            try:
                sub = read_member(feat_typed, "GetFirstSubFeature")
                sub_steps = 0
                while sub is not None and sub_steps < 128:
                    sub_steps += 1
                    sub_typed = _collect_feature(sub, parent_name=parent_nm)
                    sub = read_member(sub_typed, "GetNextSubFeature")
            except Exception:
                pass
        feat = read_member(feat_typed, "GetNextFeature")

    holes: list[dict[str, Any]] = []
    part_obj = model2
    if hasattr(model, "_oleobj_"):
        doc_type = 1
        try:
            doc_type = int(read_member(model2, "GetType") or 0)
        except Exception:
            doc_type = 0
        part_obj = _typed_if_com(model, "IPartDoc") if doc_type == 1 else None
    if part_obj is not None and hasattr(part_obj, "GetBodies2"):
        bodies = part_obj.GetBodies2(0, False) or ()
        for b_idx, raw_body in enumerate(bodies):
            body = _typed_if_com(raw_body, "IBody2")
            faces = read_member(body, "GetFaces") or ()
            for f_idx, raw_face in enumerate(faces):
                face = _typed_if_com(raw_face, "IFace2")
                surf = _typed_if_com(read_member(face, "GetSurface"), "ISurface")
                if surf is None or not bool(read_member(surf, "IsCylinder")):
                    continue
                params = list(read_member(surf, "CylinderParams") or ())
                if len(params) >= 7:
                    origin_mm = [round(float(params[i]) * 1000.0, 4) for i in range(3)]
                    axis_dir = [round(float(params[i]), 6) for i in range(3, 6)]
                    radius_mm = round(abs(float(params[6])) * 1000.0, 4)
                    holes.append(
                        {
                            "id": f"cyl_b{b_idx}_f{f_idx}",
                            "face_id": f"body{b_idx}_face{f_idx}",
                            "center_mm": origin_mm,
                            "axis_direction": axis_dir,
                            "radius_mm": radius_mm,
                            "diameter_mm": round(radius_mm * 2.0, 4),
                        }
                    )

    return {
        "schema_version": 1,
        "part_id": part_id.strip(),
        "configuration": active_cfg,
        "rebuilt": not any(int(f.get("error_code") or 0) != 0 for f in features),
        "features": features,
        "holes": holes,
        "bends": bends,
        "slots": [],
        "capture_mode": "readonly_native",
        "cad_executed": False,
        "production_approved": False,
    }


def format_verification_report(report: dict[str, Any]) -> str:
    """将特征级核验报告格式化为中文文本。"""
    fc = report.get("feature_check", {})
    labels = [
        ("holes_on_correct_face", "孔位于正确附着面"),
        ("through_all_penetration", "孔贯穿状态正常"),
        ("hole_pitches_ok", "孔距在公差内"),
        ("bend_direction_preserved", "折弯方向保持"),
        ("bend_count_preserved", "折弯数量一致"),
        ("slots_ok", "槽特征尺寸与贯穿正常"),
        ("configuration_ok", "激活配置一致"),
        ("feature_tree_ok", "特征树无错误且保留完整"),
        ("mate_references_ok", "配合参考实体完整"),
    ]
    lines = [
        "═" * 52,
        f"  特征级核验报告 — {report.get('part_id', '')} ({report.get('configuration', '')})",
        "═" * 52,
        f"总体结论：{report.get('status', '')}",
        "",
        "── 核验项明细 ──",
    ]
    for key, text in labels:
        mark = "✓" if fc.get(key) else "✗"
        lines.append(f"  {mark} {text}")

    if report.get("issues"):
        lines.append("")
        lines.append("── 发现问题 ──")
        for issue in report["issues"]:
            lines.append(f"  • {issue.get('reason', issue)}")

    if report.get("geometry_comparison"):
        lines.append("")
        lines.append(f"包络/体积组合比对状态：{report['geometry_comparison'].get('status')}")

    lines.extend(
        [
            "",
            f"CAD 已执行：{report.get('cad_executed', False)}",
            f"投产批准：{report.get('production_approved', False)}",
            "═" * 52,
        ]
    )
    return "\n".join(lines)
