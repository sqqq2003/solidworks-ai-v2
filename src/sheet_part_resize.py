# -*- coding: utf-8 -*-
"""钣金逐件改尺寸规则校验、中心对称几何变换、画布预览与工艺说明格式化。"""

from __future__ import annotations

import math
from typing import Any

from cad_analyzer import DrawingAnalysis, primitive_bounds
from profile_edit import resize_profile_dimensions
from profile_sanitize import densify_closed_profile

VALID_RESIZE_MODES: tuple[str, ...] = (
    "length_proportional_holes",
    "length_keep_holes",
    "uniform_scale",
)

RESIZE_MODE_LABELS: dict[str, str] = {
    "length_proportional_holes": "仅改长度 · 孔位同比保孔径",
    "length_keep_holes": "仅改长度 · 保持孔位保孔径",
    "uniform_scale": "等比缩放",
}


def normalize_part_resize_spec(
    spec: dict[str, Any],
    *,
    expected_label: str | None = None,
    expected_profile: int | None = None,
) -> dict[str, Any]:
    """校验并规范化单件改尺寸规则，返回可哈希的规范字典。"""
    if not isinstance(spec, dict):
        raise ValueError("逐件改尺寸参数必须是字典对象")
    label = spec.get("label")
    if not isinstance(label, str) or not label.strip():
        raise ValueError("逐件改尺寸缺少有效的零件编号 (label)")
    label = label.strip()
    if expected_label is not None and label != expected_label:
        raise ValueError(f"改尺寸零件编号 {label!r} 与目标 {expected_label!r} 不一致")

    profile = spec.get("profile")
    if type(profile) is not int or profile < 1:
        raise ValueError("逐件改尺寸缺少有效的 1-based 轮廓编号 (profile)")
    if expected_profile is not None and profile != expected_profile:
        raise ValueError(f"轮廓编号 #{profile} 与零件 {label} 所属轮廓 #{expected_profile} 不一致")

    mode = spec.get("mode")
    if not isinstance(mode, str) or mode not in VALID_RESIZE_MODES:
        raise ValueError(f"不支持的逐件改尺寸模式：{mode!r}")

    target_length = spec.get("target_length_mm")
    if (
        type(target_length) not in (int, float)
        or not math.isfinite(float(target_length))
        or float(target_length) <= 0
    ):
        raise ValueError("目标长度必须为大于 0 的有限数值（mm）")

    preserve_raw = spec.get("preserve_hole_size", True)
    if type(preserve_raw) is not bool:
        raise ValueError("preserve_hole_size 必须为布尔值")
    if mode in {"length_proportional_holes", "length_keep_holes"} and preserve_raw is not True:
        raise ValueError("仅改长度模式必须保留原孔径（preserve_hole_size=True）")

    return {
        "label": label,
        "profile": profile,
        "mode": mode,
        "target_length_mm": float(target_length),
        "preserve_hole_size": preserve_raw,
    }


def normalize_part_resizes(
    raw_specs: Any,
    *,
    selected_profiles: dict[str, int],
) -> list[dict[str, Any]]:
    """校验整批逐件改尺寸清单，确保与已勾选零件和轮廓一一对应且无重复。"""
    if raw_specs is None:
        return []
    if not isinstance(selected_profiles, dict) or not selected_profiles:
        raise ValueError("校验逐件改尺寸需要明确的已选零件映射")

    items: list[dict[str, Any]] = []
    if isinstance(raw_specs, dict):
        for label, entry in raw_specs.items():
            if not isinstance(label, str) or label not in selected_profiles:
                raise ValueError(f"改尺寸零件 {label!r} 不在本次已勾选导出清单中")
            if not isinstance(entry, dict):
                raise ValueError(f"零件 {label!r} 的改尺寸规则格式无效")
            merged = {
                **entry,
                "label": entry.get("label", label),
                "profile": entry.get("profile", selected_profiles[label]),
            }
            items.append(
                normalize_part_resize_spec(
                    merged,
                    expected_label=label,
                    expected_profile=selected_profiles[label],
                )
            )
    elif isinstance(raw_specs, (list, tuple)):
        seen_labels: set[str] = set()
        seen_profiles: set[int] = set()
        for entry in raw_specs:
            if not isinstance(entry, dict):
                raise ValueError("逐件改尺寸条目必须是字典对象")
            label = entry.get("label")
            if not isinstance(label, str) or label.strip() not in selected_profiles:
                raise ValueError(f"改尺寸零件 {label!r} 不在本次已勾选导出清单中")
            clean_label = label.strip()
            if clean_label in seen_labels:
                raise ValueError(f"零件 {clean_label} 存在重复的改尺寸规则")
            norm = normalize_part_resize_spec(
                entry,
                expected_label=clean_label,
                expected_profile=selected_profiles[clean_label],
            )
            if norm["profile"] in seen_profiles:
                raise ValueError(f"轮廓 #{norm['profile']} 存在重复的改尺寸规则")
            seen_labels.add(clean_label)
            seen_profiles.add(norm["profile"])
            items.append(norm)
    else:
        raise ValueError("part_resizes 必须是列表或按零件编号索引的字典")

    items.sort(key=lambda row: row["profile"])
    return items


