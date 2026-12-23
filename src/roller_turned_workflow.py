# -*- coding: utf-8 -*-
"""滚筒与车件定长参数改型工作流：DXF 识别、锁死配合接口预览、实机生成与重开核验。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, is_dataclass, replace
import hashlib
import json
import math
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def file_hash(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def code_hash() -> str:
    files = (
        "src/roller_turned_workflow.py",
        "src/roller_drawing.py",
        "src/roller_spec.py",
        "src/turned_part.py",
        "src/turned_generate.py",
        "src/turned_features.py",
        "src/solidworks_generator.py",
        "src/part_verification.py",
        "work/roller_turned_parametric.py",
    )
    return digest({name: file_hash(ROOT / name) for name in files})


def _finite_pos(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} 必须是有限数值")
    val = float(value)
    if val <= 0.0:
        raise ValueError(f"{name} 必须大于 0")
    return val


def load_roller_from_dxf(source_path: str | Path, variant_index: int = 0) -> dict[str, Any]:
    """只读提取 DXF 滚筒规格与锁死的轴端/链轮/外径接口约束（支持图纸空间布局如 SW_Model_1）。"""
    path = Path(source_path).expanduser().resolve(strict=True)
    if path.suffix.casefold() != ".dxf":
        raise ValueError("滚筒改型请选择已转换的 DXF 图纸（仅只读读取，不改原图）")
    from cad_analyzer import analyze_dxf
    from roller_spec import spec_from_variant
    from solidworks_generator import _journal_radius, compute_roller_layout

    analysis = analyze_dxf(path)
    variants = list(getattr(analysis, "roller_variants", ()) or ())
    if not variants:
        raise ValueError("图纸中未识别到滚筒候选规格")
    if type(variant_index) is not int or not (0 <= variant_index < len(variants)):
        raise ValueError(f"滚筒变体索引超出范围（0..{len(variants) - 1}）：{variant_index}")
    variant = variants[variant_index]
    spec = spec_from_variant(variant)
    layout = compute_roller_layout(spec)
    stickout = (float(spec.overall_length_mm) - float(layout.barrel_length_mm)) / 2.0
    min_len = round(2.0 * stickout + max(2.0 * float(spec.wall_thickness_mm) + 5.0, 20.0), 4)
    return {
        "part_kind": "roller",
        "variant_index": variant_index,
        "variant_count": len(variants),
        "label": f"{spec.roller_type} Φ{spec.outer_diameter_mm:g}×L{spec.overall_length_mm:g}",
        "baseline_length_mm": round(float(spec.overall_length_mm), 4),
        "min_length_mm": min_len,
        "locked_interfaces": {
            "roller_type": spec.roller_type,
            "outer_diameter_mm": round(float(spec.outer_diameter_mm), 4),
            "wall_thickness_mm": round(float(spec.wall_thickness_mm), 4),
            "shaft_diameter_mm": round(float(spec.shaft_diameter_mm), 4),
            "shaft_projection_mm": round(float(spec.shaft_projection_mm), 4),
            "shaft_exposed_mm": float(spec.shaft_exposed_mm) if spec.shaft_exposed_mm is not None else None,
            "sprocket_teeth": spec.sprocket_teeth,
            "chain_pitch_mm": float(spec.chain_pitch_mm) if spec.chain_pitch_mm is not None else None,
            "shaft_thread_designation": spec.shaft_thread_designation,
            "shaft_step_diameter_mm": float(spec.shaft_step_diameter_mm) if spec.shaft_step_diameter_mm is not None else None,
        },
        "baseline_metadata": {
            "inferred_fields": sorted(str(f) for f in (getattr(variant, "inferred_fields", ()) or ())),
            "drawing_quantity": int(getattr(variant, "quantity", 1) or 1),
            "note": str(getattr(variant, "note", "") or ""),
            "drawing_units": getattr(analysis, "units_name", None),
            "layout_name": getattr(analysis, "layout_name", None),
            "modeled_journal_diameter_mm": round(2.0 * float(_journal_radius(spec)), 4),
        },
        "_spec": spec,
        "_layout": layout,
        "_stickout": round(stickout, 4),
    }


def _identify_turned_stretch_segment(plan: Any) -> dict[str, Any]:
    pts = list(plan.profile)
    if len(pts) < 4:
        raise ValueError("车件轮廓顶点过少，不能参数化改长")
    xs = [float(p[0]) for p in pts]
    a_min, a_max = min(xs), max(xs)
    candidates: list[dict[str, float]] = []
    for p0, p1 in zip(pts, pts[1:] + pts[:1]):
        x0, r0 = float(p0[0]), float(p0[1])
        x1, r1 = float(p1[0]), float(p1[1])
        if r0 > 1e-4 and r1 > 1e-4 and math.isclose(r0, r1, abs_tol=1e-3):
            span = abs(x1 - x0)
            if span >= 10.0:
                lo, hi = min(x0, x1), max(x0, x1)
                candidates.append(
                    {
                        "a0": round(lo, 6),
                        "a1": round(hi, 6),
                        "span_mm": round(span, 6),
                        "radius_mm": round((r0 + r1) / 2.0, 6),
                    }
                )
    if not candidates:
        raise ValueError("该车件未检测到 >= 10 mm 的等径直轴段，拒绝自动改长")
    seg = max(candidates, key=lambda item: (item["span_mm"], item["radius_mm"]))
    split_coord = round((seg["a0"] + seg["a1"]) / 2.0, 6)
    return {
        "a_min": round(a_min, 6),
        "a_max": round(a_max, 6),
        "span_mm": seg["span_mm"],
        "segment_radius_mm": seg["radius_mm"],
        "segment_start_mm": seg["a0"],
        "segment_end_mm": seg["a1"],
        "split_coord_mm": split_coord,
        "split_local_mm": round(split_coord - a_min, 6),
        "left_locked_mm": round(seg["a0"] - a_min, 6),
        "right_locked_mm": round(a_max - seg["a1"], 6),
    }


def resize_turned_plan(plan: Any, target_length_mm: float) -> Any:
    """保持轴肩、轴径与端面特征不变，仅拉伸最长等径主轴段到目标总长。"""
    target_len = _finite_pos(target_length_mm, "target_length_mm")
    seg = _identify_turned_stretch_segment(plan)
    orig_len = float(plan.length_mm)
    delta = target_len - orig_len
    if seg["span_mm"] + delta < 10.0:
        min_len = round(orig_len - (seg["span_mm"] - 10.0), 4)
        raise ValueError(f"目标总长 {target_len:g} mm 过短：至少须保留 >= 10 mm 等径主轴段（最小总长 {min_len:g} mm）")

    split_coord = seg["split_coord_mm"]
    split_local = seg["split_local_mm"]
    new_profile = tuple(
        (round(float(ax) + delta, 6) if float(ax) >= split_coord - 1e-6 else float(ax), float(rad))
        for ax, rad in plan.profile
    )

    def _shift_interval(item: Any, kind_name: str) -> Any:
        start = float(item.start_mm)
        end = start + float(item.length_mm)
        if start < split_local - 1e-6 and end > split_local + 1e-6:
            raise ValueError(f"{kind_name}特征跨越拉伸段中点（[{start:g}, {end:g}] mm），不能自动单轴拉长")
        if start >= split_local - 1e-6:
            return replace(item, start_mm=round(start + delta, 6))
        return item

    new_keyways = tuple(_shift_interval(kw, "键槽") for kw in getattr(plan, "keyways", ()))
    new_end_turns = tuple(_shift_interval(et, "端部车削") for et in getattr(plan, "end_turns", ()))
    new_bores = tuple(_shift_interval(br, "内孔台阶") for br in getattr(plan, "bores", ()))

    new_threads = []
    for th in getattr(plan, "threads", ()):
        if getattr(plan, "axis", "horizontal") == "horizontal" and getattr(th, "x", None) is not None and float(th.x) >= split_coord - 1e-6:
            new_threads.append(replace(th, x=round(float(th.x) + delta, 6)))
        elif getattr(plan, "axis", "horizontal") == "vertical" and getattr(th, "y", None) is not None and float(th.y) >= split_coord - 1e-6:
            new_threads.append(replace(th, y=round(float(th.y) + delta, 6)))
        else:
            new_threads.append(th)

    new_holes = []
    for hl in getattr(plan, "holes", ()):
        if getattr(plan, "axis", "horizontal") == "horizontal" and getattr(hl, "x", None) is not None and float(hl.x) >= split_coord - 1e-6:
            new_holes.append(replace(hl, x=round(float(hl.x) + delta, 6)))
        elif getattr(plan, "axis", "horizontal") == "vertical" and getattr(hl, "y", None) is not None and float(hl.y) >= split_coord - 1e-6:
            new_holes.append(replace(hl, y=round(float(hl.y) + delta, 6)))
        else:
            new_holes.append(hl)

    bx0, by0, bx1, by1 = getattr(plan, "bounds", (0.0, 0.0, 0.0, 0.0))
    if getattr(plan, "axis", "horizontal") == "horizontal":
        new_bounds = (bx0, by0, round(bx1 + delta, 6), by1)
    else:
        new_bounds = (bx0, by0, bx1, round(by1 + delta, 6))

    return replace(
        plan,
        profile=new_profile,
        bounds=new_bounds,
        keyways=new_keyways,
        end_turns=new_end_turns,
        bores=new_bores,
        threads=tuple(new_threads),
        holes=tuple(new_holes),
    )


def load_turned_from_dxf(source_path: str | Path, variant_index: int = 0) -> dict[str, Any]:
    """只读提取 DXF 车件旋转轮廓，定位可调等径主轴段并锁定肩径接口。"""
    path = Path(source_path).expanduser().resolve(strict=True)
    if path.suffix.casefold() != ".dxf":
        raise ValueError("车件改型请选择已转换的 DXF 图纸（仅只读读取，不改原图）")
    from cad_analyzer import analyze_dxf
    from turned_part import discover_turned_parts

    analysis = analyze_dxf(path)
    plans = discover_turned_parts(analysis)
    if not plans:
        raise ValueError("图纸中未识别到车件候选轮廓")
    if type(variant_index) is not int or not (0 <= variant_index < len(plans)):
        raise ValueError(f"车件变体索引超出范围（0..{len(plans) - 1}）：{variant_index}")
    plan = plans[variant_index]
    seg = _identify_turned_stretch_segment(plan)
    orig_len = float(plan.length_mm)
    min_len = round(orig_len - (seg["span_mm"] - 10.0), 4)
    step_diameters = sorted({round(2.0 * float(rad), 4) for _, rad in plan.profile if float(rad) > 1e-4}, reverse=True)
    return {
        "part_kind": "turned",
        "variant_index": variant_index,
        "variant_count": len(plans),
        "label": f"{plan.label} Φ{2.0 * float(plan.max_radius_mm):g}×L{orig_len:g}",
        "baseline_length_mm": round(orig_len, 4),
        "min_length_mm": min_len,
        "stretch_segment": seg,
        "locked_interfaces": {
            "max_diameter_mm": round(2.0 * float(plan.max_radius_mm), 4),
            "step_diameters_mm": step_diameters,
            "stock": str(plan.stock),
            "stock_size_mm": [round(float(x), 4) for x in getattr(plan, "stock_size_mm", ())],
            "thread_designations": [str(t.designation) for t in getattr(plan, "threads", ())],
            "hole_count": len(getattr(plan, "holes", ())),
            "keyway_count": len(getattr(plan, "keyways", ())),
            "chamfer_mm": float(getattr(plan, "chamfer_mm", 0.0) or 0.0),
        },
        "_plan": plan,
    }


def prepare_roller_turned_request(
    *,
    part_kind: str,
    source_path: str | Path,
    target_length_mm: float,
    variant_index: int = 0,
    configuration_name: str | None = None,
    quantity: int = 1,
) -> dict[str, Any]:
    """生成带来源 SHA256 与代码 SHA256 绑定的滚筒/车件改长预览请求（绝不触发 CAD 写入）。"""
    if part_kind not in {"roller", "turned"}:
        raise ValueError(f"不支持的零件大类：{part_kind!r}（仅支持 roller / turned）")
    if type(variant_index) is not int or variant_index < 0:
        raise ValueError("variant_index 必须为非负整数")
    if type(quantity) is not int or not (1 <= quantity <= 9999):
        raise ValueError("计划数量须为 1–9999 的整数")
    if configuration_name is not None:
        if not isinstance(configuration_name, str) or not configuration_name.strip():
            raise ValueError("配置名称不能为空")
        cfg = configuration_name.strip()
    else:
        cfg = None
    target_len = _finite_pos(target_length_mm, "target_length_mm")
    path = Path(source_path).expanduser().resolve(strict=True)
    info = load_roller_from_dxf(path, variant_index) if part_kind == "roller" else load_turned_from_dxf(path, variant_index)
    if target_len < float(info["min_length_mm"]):
        raise ValueError(
            f"目标总长 {target_len:g} mm 小于结构最小安全总长 {info['min_length_mm']:g} mm，已拒绝。"
        )
    data: dict[str, Any] = {
        "schema_version": 1,
        "part_kind": part_kind,
        "source": str(path),
        "source_sha256": file_hash(path),
        "variant_index": variant_index,
        "label": info["label"],
        "baseline_length_mm": info["baseline_length_mm"],
        "target_length_mm": round(target_len, 4),
        "delta_mm": round(target_len - float(info["baseline_length_mm"]), 4),
        "configuration_name": cfg,
        "quantity": quantity,
        "locked_interfaces": info["locked_interfaces"],
    }
    if part_kind == "roller":
        stickout = float(info["_stickout"])
        data["barrel_layout"] = {
            "barrel_length_before_mm": round(float(info["baseline_length_mm"]) - 2.0 * stickout, 4),
            "barrel_length_after_mm": round(target_len - 2.0 * stickout, 4),
            "shaft_stickout_each_end_mm": stickout,
        }
        if info.get("baseline_metadata"):
            data["drawing_metadata"] = dict(info["baseline_metadata"])
    else:
        resized_plan = resize_turned_plan(info["_plan"], target_len)
        data["stretch_segment"] = {
            **info["stretch_segment"],
            "resized_length_mm": round(float(resized_plan.length_mm), 4),
        }
    data["code_sha256"] = code_hash()
    data["production_approved"] = False
    data["request_sha256"] = digest(data)
    return data


def _merge_axial_cylinders(faces: list[dict[str, Any]], gap_tol: float = 0.25) -> list[dict[str, Any]]:
    """合并同一轴向区间因缝合切分成半圆弧的同轴圆柱面。"""
    if not faces:
        return []
    ordered = sorted(faces, key=lambda f: (f["span_min_mm"], f["span_max_mm"]))
    merged: list[dict[str, Any]] = []
    for item in ordered:
        matched_slot = None
        for slot in merged:
            if (
                abs(item["span_min_mm"] - slot["span_min_mm"]) <= gap_tol
                and abs(item["span_max_mm"] - slot["span_max_mm"]) <= gap_tol
                and abs(item["diameter_mm"] - slot["diameter_mm"]) <= 0.2
            ):
                matched_slot = slot
                break
        if matched_slot is None:
            merged.append(
                {
                    "span_min_mm": float(item["span_min_mm"]),
                    "span_max_mm": float(item["span_max_mm"]),
                    "axial_span_mm": float(item["span_max_mm"] - item["span_min_mm"]),
                    "axial_mid_mm": 0.5 * float(item["span_min_mm"] + item["span_max_mm"]),
                    "diameters": [float(item["diameter_mm"])],
                    "diameter_mm": float(item["diameter_mm"]),
                    "face_count": 1,
                }
            )
        else:
            matched_slot["span_min_mm"] = min(matched_slot["span_min_mm"], float(item["span_min_mm"]))
            matched_slot["span_max_mm"] = max(matched_slot["span_max_mm"], float(item["span_max_mm"]))
            matched_slot["axial_span_mm"] = matched_slot["span_max_mm"] - matched_slot["span_min_mm"]
            matched_slot["axial_mid_mm"] = 0.5 * (matched_slot["span_min_mm"] + matched_slot["span_max_mm"])
            matched_slot["diameters"].append(float(item["diameter_mm"]))
            matched_slot["face_count"] += 1
            matched_slot["diameter_mm"] = sum(matched_slot["diameters"]) / len(matched_slot["diameters"])
    return merged


def _cluster_sprocket_rows(tip_faces: list[dict[str, Any]], gap_tol: float = 1.5) -> list[list[dict[str, Any]]]:
    if not tip_faces:
        return []
    ordered = sorted(tip_faces, key=lambda f: f["axial_mid_mm"])
    rows: list[list[dict[str, Any]]] = [[ordered[0]]]
    for face in ordered[1:]:
        row_mid = sum(f["axial_mid_mm"] for f in rows[-1]) / len(rows[-1])
        if abs(face["axial_mid_mm"] - row_mid) <= gap_tol:
            rows[-1].append(face)
        else:
            rows.append([face])
    return rows


def analyze_roller_brep_faces(
    faces_data: list[dict[str, Any]],
    bounds_mm: list[float] | tuple[float, ...],
    target_spec: Any,
    *,
    baseline_spec: Any = None,
    order_quantity: int | None = None,
    drawing_quantity: int | None = None,
    drawing_note: str | None = None,
) -> dict[str, Any]:
    """根据重开实体 B-Rep 圆柱面与轴向平面读回滚筒几何尺寸与固定接口，并严格隔离参数记录字段。"""
    from solidworks_generator import (
        DEFAULT_CHAIN_PITCH_MM,
        SHAFT_IDLE_EXPOSED_REF_MM,
        SHAFT_THREAD_SPECS_MM,
        _journal_radius,
        _pitch_scale,
        compute_roller_layout,
        unpowered_end_layout,
    )

    if len(bounds_mm) != 6 or any(not math.isfinite(float(v)) for v in bounds_mm):
        raise ValueError("无效的滚筒三维包围盒")
    b = [float(v) for v in bounds_mm]
    spans = [b[i + 3] - b[i] for i in range(3)]
    axis_idx = max(range(3), key=lambda i: spans[i])
    t0, t1 = (i for i in range(3) if i != axis_idx)
    c0 = 0.5 * (b[t0] + b[t0 + 3])
    c1 = 0.5 * (b[t1] + b[t1 + 3])
    axial_min = b[axis_idx]
    axial_max = b[axis_idx + 3]
    measured_overall_len = round(axial_max - axial_min, 4)

    coaxial_raw: list[dict[str, Any]] = []
    axial_planes: list[dict[str, Any]] = []
    for raw in faces_data:
        kind = raw.get("kind")
        fbox = [float(v) for v in (raw.get("box_mm") or ())]
        if len(fbox) != 6:
            continue
        if kind == "cylinder":
            ax = [float(v) for v in raw["axis"]]
            ax_norm = math.sqrt(sum(v * v for v in ax)) or 1.0
            ax = [v / ax_norm for v in ax]
            if abs(ax[axis_idx]) < 0.995:
                continue
            orig = [float(v) for v in raw["origin_mm"]]
            radial_offset = math.hypot(orig[t0] - c0, orig[t1] - c1)
            if radial_offset > 0.5:
                continue
            s_min, s_max = fbox[axis_idx], fbox[axis_idx + 3]
            coaxial_raw.append(
                {
                    "diameter_mm": round(2.0 * abs(float(raw["radius_mm"])), 4),
                    "span_min_mm": s_min,
                    "span_max_mm": s_max,
                    "axial_span_mm": max(0.0, s_max - s_min),
                    "axial_mid_mm": 0.5 * (s_min + s_max),
                }
            )
        elif kind == "plane":
            norm = [float(v) for v in raw["normal"]]
            n_len = math.sqrt(sum(v * v for v in norm)) or 1.0
            norm = [v / n_len for v in norm]
            if abs(norm[axis_idx]) < 0.995:
                continue
            pos = float(raw["origin_mm"][axis_idx])
            r_ext = max(
                abs(fbox[t0] - c0),
                abs(fbox[t0 + 3] - c0),
                abs(fbox[t1] - c1),
                abs(fbox[t1 + 3] - c1),
            )
            axial_planes.append({"coord_mm": round(pos, 4), "max_radius_mm": round(r_ext, 4)})

    coaxial = _merge_axial_cylinders(coaxial_raw)
    target_layout = compute_roller_layout(target_spec)
    base_layout = compute_roller_layout(baseline_spec) if baseline_spec is not None else None
    is_powered = target_spec.roller_type == "动力滚筒"
    pitch = float(target_spec.chain_pitch_mm or DEFAULT_CHAIN_PITCH_MM)
    expected_journal_d = round(2.0 * float(_journal_radius(target_spec)), 4)
    base_journal_d = (
        round(2.0 * float(_journal_radius(baseline_spec)), 4) if baseline_spec is not None else expected_journal_d
    )
    expected_od = float(target_spec.outer_diameter_mm)
    expected_id = round(expected_od - 2.0 * float(target_spec.wall_thickness_mm), 4)
    thread_key = str(target_spec.shaft_thread_designation or "").strip().upper()
    expected_tap_d = float(SHAFT_THREAD_SPECS_MM[thread_key])

    # 1. Outer barrel & inner cavity
    barrel_cands = [c for c in coaxial if abs(c["diameter_mm"] - expected_od) <= 1.2 and c["axial_span_mm"] >= 10.0]
    barrel = max(barrel_cands, key=lambda c: c["axial_span_mm"]) if barrel_cands else None
    measured_od = round(barrel["diameter_mm"], 4) if barrel else None
    measured_tube_span = round(barrel["axial_span_mm"], 4) if barrel else None

    cavity_cands = [c for c in coaxial if abs(c["diameter_mm"] - expected_id) <= 1.5 and c["axial_span_mm"] >= 10.0]
    cavity = max(cavity_cands, key=lambda c: c["axial_span_mm"]) if cavity_cands else None
    measured_id = round(cavity["diameter_mm"], 4) if cavity else None
    measured_wall = (
        round((measured_od - measured_id) / 2.0, 4)
        if measured_od is not None and measured_id is not None
        else None
    )

    # 2. Identify drive vs idle side
    sprocket_tip_faces: list[dict[str, Any]] = []
    sprocket_rows: list[list[dict[str, Any]]] = []
    hub_faces: list[dict[str, Any]] = []
    drive_sign = 1.0
    if is_powered and target_layout.sprocket_outer_diameter_mm is not None:
        exp_spr_od = float(target_layout.sprocket_outer_diameter_mm)
        sprocket_tip_faces = [c for c in coaxial_raw if abs(c["diameter_mm"] - exp_spr_od) <= 1.5]
        sprocket_rows = _cluster_sprocket_rows(sprocket_tip_faces)
        if target_layout.hub_diameter_mm is not None:
            hub_faces = [c for c in coaxial if abs(c["diameter_mm"] - float(target_layout.hub_diameter_mm)) <= 1.5]
        anchor_faces = sprocket_tip_faces or hub_faces
        if anchor_faces:
            anchor_mid = sum(f["axial_mid_mm"] for f in anchor_faces) / len(anchor_faces)
            drive_sign = 1.0 if abs(axial_max - anchor_mid) <= abs(anchor_mid - axial_min) else -1.0

    idle_tip = axial_min if drive_sign > 0 else axial_max
    drive_tip = axial_max if drive_sign > 0 else axial_min

    # 3. End shaft journals & end tap bores
    journal_cands = [c for c in coaxial if abs(c["diameter_mm"] - expected_journal_d) <= 1.5]

    def _pick_tip_cyl(cands: list[dict[str, Any]], tip_coord: float, tol: float = 0.5) -> dict[str, Any] | None:
        hits = [
            c
            for c in cands
            if min(abs(c["span_min_mm"] - tip_coord), abs(c["span_max_mm"] - tip_coord)) <= tol
        ]
        if not hits:
            return None
        return max(hits, key=lambda c: c["axial_span_mm"])

    idle_journal = _pick_tip_cyl(journal_cands, idle_tip, tol=0.5)
    drive_journal = _pick_tip_cyl(journal_cands, drive_tip, tol=0.5)

    tap_cands = [c for c in coaxial if abs(c["diameter_mm"] - expected_tap_d) <= 1.2]
    idle_bore = _pick_tip_cyl(tap_cands, idle_tip, tol=2.0)
    drive_bore = _pick_tip_cyl(tap_cands, drive_tip, tol=2.0)
    bore_diams = [round(b_c["diameter_mm"], 4) for b_c in (idle_bore, drive_bore) if b_c is not None]
    measured_bore_d = round(sum(bore_diams) / len(bore_diams), 4) if bore_diams else None

    # 4. Barrel boundaries & shaft projections
    if is_powered:
        expected_exposed = round(
            min(
                max(
                    float(
                        target_spec.shaft_exposed_mm
                        if target_spec.shaft_exposed_mm is not None
                        else SHAFT_IDLE_EXPOSED_REF_MM
                    ),
                    2.0,
                ),
                max(2.0, float(target_spec.shaft_projection_mm) - 1.0),
            ),
            4,
        )
        base_exposed = (
            round(
                min(
                    max(
                        float(
                            baseline_spec.shaft_exposed_mm
                            if baseline_spec.shaft_exposed_mm is not None
                            else SHAFT_IDLE_EXPOSED_REF_MM
                        ),
                        2.0,
                    ),
                    max(2.0, float(baseline_spec.shaft_projection_mm) - 1.0),
                ),
                4,
            )
            if baseline_spec is not None
            else expected_exposed
        )
        measured_exposed = round(idle_journal["axial_span_mm"], 4) if idle_journal else None
        measured_drive_proj = round(drive_journal["axial_span_mm"], 4) if drive_journal else None
        if barrel is not None and target_layout.tube_min_mm is not None:
            idle_fillet_offset = float(target_layout.tube_min_mm) - float(target_layout.body_min_mm)
            barrel_idle_edge = barrel["span_min_mm"] if drive_sign > 0 else barrel["span_max_mm"]
            body_idle_coord = barrel_idle_edge - drive_sign * idle_fillet_offset
            measured_idle_proj = round(abs(body_idle_coord - idle_tip), 4)
        else:
            body_idle_coord = None
            measured_idle_proj = None
        if drive_journal is not None:
            body_drive_coord = drive_journal["span_min_mm"] if drive_sign > 0 else drive_journal["span_max_mm"]
        else:
            body_drive_coord = None
        measured_barrel_len = (
            round(abs(body_drive_coord - body_idle_coord), 4)
            if body_drive_coord is not None and body_idle_coord is not None
            else None
        )
        expected_step_d = None
        measured_step_d = None
    else:
        exposed_u, _, step_r_u, _ = unpowered_end_layout(target_spec)
        expected_exposed = round(exposed_u, 4)
        base_exposed = round(unpowered_end_layout(baseline_spec)[0], 4) if baseline_spec is not None else expected_exposed
        measured_exposed = round(idle_journal["axial_span_mm"], 4) if idle_journal else None
        expected_step_d = round(2.0 * step_r_u, 4)
        step_cands = [c for c in coaxial if abs(c["diameter_mm"] - expected_step_d) <= 1.5]
        left_step = _pick_tip_cyl(step_cands, idle_tip + drive_sign * expected_exposed, tol=1.0)
        right_step = _pick_tip_cyl(step_cands, drive_tip - drive_sign * expected_exposed, tol=1.0)
        step_diams = [s["diameter_mm"] for s in (left_step, right_step) if s is not None]
        measured_step_d = round(sum(step_diams) / len(step_diams), 4) if step_diams else None
        body_idle_coord = (
            (left_step["span_max_mm"] if drive_sign > 0 else left_step["span_min_mm"])
            if left_step is not None
            else None
        )
        body_drive_coord = (
            (right_step["span_min_mm"] if drive_sign > 0 else right_step["span_max_mm"])
            if right_step is not None
            else None
        )
        measured_idle_proj = (
            round(abs(body_idle_coord - idle_tip), 4) if body_idle_coord is not None else None
        )
        measured_drive_proj = (
            round(abs(drive_tip - body_drive_coord), 4) if body_drive_coord is not None else None
        )
        measured_barrel_len = (
            round(abs(body_drive_coord - body_idle_coord), 4)
            if body_drive_coord is not None and body_idle_coord is not None
            else None
        )

    def _entry(
        field: str,
        label: str,
        baseline: Any,
        target: Any,
        measured: Any,
        *,
        tol: float | None,
        unit: str,
        matched: bool,
        note: str = "",
    ) -> dict[str, Any]:
        delta = None
        if isinstance(target, (int, float)) and isinstance(measured, (int, float)):
            delta = round(float(measured) - float(target), 4)
        return {
            "field": field,
            "label": label,
            "baseline": baseline,
            "target": target,
            "measured": measured,
            "delta_from_target": delta,
            "tolerance": tol,
            "unit": unit,
            "matched": bool(matched),
            "evidence_source": "reopened_brep",
            "note": note,
        }

    def _num_match(target: float, measured: float | None, tol: float) -> bool:
        return measured is not None and abs(float(measured) - float(target)) <= tol

    base_spec_eff = baseline_spec or target_spec
    base_layout_eff = base_layout or target_layout
    base_proj = (
        round(unpowered_end_layout(base_spec_eff)[3], 4)
        if base_spec_eff.roller_type == "无动力滚筒"
        else round(float(base_spec_eff.shaft_projection_mm), 4)
    )
    target_proj = (
        round(unpowered_end_layout(target_spec)[3], 4)
        if not is_powered
        else round(float(target_spec.shaft_projection_mm), 4)
    )
    base_tap_d = float(SHAFT_THREAD_SPECS_MM[str(base_spec_eff.shaft_thread_designation or thread_key).strip().upper()])

    journal_diams = [j["diameter_mm"] for j in (idle_journal, drive_journal) if j is not None]
    measured_journal_mean = round(sum(journal_diams) / len(journal_diams), 4) if journal_diams else None
    journal_ok = len(journal_diams) == 2 and all(abs(d - expected_journal_d) <= 0.15 for d in journal_diams)

    verified: list[dict[str, Any]] = [
        _entry(
            "overall_length_mm",
            "总长（端到端）",
            round(float(base_spec_eff.overall_length_mm), 4),
            round(float(target_spec.overall_length_mm), 4),
            measured_overall_len,
            tol=0.15,
            unit="mm",
            matched=_num_match(float(target_spec.overall_length_mm), measured_overall_len, 0.15),
        ),
        _entry(
            "barrel_length_mm",
            "筒身长（两端面肩距）",
            round(float(base_layout_eff.barrel_length_mm), 4),
            round(float(target_layout.barrel_length_mm), 4),
            measured_barrel_len,
            tol=0.25,
            unit="mm",
            matched=_num_match(float(target_layout.barrel_length_mm), measured_barrel_len, 0.25),
        ),
        _entry(
            "tube_cylindrical_span_mm",
            "筒身等径外圆柱段长",
            round(float(base_layout_eff.tube_length_mm), 4),
            round(float(target_layout.tube_length_mm), 4),
            measured_tube_span,
            tol=0.25,
            unit="mm",
            matched=_num_match(float(target_layout.tube_length_mm), measured_tube_span, 0.25),
        ),
        _entry(
            "outer_diameter_mm",
            "滚筒筒身外径",
            round(float(base_spec_eff.outer_diameter_mm), 4),
            round(expected_od, 4),
            measured_od,
            tol=0.10,
            unit="mm",
            matched=_num_match(expected_od, measured_od, 0.10),
        ),
        _entry(
            "inner_cavity_diameter_mm",
            "滚筒内孔直径",
            round(float(base_spec_eff.outer_diameter_mm) - 2.0 * float(base_spec_eff.wall_thickness_mm), 4),
            expected_id,
            measured_id,
            tol=0.15,
            unit="mm",
            matched=_num_match(expected_id, measured_id, 0.15),
        ),
        _entry(
            "wall_thickness_mm",
            "滚筒壁厚",
            round(float(base_spec_eff.wall_thickness_mm), 4),
            round(float(target_spec.wall_thickness_mm), 4),
            measured_wall,
            tol=0.10,
            unit="mm",
            matched=_num_match(float(target_spec.wall_thickness_mm), measured_wall, 0.10),
        ),
        _entry(
            "drive_end_shaft_projection_mm",
            "驱动端/右端轴头伸出",
            base_proj,
            target_proj,
            measured_drive_proj,
            tol=0.20,
            unit="mm",
            matched=_num_match(target_proj, measured_drive_proj, 0.20),
        ),
        _entry(
            "idle_end_shaft_projection_mm",
            "从动端/左端轴头伸出",
            base_proj,
            target_proj,
            measured_idle_proj,
            tol=0.20,
            unit="mm",
            matched=_num_match(target_proj, measured_idle_proj, 0.20),
        ),
        _entry(
            "shaft_exposed_mm",
            "从动端光轴外露长度",
            base_exposed,
            expected_exposed,
            measured_exposed,
            tol=0.15,
            unit="mm",
            matched=_num_match(expected_exposed, measured_exposed, 0.15),
        ),
        _entry(
            "modeled_journal_diameter_mm",
            "轴头端颈实测直径（含两端）",
            base_journal_d,
            expected_journal_d,
            measured_journal_mean,
            tol=0.15,
            unit="mm",
            matched=journal_ok,
            note=(
                f"原图标注轴径 Φ{float(target_spec.shaft_diameter_mm):g}；动力滚筒按参考件规则轴头实做 Φ{expected_journal_d:g} mm"
                if abs(expected_journal_d - float(target_spec.shaft_diameter_mm)) > 0.05
                else ""
            ),
        ),
        _entry(
            "end_bore_diameter_mm",
            f"两端轴端螺纹底孔直径（{thread_key} 预钻）",
            base_tap_d,
            expected_tap_d,
            measured_bore_d,
            tol=0.15,
            unit="mm",
            matched=(len(bore_diams) == 2 and all(abs(d - expected_tap_d) <= 0.15 for d in bore_diams)),
            note=f"检测到 {len(bore_diams)}/2 端底孔圆柱面",
        ),
    ]

    if is_powered and target_layout.sprocket_outer_diameter_mm is not None:
        exp_hub_d = float(target_layout.hub_diameter_mm or 0.0)
        measured_hub_d = round(sum(h["diameter_mm"] for h in hub_faces) / len(hub_faces), 4) if hub_faces else None
        verified.append(
            _entry(
                "hub_diameter_mm",
                "链轮缩径轮毂外径",
                round(float(base_layout_eff.hub_diameter_mm or exp_hub_d), 4),
                round(exp_hub_d, 4),
                measured_hub_d,
                tol=0.15,
                unit="mm",
                matched=_num_match(exp_hub_d, measured_hub_d, 0.15),
            )
        )
        exp_spr_d = float(target_layout.sprocket_outer_diameter_mm)
        measured_spr_d = (
            round(sum(f["diameter_mm"] for f in sprocket_tip_faces) / len(sprocket_tip_faces), 4)
            if sprocket_tip_faces
            else None
        )
        verified.append(
            _entry(
                "sprocket_outer_diameter_mm",
                "双排链轮齿顶圆外径",
                round(float(base_layout_eff.sprocket_outer_diameter_mm or exp_spr_d), 4),
                round(exp_spr_d, 4),
                measured_spr_d,
                tol=0.25,
                unit="mm",
                matched=_num_match(exp_spr_d, measured_spr_d, 0.25),
            )
        )
        exp_row_cnt = len(target_layout.sprocket_rows_mm)
        measured_row_cnt = len(sprocket_rows)
        verified.append(
            _entry(
                "sprocket_row_count",
                "双排链轮排数",
                len(base_layout_eff.sprocket_rows_mm),
                exp_row_cnt,
                measured_row_cnt,
                tol=0.0,
                unit="count",
                matched=(measured_row_cnt == exp_row_cnt),
            )
        )
        exp_teeth = int(target_spec.sprocket_teeth or 0)
        row_teeth_counts = [len(row) for row in sprocket_rows]
        verified.append(
            _entry(
                "sprocket_tooth_count_per_row",
                "各排链轮齿顶面数量",
                [int(base_spec_eff.sprocket_teeth or exp_teeth)] * exp_row_cnt,
                [exp_teeth] * exp_row_cnt,
                row_teeth_counts,
                tol=0.0,
                unit="teeth/row",
                matched=(row_teeth_counts == [exp_teeth] * exp_row_cnt),
            )
        )
    elif expected_step_d is not None:
        verified.append(
            _entry(
                "shaft_step_diameter_mm",
                "无动力轴端台阶外径",
                round(2.0 * float(unpowered_end_layout(base_spec_eff)[2]), 4),
                expected_step_d,
                measured_step_d,
                tol=0.15,
                unit="mm",
                matched=_num_match(expected_step_d, measured_step_d, 0.15),
            )
        )

    mismatches = [item for item in verified if not item["matched"]]
    parameter_record_only_fields = [
        {
            "field": "dxf_callout_shaft_diameter_mm",
            "label": "原图标注轴径（DXF 注记值）",
            "value": round(float(target_spec.shaft_diameter_mm), 4),
            "source": "parameter_record_only",
            "reason": (
                "来自 DXF 标注（如 %%c12轴外漏5mm,不含台阶）；"
                + (
                    f"当前 3D 动力滚筒建模规则按参考件对轴头加台 +3 mm 实做为 Φ{expected_journal_d:g} mm，轴承/机架槽配合须人工核对确认"
                    if abs(expected_journal_d - float(target_spec.shaft_diameter_mm)) > 0.05
                    else "与实做轴径一致"
                )
            ),
        },
        {
            "field": "roller_type",
            "label": "滚筒类型名称",
            "value": str(target_spec.roller_type),
            "source": "parameter_record_only",
            "reason": "品类名称与自定义属性来自图纸识别/参数记录；几何仅佐证存在双排链轮与缩径轮毂",
        },
        {
            "field": "quantity_and_drawing_quantity",
            "label": "计划改型数量 / 原图数量注记",
            "value": {
                "planned_order_quantity": order_quantity,
                "drawing_callout_quantity": drawing_quantity,
            },
            "source": "parameter_record_only",
            "reason": "单件 .SLDPRT 实体不表达采购或生产批量，数量仅来自工单与原图 'X N 支' 文本记录",
        },
        {
            "field": "note_material_callout",
            "label": "材质与表面/备注说明",
            "value": str(drawing_note or ""),
            "source": "parameter_record_only",
            "reason": "如 '201不锈钢...' 等材质与焊接要求仅存于图纸文字/自定义属性，B-Rep 几何无法证明材质牌号与成分",
        },
        {
            "field": "chain_pitch_mm",
            "label": "链条节距标准标称（4分=12.7mm）",
            "value": target_spec.chain_pitch_mm,
            "source": "parameter_record_only",
            "reason": "三维实体已核对齿顶圆外径与齿数，但标准 08B 链条啮合节距与齿槽廓形公差须样板/检具复核",
        },
        {
            "field": "shaft_thread_designation",
            "label": "轴端螺纹规格标称",
            "value": thread_key,
            "source": "parameter_record_only",
            "reason": f"三维实体仅建出 {thread_key} 预钻底孔光孔圆柱面（理论 Φ{expected_tap_d:g} mm），真实螺旋牙型、螺距与通止规检测未在模型体现",
        },
        {
            "field": "tolerances_and_surface_finish",
            "label": "尺寸公差、形位公差与表面粗糙度",
            "value": "未随参数生成（需工程图与工艺规程补齐）",
            "source": "parameter_record_only",
            "reason": "轴承挡公差、跳动、动平衡及粗糙度无法从纯三维公称 B-Rep 模型中读取",
        },
        {
            "field": "production_approved",
            "label": "生产放行批准状态",
            "value": False,
            "source": "parameter_record_only",
            "reason": "软件建模与重开 B-Rep 核验不构成生产批准，须待工程图审核与首件实测签认",
        },
    ]

    discrepancy_notes: list[str] = []
    if is_powered and abs(expected_journal_d - float(target_spec.shaft_diameter_mm)) > 0.05:
        discrepancy_notes.append(
            f"原图注记轴径 Φ{float(target_spec.shaft_diameter_mm):g} mm，但参数化动力滚筒按参考件规则（SHAFT_JOURNAL_DIAMETER_EXTRA_MM=+3mm）实做轴头 Φ{expected_journal_d:g} mm（从动端台阶 Φ18 mm），改机/装机前须工程确认轴承与机架腰孔配合口径。"
        )

    return {
        "schema_version": 1,
        "kind": "roller_brep_interface_readback",
        "principal_axis_index": axis_idx,
        "bounds_mm": [round(v, 4) for v in b],
        "coaxial_cylinder_diameters_mm": sorted({round(c["diameter_mm"], 4) for c in coaxial}),
        "all_geometry_interfaces_matched": len(mismatches) == 0,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
        "geometry_verified_interfaces": verified,
        "parameter_record_only_fields": parameter_record_only_fields,
        "engineering_discrepancy_notes": discrepancy_notes,
        "production_approved": False,
    }


def inspect_saved_roller_geometry_native(
    model_path: str | Path,
    target_spec: Any,
    *,
    expected_configuration: str | None = None,
    baseline_spec: Any = None,
    order_quantity: int | None = None,
    drawing_quantity: int | None = None,
    drawing_note: str | None = None,
) -> dict[str, Any]:
    """只读重开滚筒 .SLDPRT 并提取 B-Rep 圆柱/平面逐项核验固定接口尺寸。"""
    import pythoncom
    import win32com.client
    import solidworks_generator as sw
    from part_verification import (
        PostSaveComDisconnect,
        mark_session_disconnected,
        read_active_configuration_name,
    )
    from sw_session import (
        ComSessionDisconnected,
        close_owned_document,
        is_com_server_disconnect,
        require_model_write,
    )

    try:
        lease = require_model_write()
    except ComSessionDisconnected as error:
        raise PostSaveComDisconnect("post-save reopen refused: " + str(error)) from error

    path = Path(model_path).expanduser().resolve(strict=True)
    apartment_owned = bool(getattr(lease, "com_initialized", False))
    if not apartment_owned:
        pythoncom.CoInitialize()
    app = None
    title = None
    try:
        try:
            raw, _ = sw._connect_task_solidworks(lease, win32com, pythoncom)
            sw._com_read(raw, "GetProcessID")
        except Exception as error:
            if is_com_server_disconnect(error):
                mark_session_disconnected(lease)
                raise PostSaveComDisconnect("COM disconnect before roller B-Rep readback: " + str(error)) from error
            raise
        module = sw.ensure_solidworks_typelib()
        app = sw._as_interface(module, raw, "ISldWorks")
        lease.note_bound_application(app)
        if path.name in lease.owned_docs:
            close_owned_document(lease, app, path.name)
        require_model_write(lease)
        # swDocPART=1, Silent|ReadOnly=3
        opened = app.OpenDoc6(str(path), 1, 3, "", 0, 0)
        native_errors = opened[1] if isinstance(opened, tuple) and len(opened) > 1 else 0
        raw_model = opened[0] if isinstance(opened, tuple) else opened
        if raw_model is None or native_errors:
            raise RuntimeError(f"OpenDoc6(read-only) failed for B-Rep readback: errors={native_errors}")
        model = sw._as_interface(module, raw_model, "IModelDoc2")
        title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(title, handle_id=id(raw_model))
        if expected_configuration is not None:
            wanted = expected_configuration.strip()
            cur_cfg = read_active_configuration_name(model, sw)
            if cur_cfg != wanted and hasattr(model, "ShowConfiguration2"):
                if not model.ShowConfiguration2(wanted):
                    raise RuntimeError(f"ShowConfiguration2 failed for {wanted!r}")
        sw._com_read(model, "EditRebuild3")
        part = sw._as_interface(module, raw_model, "IPartDoc")
        bodies = part.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
        if len(bodies) != 1:
            raise RuntimeError(f"期望单一滚筒实体进行 B-Rep 核验，实际实体数={len(bodies)}")
        body = sw._as_interface(module, bodies[0], "IBody2")
        raw_faces = body.GetFaces() or ()
        if not raw_faces:
            raise RuntimeError("滚筒实体无可读拓扑面")

        faces_data: list[dict[str, Any]] = []
        face_boxes_mm: list[list[float]] = []
        for f_raw in raw_faces:
            face = sw._as_interface(module, f_raw, "IFace2")
            fbox = [float(v) * 1000.0 for v in sw._com_read(face, "GetBox")]
            face_boxes_mm.append(fbox)
            surf = sw._as_interface(module, sw._com_read(face, "GetSurface"), "ISurface")
            if bool(sw._com_read(surf, "IsCylinder")):
                cp = list(sw._com_read(surf, "CylinderParams"))
                faces_data.append(
                    {
                        "kind": "cylinder",
                        "origin_mm": (float(cp[0]) * 1000.0, float(cp[1]) * 1000.0, float(cp[2]) * 1000.0),
                        "axis": (float(cp[3]), float(cp[4]), float(cp[5])),
                        "radius_mm": abs(float(cp[6])) * 1000.0,
                        "box_mm": fbox,
                    }
                )
            elif bool(sw._com_read(surf, "IsPlane")):
                pp = list(sw._com_read(surf, "PlaneParams"))
                faces_data.append(
                    {
                        "kind": "plane",
                        "normal": (float(pp[0]), float(pp[1]), float(pp[2])),
                        "origin_mm": (float(pp[3]) * 1000.0, float(pp[4]) * 1000.0, float(pp[5]) * 1000.0),
                        "box_mm": fbox,
                    }
                )
        bounds_mm = [min(b[i] for b in face_boxes_mm) for i in range(3)] + [
            max(b[i] for b in face_boxes_mm) for i in range(3, 6)
        ]
        res = analyze_roller_brep_faces(
            faces_data,
            bounds_mm,
            target_spec,
            baseline_spec=baseline_spec,
            order_quantity=order_quantity,
            drawing_quantity=drawing_quantity,
            drawing_note=drawing_note,
        )
        res["face_count_total"] = len(raw_faces)
        return res
    finally:
        try:
            if title and app is not None and title in lease.owned_docs:
                close_owned_document(lease, app, title)
        finally:
            if not apartment_owned:
                pythoncom.CoUninitialize()


def validate_roller_turned_request(request: Any) -> dict[str, Any]:
    if not isinstance(request, dict):
        raise ValueError("缺少滚筒/车件改型审核请求")
    expected = prepare_roller_turned_request(
        part_kind=request.get("part_kind"),
        source_path=request.get("source"),
        target_length_mm=request.get("target_length_mm"),
        variant_index=request.get("variant_index", 0),
        configuration_name=request.get("configuration_name"),
        quantity=request.get("quantity", 1),
    )
    if request != expected:
        raise ValueError("来源图纸、目标参数或建模代码已变化，请重新预览并确认")
    return expected


def write_resize_interface_note(
    output_path: str | Path,
    request: dict[str, Any],
    reopen_info: dict[str, Any],
    model_sha256: str,
    *,
    geometry_readback: dict[str, Any] | None = None,
) -> Path:
    """写出车间可读的《改型尺寸与接口核对说明.txt》，区分重开 B-Rep 实测接口与仅来自参数记录字段。"""
    target = Path(output_path).expanduser().resolve()
    kind_cn = "滚筒参数改长" if request["part_kind"] == "roller" else "车件轴向定长改型"
    dims = reopen_info.get("dimensions_mm") or []
    dims_txt = " × ".join(f"{float(v):.2f}" for v in dims) + " mm" if dims else "未读回"
    lines = [
        f"{kind_cn}尺寸与接口核对说明（未经工程签认与首件检验，不自动放行生产）",
        f"零件标识：{request.get('label', '')}",
        f"来源图纸：{request['source']} (SHA256: {request['source_sha256']})",
        f"配置名称：{reopen_info.get('active_configuration') or request.get('configuration_name') or '默认'}",
        f"模型SHA256：{model_sha256}",
        f"原总长：{request['baseline_length_mm']:g} mm -> 目标总长：{request['target_length_mm']:g} mm（增量 {request['delta_mm']:+g} mm）",
        f"计划数量：{int(request.get('quantity', 1))} 件",
        f"保存重开实测包络：{dims_txt}",
        "已锁定配合接口（改型严禁擅自变动）：",
    ]
    for key, val in (request.get("locked_interfaces") or {}).items():
        lines.append(f"  - {key}: {val}")
    if request.get("barrel_layout"):
        bl = request["barrel_layout"]
        lines.append(
            f"筒身变化：{bl['barrel_length_before_mm']:g} mm -> {bl['barrel_length_after_mm']:g} mm（两端伸出各保持 {bl['shaft_stickout_each_end_mm']:g} mm）"
        )
    if request.get("stretch_segment"):
        ss = request["stretch_segment"]
        lines.append(
            f"车件联动策略：左端锁死 {ss['left_locked_mm']:g} mm，右端锁死 {ss['right_locked_mm']:g} mm，拉伸原 {ss['span_mm']:g} mm 等径主轴段"
        )
    if geometry_readback:
        lines.append("")
        lines.append("【重开几何实测验证项（B-Rep 实体面读回）】")
        for item in geometry_readback.get("geometry_verified_interfaces") or ():
            mark = "PASS" if item.get("matched") else "FAIL"
            note_suffix = f" | 注：{item['note']}" if item.get("note") else ""
            lines.append(
                f"  - [{mark}] {item['label']} ({item['field']}): 原图/基准={item['baseline']} | 目标={item['target']} | 重开实测={item['measured']} {item['unit']} (偏差 {item['delta_from_target']}){note_suffix}"
            )
        lines.append("")
        lines.append("【仅来自参数记录字段（非实体几何实测，须工程/首件签认）】")
        for rec in geometry_readback.get("parameter_record_only_fields") or ():
            lines.append(f"  - {rec['label']} ({rec['field']}): {rec['value']} — 依据/说明：{rec['reason']}")
        for dnote in geometry_readback.get("engineering_discrepancy_notes") or ():
            lines.append(f"  * 工程核对提醒：{dnote}")
    lines.append("")
    lines.append("说明：本文件仅核验重开包络、B-Rep 可测固定接口及参数记录约束；材料、公差及生产批准以单独工程签认为准（production_approved = false）。")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target


def execute_roller_turned_request(request: dict[str, Any], output_dir: str | Path) -> dict[str, Any]:
    """在实机 SolidWorks 会话中生成改长副本，完成保存重开尺寸与 B-Rep 接口核验并写回执与接口说明。"""
    validate_roller_turned_request(request)
    from part_verification import verify_saved_part
    from sw_session import require_model_write

    require_model_write()
    folder = Path(output_dir).expanduser().resolve()
    folder.mkdir(parents=True, exist_ok=False)
    source_sha_before = file_hash(request["source"])
    cfg_req = request.get("configuration_name")
    brep_readback: dict[str, Any] | None = None

    if request["part_kind"] == "roller":
        from solidworks_generator import generate_roller_part

        info = load_roller_from_dxf(request["source"], request["variant_index"])
        target_spec = replace(info["_spec"], overall_length_mm=float(request["target_length_mm"]))
        model = folder / "滚筒改型.SLDPRT"
        gen_res = generate_roller_part(target_spec, model, configuration_name=cfg_req)
        expected_cfg = cfg_req or (getattr(gen_res, "configuration", None) or None)
        reopened = verify_saved_part(model, expected_configuration=expected_cfg)
        dims = sorted(float(v) for v in reopened["dimensions_mm"])
        if abs(dims[-1] - float(request["target_length_mm"])) > 1.0:
            raise RuntimeError(f"滚筒重开总长 {dims[-1]:.2f} mm 与目标 {request['target_length_mm']:g} mm 不符")
        locked_od = float(request["locked_interfaces"]["outer_diameter_mm"])
        expected_lat = float(getattr(gen_res, "sprocket_outer_diameter_mm", None) or locked_od)
        if expected_lat < locked_od:
            expected_lat = locked_od
        if abs(dims[1] - expected_lat) > 2.0 and abs(dims[0] - locked_od) > 2.0:
            raise RuntimeError(f"滚筒重开横向包络 {dims[:2]} mm 与锁定外径 Φ{locked_od:g} mm 不一致")
        dmeta = request.get("drawing_metadata") or info.get("baseline_metadata") or {}
        brep_readback = inspect_saved_roller_geometry_native(
            model,
            target_spec,
            expected_configuration=expected_cfg,
            baseline_spec=info["_spec"],
            order_quantity=int(request.get("quantity", 1)),
            drawing_quantity=dmeta.get("drawing_quantity"),
            drawing_note=dmeta.get("note"),
        )
        if brep_readback.get("all_geometry_interfaces_matched") is not True:
            bad = ", ".join(
                f"{m['field']}(目标={m['target']}, 实测={m['measured']})"
                for m in (brep_readback.get("mismatches") or ())
            )
            raise RuntimeError(f"滚筒重开 B-Rep 固定接口核验未通过：{bad}")
    else:
        from turned_part import generate_turned_part

        info = load_turned_from_dxf(request["source"], request["variant_index"])
        resized_plan = resize_turned_plan(info["_plan"], float(request["target_length_mm"]))
        model = folder / "车件改型.SLDPRT"
        generate_turned_part(resized_plan, str(model), configuration_name=cfg_req)
        reopened = verify_saved_part(model, expected_configuration=cfg_req)
        dims = sorted(float(v) for v in reopened["dimensions_mm"])
        if abs(dims[-1] - float(request["target_length_mm"])) > 1.0:
            raise RuntimeError(f"车件重开总长 {dims[-1]:.2f} mm 与目标 {request['target_length_mm']:g} mm 不符")
        locked_dia = float(request["locked_interfaces"]["max_diameter_mm"])
        if info["_plan"].stock in {"revolve", "tube"} and abs(dims[1] - locked_dia) > 1.2:
            raise RuntimeError(f"车件重开最大外径 {dims[1]:.2f} mm 与锁定外径 Φ{locked_dia:g} mm 不一致")

    source_unchanged = file_hash(request["source"]) == source_sha_before
    if not source_unchanged:
        raise RuntimeError("执行过程中来源图纸发生变化")

    model_sha = file_hash(model)
    note_path = folder / "改型尺寸与接口核对说明.txt"
    write_resize_interface_note(note_path, request, reopened, model_sha, geometry_readback=brep_readback)
    note_sha = file_hash(note_path)

    result: dict[str, Any] = {
        "schema_version": 1,
        "kind": "roller_turned_parametric",
        "part_kind": request["part_kind"],
        "status": "reopen_geometry_verified",
        "model_file": model.name,
        "model_sha256": model_sha,
        "spec_note_file": note_path.name,
        "spec_note_sha256": note_sha,
        "request": deepcopy(request),
        "reopened": reopened,
        "source_unchanged": True,
        "production_approved": False,
    }
    if brep_readback is not None:
        result["geometry_readback"] = brep_readback
        result["geometry_verified_interfaces"] = brep_readback["geometry_verified_interfaces"]
        result["parameter_record_only_fields"] = brep_readback["parameter_record_only_fields"]
    with (folder / "roller-turned-model.json").open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
    return result


def validate_roller_turned_result(request: dict[str, Any], folder: str | Path) -> dict[str, str]:
    folder_path = Path(folder).expanduser().resolve(strict=True)
    receipt_path = (folder_path / "roller-turned-model.json").resolve(strict=True)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
    if (
        receipt.get("schema_version") != 1
        or receipt.get("kind") != "roller_turned_parametric"
        or receipt.get("status") != "reopen_geometry_verified"
        or receipt.get("production_approved") is not False
    ):
        raise ValueError("滚筒/车件改型回执状态无效")
    if receipt.get("request") != request:
        raise ValueError("滚筒/车件回执不属于当前审核任务")
    if receipt.get("source_unchanged") is not True:
        raise ValueError("缺少来源图纸未篡改证据")
    model_name = receipt.get("model_file")
    if not isinstance(model_name, str) or Path(model_name).name != model_name or Path(model_name).suffix.casefold() != ".sldprt":
        raise ValueError("滚筒/车件模型路径非法")
    model = (folder_path / model_name).resolve(strict=True)
    if model.parent != folder_path or file_hash(model) != receipt.get("model_sha256"):
        raise ValueError("滚筒/车件模型缺失或哈希不符")
    note_name = receipt.get("spec_note_file")
    if not isinstance(note_name, str) or Path(note_name).name != note_name:
        raise ValueError("改型核对说明路径非法")
    note_path = (folder_path / note_name).resolve(strict=True)
    if note_path.parent != folder_path or file_hash(note_path) != receipt.get("spec_note_sha256"):
        raise ValueError("改型核对说明缺失或已被篡改")
    reopened = receipt.get("reopened") or {}
    if reopened.get("reopened") is not True or reopened.get("rebuilt") is not True:
        raise ValueError("缺少 SolidWorks 保存重开核验证据")
    if "geometry_readback" in receipt:
        if (receipt.get("geometry_readback") or {}).get("all_geometry_interfaces_matched") is not True:
            raise ValueError("滚筒重开 B-Rep 固定接口核验未全部匹配")
    return {"path": str(model), "sha256": receipt["model_sha256"]}