def compute_part_resize_targets(
    analysis: DrawingAnalysis,
    profile_index: int,
    spec: dict[str, Any],
) -> dict[str, Any]:
    """根据当前轮廓包围盒计算中心对称目标宽高、缩放比与孔位规则。"""
    if not 0 <= profile_index < len(analysis.profiles):
        raise ValueError("轮廓编号超出范围")
    norm = normalize_part_resize_spec(spec, expected_profile=profile_index + 1)
    densified = densify_closed_profile(analysis.profiles[profile_index])
    min_x, min_y, max_x, max_y = primitive_bounds(densified)
    orig_w = max_x - min_x
    orig_h = max_y - min_y
    if orig_w <= 1e-9 or orig_h <= 1e-9:
        raise ValueError("轮廓尺寸过小，无法改尺寸")

    along_x = orig_w >= orig_h
    orig_len = max(orig_w, orig_h)
    target_len = norm["target_length_mm"]
    mode = norm["mode"]
    preserve = norm["preserve_hole_size"]

    if mode == "uniform_scale":
        factor = target_len / orig_len
        target_w: float | None = orig_w * factor
        target_h: float | None = orig_h * factor
        scale_x = factor
        scale_y = factor
        hole_policy = "proportional_keep_size" if preserve else "scale_with_profile"
    elif mode == "length_proportional_holes":
        target_w = target_len if along_x else None
        target_h = None if along_x else target_len
        scale_x = (target_len / orig_len) if along_x else 1.0
        scale_y = 1.0 if along_x else (target_len / orig_len)
        hole_policy = "proportional_keep_size"
    else:  # length_keep_holes
        target_w = target_len if along_x else None
        target_h = None if along_x else target_len
        scale_x = (target_len / orig_len) if along_x else 1.0
        scale_y = 1.0 if along_x else (target_len / orig_len)
        hole_policy = "keep_position_keep_size"

    changed = not math.isclose(target_len, orig_len, rel_tol=0.0, abs_tol=1e-6)
    return {
        "spec": norm,
        "original_size_mm": [round(orig_w, 4), round(orig_h, 4)],
        "target_size_mm": [
            round(target_w if target_w is not None else orig_w, 4),
            round(target_h if target_h is not None else orig_h, 4),
        ],
        "original_length_mm": round(orig_len, 4),
        "target_length_mm": round(target_len, 4),
        "length_axis": "x" if along_x else "y",
        "target_w": target_w,
        "target_h": target_h,
        "scale_x": scale_x,
        "scale_y": scale_y,
        "hole_policy": hole_policy,
        "changed": changed,
    }


def apply_part_resize(
    analysis: DrawingAnalysis,
    profile_index: int,
    spec: dict[str, Any],
) -> tuple[DrawingAnalysis, dict[str, Any]]:
    """按逐件规则对指定轮廓返回独立改尺寸后的 DrawingAnalysis 副本与结构化摘要。"""
    targets = compute_part_resize_targets(analysis, profile_index, spec)
    norm = targets["spec"]
    mode_label = RESIZE_MODE_LABELS[norm["mode"]]
    if not targets["changed"]:
        summary = {
            "label": norm["label"],
            "profile": norm["profile"],
            "mode": norm["mode"],
            "mode_label": mode_label,
            "original_size_mm": targets["original_size_mm"],
            "target_size_mm": targets["original_size_mm"],
            "length_axis": targets["length_axis"],
            "scale_x": 1.0,
            "scale_y": 1.0,
            "hole_policy": targets["hole_policy"],
            "preserve_hole_size": norm["preserve_hole_size"],
            "thickness_scaled": False,
            "changed": False,
        }
        return analysis, summary

    resized = resize_profile_dimensions(
        analysis,
        profile_index,
        width_mm=targets["target_w"],
        height_mm=targets["target_h"],
        hole_policy=targets["hole_policy"],
        allow_bent_preserved_holes=True,
    )
    rb = primitive_bounds(densify_closed_profile(resized.profiles[profile_index]))
    actual_size = [round(rb[2] - rb[0], 4), round(rb[3] - rb[1], 4)]
    summary = {
        "label": norm["label"],
        "profile": norm["profile"],
        "mode": norm["mode"],
        "mode_label": mode_label,
        "original_size_mm": targets["original_size_mm"],
        "target_size_mm": actual_size,
        "length_axis": targets["length_axis"],
        "scale_x": targets["scale_x"],
        "scale_y": targets["scale_y"],
        "hole_policy": targets["hole_policy"],
        "preserve_hole_size": norm["preserve_hole_size"],
        "thickness_scaled": False,
        "changed": True,
    }
    return resized, summary


def preview_part_resize_geometry(
    candidate: dict[str, Any],
    spec: dict[str, Any],
) -> dict[str, Any]:
    """为交互画布生成纯内存预览几何（外轮廓 + 折弯线 + 孔槽实时跟随所选规则）。"""
    bounds = candidate.get("bounds_mm")
    if not bounds or len(bounds) != 4:
        raise ValueError("候选零件缺少外轮廓包围盒")
    min_x, min_y, max_x, max_y = (float(v) for v in bounds)
    orig_w = max_x - min_x
    orig_h = max_y - min_y
    if orig_w <= 1e-9 or orig_h <= 1e-9:
        raise ValueError("零件包围盒过小")

    mode = str(spec.get("mode") or "length_proportional_holes")
    if mode not in VALID_RESIZE_MODES:
        raise ValueError(f"不支持的改尺寸模式：{mode}")
    target_len = float(spec["target_length_mm"])
    if not math.isfinite(target_len) or target_len <= 0:
        raise ValueError("目标长度必须大于 0")
    preserve_hole_size = bool(spec.get("preserve_hole_size", True))
    if mode in {"length_proportional_holes", "length_keep_holes"}:
        preserve_hole_size = True

    along_x = orig_w >= orig_h
    orig_len = max(orig_w, orig_h)
    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0

    if mode == "uniform_scale":
        sx = target_len / orig_len
        sy = sx
    else:
        sx = (target_len / orig_len) if along_x else 1.0
        sy = 1.0 if along_x else (target_len / orig_len)

    def scale_pt(pt: tuple[float, float] | list[float]) -> list[float]:
        return [cx + (float(pt[0]) - cx) * sx, cy + (float(pt[1]) - cy) * sy]

    new_contour = [scale_pt(pt) for pt in (candidate.get("contour_points") or ())]
    new_bends = [
        [scale_pt(seg[0]), scale_pt(seg[1])]
        for seg in (candidate.get("bend_segments") or ())
        if len(seg) >= 2
    ]

    new_holes: list[dict[str, Any]] = []
    for hole in candidate.get("holes") or ():
        kind = str(hole.get("kind") or "").lower()
        if mode == "length_keep_holes":
            copied = dict(hole)
            if "points" in copied:
                copied["points"] = [[float(p[0]), float(p[1])] for p in copied["points"]]
            new_holes.append(copied)
            continue

        if mode == "length_proportional_holes" or (mode == "uniform_scale" and preserve_hole_size):
            if kind == "circle" and "cx" in hole and "cy" in hole and "r" in hole:
                ncx, ncy = scale_pt((hole["cx"], hole["cy"]))
                new_holes.append({**hole, "cx": ncx, "cy": ncy, "r": float(hole["r"])})
            elif "points" in hole and hole["points"]:
                pts = hole["points"]
                if "cx" in hole and "cy" in hole:
                    ox, oy = float(hole["cx"]), float(hole["cy"])
                else:
                    xs = [float(p[0]) for p in pts]
                    ys = [float(p[1]) for p in pts]
                    ox, oy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
                ncx, ncy = scale_pt((ox, oy))
                dx, dy = ncx - ox, ncy - oy
                new_holes.append({
                    **hole,
                    "cx": ncx,
                    "cy": ncy,
                    "points": [[float(p[0]) + dx, float(p[1]) + dy] for p in pts],
                })
            else:
                new_holes.append(dict(hole))
        else:
            # 等比缩放且孔径随外形缩放
            if kind == "circle" and "cx" in hole and "cy" in hole and "r" in hole:
                ncx, ncy = scale_pt((hole["cx"], hole["cy"]))
                new_holes.append({**hole, "cx": ncx, "cy": ncy, "r": float(hole["r"]) * abs(sx)})
            elif "points" in hole and hole["points"]:
                pts = [scale_pt(p) for p in hole["points"]]
                xs = [p[0] for p in pts]
                ys = [p[1] for p in pts]
                new_holes.append({
                    **hole,
                    "cx": (min(xs) + max(xs)) / 2.0,
                    "cy": (min(ys) + max(ys)) / 2.0,
                    "points": pts,
                })
            else:
                new_holes.append(dict(hole))

    return {
        "contour_points": new_contour,
        "bend_segments": new_bends,
        "holes": new_holes,
        "original_size_mm": [round(orig_w, 3), round(orig_h, 3)],
        "target_size_mm": [round(orig_w * sx, 3), round(orig_h * sy, 3)],
        "original_length_mm": round(orig_len, 3),
        "target_length_mm": round(target_len, 3),
        "delta_length_mm": round(target_len - orig_len, 3),
        "length_axis": "x" if along_x else "y",
        "scale_x": sx,
        "scale_y": sy,
        "mode": mode,
        "preserve_hole_size": preserve_hole_size,
    }


def format_part_resize_note(
    spec: dict[str, Any],
    thickness_mm: float,
    *,
    original_size_mm: list[float] | tuple[float, float] | None = None,
    target_size_mm: list[float] | tuple[float, float] | None = None,
) -> str:
    """生成写入尺寸与工艺说明文本的逐件改尺寸规则段落。"""
    norm = normalize_part_resize_spec(spec)
    mode = norm["mode"]
    preserve = norm["preserve_hole_size"]
    size_desc = ""
    if original_size_mm and target_size_mm:
        size_desc = (
            f"外形 {original_size_mm[0]:g}×{original_size_mm[1]:g} mm → "
            f"{target_size_mm[0]:g}×{target_size_mm[1]:g} mm；"
        )
    if mode == "length_proportional_holes":
        rule_desc = (
            f"仅改主长度至 {norm['target_length_mm']:g} mm（从中心向两端对称变化）；"
            "孔位随长度同比变化，圆孔孔径与长圆槽规格保持不变"
        )
    elif mode == "length_keep_holes":
        rule_desc = (
            f"仅改主长度至 {norm['target_length_mm']:g} mm（从中心向两端对称变化）；"
            "保持原孔位坐标与原孔径不变（孔距不变、边距随外廓增量变化）"
        )
    elif preserve:
        rule_desc = (
            f"按主长度等比缩放至 {norm['target_length_mm']:g} mm（中心对称）；"
            "孔心随外形等比变化，圆孔孔径与长圆槽规格保持不变"
        )
    else:
        rule_desc = (
            f"按主长度等比缩放至 {norm['target_length_mm']:g} mm（中心对称）；"
            "孔槽尺寸及孔心随外形等比缩放"
        )
    return (
        f"本次逐件改尺寸（{RESIZE_MODE_LABELS[mode]}）：{size_desc}{rule_desc}；"
        f"板厚保持 {thickness_mm:g} mm。\n"
    )


def _point_to_segment_distance(
    px: float,
    py: float,
    ax: float,
    ay: float,
    bx: float,
    by: float,
) -> tuple[float, tuple[float, float]]:
    dx = bx - ax
    dy = by - ay
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-12:
        return math.hypot(px - ax, py - ay), (ax, ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / seg_len2))
    fx = ax + t * dx
    fy = ay + t * dy
    return math.hypot(px - fx, py - fy), (fx, fy)


def _rim_point(cx: float, cy: float, r: float, fx: float, fy: float) -> list[float]:
    if r <= 0:
        return [round(cx, 3), round(cy, 3)]
    d = math.hypot(fx - cx, fy - cy)
    if d <= 1e-9:
        return [round(cx, 3), round(cy, 3)]
    scale = min(r, d) / d
    return [round(cx + (fx - cx) * scale, 3), round(cy + (fy - cy) * scale, 3)]


def evaluate_sheet_hole_clearances(
    contour_points: Any,
    holes: Any,
    bend_segments: Any = (),
    *,
    thickness_mm: float | None = None,
    radius_mm: float = 1.0,
) -> dict[str, Any]:
    """测算各孔槽到外轮廓边及折弯线的净距，并按显式板厚核对工厂最小允许值。"""
    pts = [(float(p[0]), float(p[1])) for p in (contour_points or ()) if len(p) >= 2]
    contour_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if len(pts) >= 2:
        for i in range(len(pts) - 1):
            if math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1]) > 1e-6:
                contour_segs.append((pts[i], pts[i + 1]))
        if math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1]) > 1e-6:
            contour_segs.append((pts[-1], pts[0]))

    bends: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for seg in (bend_segments or ()):
        if len(seg) >= 2 and len(seg[0]) >= 2 and len(seg[1]) >= 2:
            a = (float(seg[0][0]), float(seg[0][1]))
            b = (float(seg[1][0]), float(seg[1][1]))
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6:
                bends.append((a, b))

    limits_pending = True
    min_edge_limit: float | None = None
    min_bend_limit: float | None = None
    norm_t: float | None = None
    if thickness_mm is not None and not isinstance(thickness_mm, bool):
        t_val = float(thickness_mm)
        if math.isfinite(t_val) and t_val > 0:
            norm_t = t_val
            r_val = float(radius_mm) if math.isfinite(float(radius_mm)) and float(radius_mm) >= 0 else 1.0
            min_edge_limit = round(max(1.5 * t_val, 2.0), 3)
            min_bend_limit = round(max(2.0 * t_val + r_val, 4.0), 3)
            limits_pending = False

    hole_reports: list[dict[str, Any]] = []
    tightest_edge: float | None = None
    tightest_bend: float | None = None
    violation_count = 0

    for idx, hole in enumerate(holes or (), start=1):
        if not isinstance(hole, dict):
            continue
        kind = str(hole.get("kind") or "").lower()
        is_circle = (kind == "circle" or ("cx" in hole and "cy" in hole and "r" in hole)) and (
            "cx" in hole and "cy" in hole and "r" in hole
        )
        edge_dist: float | None = None
        edge_foot: list[float] | None = None
        edge_anchor: list[float] | None = None
        bend_dist: float | None = None
        bend_foot: list[float] | None = None
        bend_anchor: list[float] | None = None

        if is_circle:
            cx, cy = float(hole["cx"]), float(hole["cy"])
            r = abs(float(hole["r"]))
            center_xy = [round(cx, 3), round(cy, 3)]
            if contour_segs:
                best_d, best_f = min(
                    (_point_to_segment_distance(cx, cy, a[0], a[1], b[0], b[1]) for a, b in contour_segs),
                    key=lambda item: item[0],
                )
                edge_dist = round(max(0.0, best_d - r), 3)
                edge_foot = [round(best_f[0], 3), round(best_f[1], 3)]
                edge_anchor = _rim_point(cx, cy, r, best_f[0], best_f[1])
            if bends:
                best_bd, best_bf = min(
                    (_point_to_segment_distance(cx, cy, a[0], a[1], b[0], b[1]) for a, b in bends),
                    key=lambda item: item[0],
                )
                bend_dist = round(max(0.0, best_bd - r), 3)
                bend_foot = [round(best_bf[0], 3), round(best_bf[1], 3)]
                bend_anchor = _rim_point(cx, cy, r, best_bf[0], best_bf[1])
        else:
            h_pts = [(float(p[0]), float(p[1])) for p in (hole.get("points") or ()) if len(p) >= 2]
            if not h_pts:
                continue
            r = 0.0
            center_xy = [
                round((min(p[0] for p in h_pts) + max(p[0] for p in h_pts)) / 2.0, 3),
                round((min(p[1] for p in h_pts) + max(p[1] for p in h_pts)) / 2.0, 3),
            ]
            if contour_segs:
                best_pair = min(
                    ((_point_to_segment_distance(hx, hy, a[0], a[1], b[0], b[1]), (hx, hy)) for hx, hy in h_pts for a, b in contour_segs),
                    key=lambda item: item[0][0],
                )
                edge_dist = round(best_pair[0][0], 3)
                edge_foot = [round(best_pair[0][1][0], 3), round(best_pair[0][1][1], 3)]
                edge_anchor = [round(best_pair[1][0], 3), round(best_pair[1][1], 3)]
            if bends:
                best_bpair = min(
                    ((_point_to_segment_distance(hx, hy, a[0], a[1], b[0], b[1]), (hx, hy)) for hx, hy in h_pts for a, b in bends),
                    key=lambda item: item[0][0],
                )
                bend_dist = round(best_bpair[0][0], 3)
                bend_foot = [round(best_bpair[0][1][0], 3), round(best_bpair[0][1][1], 3)]
                bend_anchor = [round(best_bpair[1][0], 3), round(best_bpair[1][1], 3)]

        if edge_dist is not None:
            tightest_edge = edge_dist if tightest_edge is None else min(tightest_edge, edge_dist)
        if bend_dist is not None:
            tightest_bend = bend_dist if tightest_bend is None else min(tightest_bend, bend_dist)

        edge_violation = (min_edge_limit is not None and edge_dist is not None and edge_dist + 1e-6 < min_edge_limit)
        bend_violation = (min_bend_limit is not None and bend_dist is not None and bend_dist + 1e-6 < min_bend_limit)
        any_violation = bool(edge_violation or bend_violation)
        if any_violation:
            violation_count += 1

        hole_reports.append({
            "index": idx,
            "center_xy": center_xy,
            "radius_mm": round(r, 3),
            "edge_dist_mm": edge_dist,
            "edge_foot_xy": edge_foot,
            "edge_anchor_xy": edge_anchor,
            "bend_dist_mm": bend_dist,
            "bend_foot_xy": bend_foot,
            "bend_anchor_xy": bend_anchor,
            "edge_violation": edge_violation,
            "bend_violation": bend_violation,
            "any_violation": any_violation,
        })

    return {
        "schema_version": 1,
        "thickness_mm": norm_t,
        "limits_pending_thickness": limits_pending,
        "min_edge_limit_mm": min_edge_limit,
        "min_bend_limit_mm": min_bend_limit,
        "rule_source": "DFM 经验下限：孔边距 >= max(1.5t, 2.0mm)；孔折弯距 >= max(2.0t+R, 4.0mm)（待工程确认）",
        "hole_count": len(hole_reports),
        "violation_count": violation_count,
        "tightest_edge_mm": tightest_edge,
        "tightest_bend_mm": tightest_bend,
        "holes": hole_reports,
        "production_approved": False,
    }


def evaluate_sheet_bend_flanges(
    contour_points: Any,
    bend_segments: Any = (),
    *,
    thickness_mm: float | None = None,
    v_die_width_mm: float | None = None,
) -> dict[str, Any]:
    """测算各折弯线两侧折边宽度是否满足 V 槽折弯下模最小支撑边及窄 U 型槽干涉检查。"""
    pts = [(float(p[0]), float(p[1])) for p in (contour_points or ()) if len(p) >= 2]
    bends: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for seg in (bend_segments or ()):
        if len(seg) >= 2 and len(seg[0]) >= 2 and len(seg[1]) >= 2:
            a = (float(seg[0][0]), float(seg[0][1]))
            b = (float(seg[1][0]), float(seg[1][1]))
            if math.hypot(b[0] - a[0], b[1] - a[1]) > 1e-6:
                bends.append((a, b))

    limits_pending = True
    norm_t: float | None = None
    eff_v_die: float | None = None
    min_flange_limit: float | None = None
    narrow_channel_limit: float | None = None

    if thickness_mm is not None and not isinstance(thickness_mm, bool):
        tv = float(thickness_mm)
        if math.isfinite(tv) and tv > 0:
            norm_t = tv
            if v_die_width_mm is not None and not isinstance(v_die_width_mm, bool) and float(v_die_width_mm) > 0:
                eff_v_die = float(v_die_width_mm)
            else:
                eff_v_die = max(6.0 * tv, 12.0)
            min_flange_limit = round(max(0.7 * eff_v_die, 4.0 * tv, 8.0), 2)
            narrow_channel_limit = round(max(eff_v_die * 1.1, 15.0), 2)
            limits_pending = False

    bend_rows: list[dict[str, Any]] = []
    short_flange_bends: list[dict[str, Any]] = []
    tightest_flange: float | None = None
    normals_and_mids: list[tuple[int, float, float, float, float]] = []

    for idx, (a, b) in enumerate(bends, start=1):
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        blen = math.hypot(dx, dy)
        nx, ny = -dy / blen, dx / blen
        ref = a[0] * nx + a[1] * ny

        pos_side = 0.0
        neg_side = 0.0
        if pts:
            signed_dists = [(px * nx + py * ny) - ref for px, py in pts]
            pos_side = max(0.0, max(signed_dists))
            neg_side = max(0.0, -min(signed_dists))

        flange_sides = [d for d in (pos_side, neg_side) if d > 1e-3]
        min_side = round(min(flange_sides), 3) if flange_sides else 0.0
        tightest_flange = min_side if tightest_flange is None else min(tightest_flange, min_side)
        mid_x, mid_y = round((a[0] + b[0]) / 2.0, 3), round((a[1] + b[1]) / 2.0, 3)

        is_short = (min_flange_limit is not None and min_side + 1e-6 < min_flange_limit)
        row = {
            "index": idx,
            "segment": [[round(a[0], 3), round(a[1], 3)], [round(b[0], 3), round(b[1], 3)]],
            "midpoint_xy": [mid_x, mid_y],
            "length_mm": round(blen, 2),
            "left_flange_mm": round(neg_side, 3),
            "right_flange_mm": round(pos_side, 3),
            "min_flange_mm": min_side,
            "short_flange_violation": bool(is_short),
        }
        bend_rows.append(row)
        if is_short:
            short_flange_bends.append(row)
        normals_and_mids.append((idx, nx, ny, a[0], a[1]))

    narrow_pairs: list[dict[str, Any]] = []
    if narrow_channel_limit is not None and len(normals_and_mids) >= 2:
        for i in range(len(normals_and_mids)):
            idx1, nx1, ny1, x1, y1 = normals_and_mids[i]
            for j in range(i + 1, len(normals_and_mids)):
                idx2, nx2, ny2, x2, y2 = normals_and_mids[j]
                if abs(nx1 * nx2 + ny1 * ny2) < 0.98:
                    continue
                sep = abs((x2 - x1) * nx1 + (y2 - y1) * ny1)
                if sep > 1e-3 and sep + 1e-6 < narrow_channel_limit:
                    narrow_pairs.append({
                        "bend_indices": [idx1, idx2],
                        "spacing_mm": round(sep, 2),
                        "limit_mm": narrow_channel_limit,
                        "message": f"折弯线 #{idx1} 与 #{idx2} 平行间距仅 {sep:.1f} mm < {narrow_channel_limit:g} mm，存在折弯上模/V槽碰撞风险",
                    })

    violation_count = len(short_flange_bends) + len(narrow_pairs)
    return {
        "schema_version": 1,
        "thickness_mm": norm_t,
        "v_die_width_mm": eff_v_die,
        "min_flange_limit_mm": min_flange_limit,
        "narrow_channel_limit_mm": narrow_channel_limit,
        "limits_pending_thickness": limits_pending,
        "rule_source": "DFM 经验下限：最小折边 >= max(0.7×V槽宽, 4t, 8mm)；V槽默认 >= 6t",
        "bend_count": len(bend_rows),
        "tightest_flange_mm": tightest_flange,
        "violation_count": violation_count,
        "short_flange_bends": short_flange_bends,
        "narrow_channel_pairs": narrow_pairs,
        "bends": bend_rows,
        "production_approved": False,
    }
