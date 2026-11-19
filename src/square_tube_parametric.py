# -*- coding: utf-8 -*-
"""方管参数化尺寸/方程约束、原生孔线性阵列联动改型与 B-Rep 特征级几何读回（T-PRT-04.B1 / T-PRT-05.B2 / T-PRT-05.B3 / T-VAR-05.B1）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import math
from pathlib import Path
import shutil
from typing import Any

from square_tube_part import (
    SquareTubeHole,
    SquareTubeSpec,
    _model_to_sketch_xy,
    _positive_number,
    _read_solid_body_box_mm,
    _read_volume_mm3,
    _resolve_standard_planes,
    expected_tube_volume_mm3,
    validate_square_tube_spec,
)


@dataclass(frozen=True)
class SquareTubeHolePatternSpec:
    seed_x_mm: float
    diameter_mm: float
    count: int
    pitch_mm: float
    offset_mm: float = 0.0
    face: str = "top"  # "top" | "side"
    through_both_walls: bool = True
    policy: str = "preserve_end_margins"  # "preserve_end_margins" | "fixed_pitch"


@dataclass(frozen=True)
class SquareTubeExtraHoleSpec:
    shape: str = "circle"  # "circle" | "slot"
    x_anchor: str = "from_start"  # "from_start" | "from_end" | "center_ratio"
    anchor_offset_mm: float = 50.0
    offset_mm: float = 0.0
    diameter_mm: float = 12.0
    slot_length_mm: float | None = None
    face: str = "top"  # "top" | "side"
    through_both_walls: bool = True


@dataclass(frozen=True)
class ParametricSquareTubeSpec:
    outer_width_mm: float
    outer_height_mm: float
    wall_thickness_mm: float
    length_mm: float
    miter_start_deg: float = 0.0
    miter_end_deg: float = 0.0
    hole_pattern: SquareTubeHolePatternSpec | None = None
    label: str = "参数化方管01"
    configuration_name: str | None = None
    extra_holes: tuple[SquareTubeExtraHoleSpec, ...] = ()


def _resolve_extra_hole_x_mm(eh: SquareTubeExtraHoleSpec, length_mm: float) -> float:
    if eh.x_anchor not in {"from_start", "from_end", "center_ratio"}:
        raise ValueError(f"不支持的方管独立孔定位方式：{eh.x_anchor!r}")
    val = float(eh.anchor_offset_mm)
    if isinstance(eh.anchor_offset_mm, bool) or not math.isfinite(val):
        raise ValueError("独立孔定位参数必须是有限数值")
    if eh.x_anchor == "center_ratio":
        if not (0.0 < val < 1.0):
            raise ValueError(f"center_ratio 比例必须在 (0, 1) 之间，收到 {val!r}")
        return round(length_mm * val, 6)
    if val <= 0.0:
        raise ValueError(f"{eh.x_anchor} 定位边距必须 > 0 mm，收到 {val!r}")
    if eh.x_anchor == "from_end":
        return round(length_mm - val, 6)
    return round(val, 6)


def expand_parametric_tube_spec(pspec: ParametricSquareTubeSpec) -> SquareTubeSpec:
    """将参数化方管规格（含孔阵列规则与独立孔/长圆槽孔）展开并校验为精确的 SquareTubeSpec。"""
    holes: list[SquareTubeHole] = []
    if pspec.hole_pattern is not None:
        hp = pspec.hole_pattern
        if type(hp.count) is not int or hp.count < 2:
            raise ValueError("方管原生线性孔阵列实例数 count 必须是 >= 2 的整数")
        pitch = _positive_number(hp.pitch_mm, "hole_pattern.pitch_mm")
        dia = _positive_number(hp.diameter_mm, "hole_pattern.diameter_mm")
        seed_x = _positive_number(hp.seed_x_mm, "hole_pattern.seed_x_mm")
        if hp.policy not in {"preserve_end_margins", "fixed_pitch"}:
            raise ValueError(f"不支持的方管孔阵列联动策略：{hp.policy!r}")
        for idx in range(hp.count):
            holes.append(
                SquareTubeHole(
                    shape="circle",
                    x_mm=round(seed_x + idx * pitch, 6),
                    offset_mm=float(hp.offset_mm),
                    diameter_mm=dia,
                    face=hp.face,
                    through_both_walls=bool(hp.through_both_walls),
                )
            )
    for eh_idx, eh in enumerate(pspec.extra_holes or (), start=1):
        if eh.shape not in {"circle", "slot"}:
            raise ValueError(f"独立孔 #{eh_idx} 形状 {eh.shape!r} 不支持，仅支持 circle/slot")
        dia = _positive_number(eh.diameter_mm, f"extra_holes[{eh_idx}].diameter_mm")
        x_mm = _resolve_extra_hole_x_mm(eh, float(pspec.length_mm))
        if eh.shape == "slot":
            if eh.slot_length_mm is None:
                raise ValueError(f"独立长圆槽孔 #{eh_idx} 必须填写 slot_length_mm")
            slen = _positive_number(eh.slot_length_mm, f"extra_holes[{eh_idx}].slot_length_mm")
            if slen <= dia + 0.1:
                raise ValueError(f"独立长圆槽孔 #{eh_idx} 总长 ({slen:g}) 必须大于槽宽 ({dia:g})")
            holes.append(
                SquareTubeHole(
                    shape="slot",
                    x_mm=x_mm,
                    offset_mm=float(eh.offset_mm),
                    diameter_mm=dia,
                    slot_length_mm=slen,
                    face=eh.face,
                    through_both_walls=bool(eh.through_both_walls),
                )
            )
        else:
            holes.append(
                SquareTubeHole(
                    shape="circle",
                    x_mm=x_mm,
                    offset_mm=float(eh.offset_mm),
                    diameter_mm=dia,
                    face=eh.face,
                    through_both_walls=bool(eh.through_both_walls),
                )
            )
    return validate_square_tube_spec(
        SquareTubeSpec(
            outer_width_mm=pspec.outer_width_mm,
            outer_height_mm=pspec.outer_height_mm,
            wall_thickness_mm=pspec.wall_thickness_mm,
            length_mm=pspec.length_mm,
            miter_start_deg=pspec.miter_start_deg,
            miter_end_deg=pspec.miter_end_deg,
            holes=tuple(holes),
            label=pspec.label,
        )
    )


def compute_resized_parametric_tube_spec(
    baseline: ParametricSquareTubeSpec,
    *,
    outer_width_mm: float | None = None,
    outer_height_mm: float | None = None,
    wall_thickness_mm: float | None = None,
    length_mm: float | None = None,
    hole_count: int | None = None,
    hole_pitch_mm: float | None = None,
    miter_start_deg: float | None = None,
    miter_end_deg: float | None = None,
) -> ParametricSquareTubeSpec:
    """按已确认策略计算改型后的目标参数化规格，若孔或斜切越界则提前拒绝。"""
    base_expanded = expand_parametric_tube_spec(baseline)
    new_w = float(baseline.outer_width_mm if outer_width_mm is None else outer_width_mm)
    new_h = float(baseline.outer_height_mm if outer_height_mm is None else outer_height_mm)
    new_t = float(baseline.wall_thickness_mm if wall_thickness_mm is None else wall_thickness_mm)
    new_len = float(baseline.length_mm if length_mm is None else length_mm)
    new_ms = float(baseline.miter_start_deg if miter_start_deg is None else miter_start_deg)
    new_me = float(baseline.miter_end_deg if miter_end_deg is None else miter_end_deg)

    new_hp: SquareTubeHolePatternSpec | None = None
    if baseline.hole_pattern is not None:
        hp = baseline.hole_pattern
        cnt = hp.count if hole_count is None else hole_count
        if type(cnt) is not int or cnt < 2:
            raise ValueError("修改后的孔阵列数量必须 >= 2")
        start_margin = hp.seed_x_mm
        end_margin = baseline.length_mm - (hp.seed_x_mm + (hp.count - 1) * hp.pitch_mm)
        if hole_pitch_mm is not None:
            pitch = _positive_number(hole_pitch_mm, "hole_pitch_mm")
            policy = "fixed_pitch"
        elif hp.policy == "preserve_end_margins":
            span = new_len - start_margin - end_margin
            if span <= 0:
                raise ValueError("目标管长不足以维持两端孔边距")
            pitch = span / (cnt - 1)
            policy = "preserve_end_margins"
        else:
            pitch = hp.pitch_mm
            policy = "fixed_pitch"
        new_hp = SquareTubeHolePatternSpec(
            seed_x_mm=start_margin,
            diameter_mm=hp.diameter_mm,
            count=cnt,
            pitch_mm=round(pitch, 6),
            offset_mm=hp.offset_mm,
            face=hp.face,
            through_both_walls=hp.through_both_walls,
            policy=policy,
        )

    elif hole_count is not None or hole_pitch_mm is not None:
        raise ValueError("基线没有孔阵列，不能通过参数修改新增孔特征")

    target = ParametricSquareTubeSpec(
        outer_width_mm=new_w,
        outer_height_mm=new_h,
        wall_thickness_mm=new_t,
        length_mm=new_len,
        miter_start_deg=new_ms,
        miter_end_deg=new_me,
        hole_pattern=new_hp,
        label=baseline.label,
        configuration_name=baseline.configuration_name,
        extra_holes=tuple(baseline.extra_holes or ()),
    )
    # 严格执行几何防呆校验（壁厚、斜切投影、孔与斜切边界净空、孔间距）
    _ = base_expanded
    expand_parametric_tube_spec(target)
    return target


def _edge_endpoints_mm(edge, module) -> list[tuple[float, float, float]]:
    import solidworks_generator as sw

    pts: list[tuple[float, float, float]] = []
    for getter in ("GetStartVertex", "GetEndVertex"):
        v_raw = sw._com_read(edge, getter)
        if v_raw is None:
            continue
        vertex = sw._as_interface(module, v_raw, "IVertex")
        pt = list(sw._com_read(vertex, "GetPoint") or ())
        if len(pt) >= 3:
            pts.append((float(pt[0]) * 1000.0, float(pt[1]) * 1000.0, float(pt[2]) * 1000.0))
    return pts


def inspect_square_tube_features_native(model, module) -> dict[str, Any]:
    """从 SolidWorks 零件 B-Rep 拓扑面、草图约束、方程式与线性阵列定义做真实特征级读回。

    读回内容包含：
    - 外宽、外高、实测壁厚（内外腔平面间距）、总长、实体体积；
    - 始端与末端真实端面倾角及正负朝向符号（区分 +45° 与 -45°）；
    - 每个圆孔/矩孔的所在面（top/side）、轴向中心 x_mm、横向偏移 offset_mm、孔径或长宽、穿透壁数（单壁 vs 双壁）及单壁侧符号；
    - 各草图 GetConstrainedStatus()、方程式列表与 LPattern 实例数/间距。
    """
    import solidworks_generator as sw
    from native_hole_patterns import read_pattern

    part = sw._as_interface(module, model, "IPartDoc")
    bodies = part.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
    if len(bodies) != 1:
        raise RuntimeError(f"方管特征读回要求单一实体，实际实体数={len(bodies)}")
    body = sw._as_interface(module, bodies[0], "IBody2")
    raw_faces = body.GetFaces() or ()
    if not raw_faces:
        raise RuntimeError("方管实体无可用拓扑面")

    face_boxes_mm: list[list[float]] = []
    x_planes: list[tuple[float, list[float]]] = []
    y_planes: list[tuple[float, list[float]]] = []
    end_planes: list[dict[str, Any]] = []
    cyl_hits: list[dict[str, Any]] = []
    rect_cut_planes: list[dict[str, Any]] = []

    for f_raw in raw_faces:
        face = sw._as_interface(module, f_raw, "IFace2")
        fbox = [float(v) * 1000.0 for v in face.GetBox()]
        face_boxes_mm.append(fbox)
        surf = sw._as_interface(module, face.GetSurface(), "ISurface")

        if surf.IsCylinder():
            c_params = list(surf.CylinderParams)
            ox, oy, oz = float(c_params[0]) * 1000.0, float(c_params[1]) * 1000.0, float(c_params[2]) * 1000.0
            ax, ay, az = float(c_params[3]), float(c_params[4]), float(c_params[5])
            radius_mm = abs(float(c_params[6])) * 1000.0
            cyl_hits.append(
                {
                    "origin_mm": (ox, oy, oz),
                    "axis": (ax, ay, az),
                    "diameter_mm": round(radius_mm * 2.0, 4),
                    "box_mm": fbox,
                }
            )
            continue

        if surf.IsPlane():
            p_params = list(surf.PlaneParams)
            nx, ny, nz = float(p_params[0]), float(p_params[1]), float(p_params[2])
            px, py, pz = float(p_params[3]) * 1000.0, float(p_params[4]) * 1000.0, float(p_params[5]) * 1000.0
            norm_len = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
            nx, ny, nz = nx / norm_len, ny / norm_len, nz / norm_len

            if abs(nx) > 0.999 and abs(ny) < 1e-3 and abs(nz) < 1e-3:
                x_planes.append((px, fbox))
            elif abs(ny) > 0.999 and abs(nx) < 1e-3 and abs(nz) < 1e-3:
                y_planes.append((py, fbox))
            elif abs(nz) > 0.05 and abs(nx) < 1e-3:
                # 可能是端部平切面或斜切面，收集顶点坐标以精确判定端面倾角与符号
                v_pts: list[tuple[float, float, float]] = []
                for e_raw in face.GetEdges() or ():
                    edge = sw._as_interface(module, e_raw, "IEdge")
                    v_pts.extend(_edge_endpoints_mm(edge, module))
                end_planes.append(
                    {
                        "normal": (nx, ny, nz),
                        "root_mm": (px, py, pz),
                        "box_mm": fbox,
                        "vertices_mm": v_pts,
                    }
                )
            else:
                rect_cut_planes.append({"normal": (nx, ny, nz), "box_mm": fbox})

    all_x0 = min(b[0] for b in face_boxes_mm)
    all_y0 = min(b[1] for b in face_boxes_mm)
    all_z0 = min(b[2] for b in face_boxes_mm)
    all_x1 = max(b[3] for b in face_boxes_mm)
    all_y1 = max(b[4] for b in face_boxes_mm)
    all_z1 = max(b[5] for b in face_boxes_mm)

    outer_w = round(all_x1 - all_x0, 4)
    outer_h = round(all_y1 - all_y0, 4)
    length_mm = round(all_z1 - all_z0, 4)
    z_sign = 1.0 if abs(all_z1 - length_mm) <= abs(all_z0 + length_mm) else -1.0

    def to_axial(z_val: float) -> float:
        return z_val if z_sign > 0 else -z_val

    # 从内外侧壁平面坐标提取真实壁厚（过滤仅属于长圆槽侧壁的局部短平面）
    min_wall_span = max(20.0, 0.35 * length_mm)
    long_x = [px for px, fb in x_planes if abs(px) > 0.1 and (fb[5] - fb[2]) >= min_wall_span]
    long_y = [py for py, fb in y_planes if abs(py) > 0.1 and (fb[5] - fb[2]) >= min_wall_span]
    pos_x = sorted({round(abs(x), 3) for x in (long_x or [px for px, _ in x_planes if abs(px) > 0.1])})
    pos_y = sorted({round(abs(y), 3) for y in (long_y or [py for py, _ in y_planes if abs(py) > 0.1])})
    wall_x = round(pos_x[-1] - pos_x[0], 4) if len(pos_x) >= 2 else None
    wall_y = round(pos_y[-1] - pos_y[0], 4) if len(pos_y) >= 2 else None
    wall_t = wall_x if wall_x is not None else wall_y

    # 识别始端 (axial ≈ 0) 与末端 (axial ≈ length_mm) 端面角度与正负朝向
    # 排除内部矩形孔的轴向短切面：端面在 Y 方向跨度覆盖整根方管高度 (~ outer_h)
    true_end_faces = [
        ep
        for ep in end_planes
        if (ep["box_mm"][4] - ep["box_mm"][1]) >= outer_h - 0.5
        and (ep["box_mm"][3] - ep["box_mm"][0]) >= outer_w - 0.5
    ]
    if len(true_end_faces) < 2:
        raise RuntimeError(f"未能完整识别方管两端端面（检出 {len(true_end_faces)} 个）")

    true_end_faces.sort(
        key=lambda ep: min(to_axial(ep["box_mm"][2]), to_axial(ep["box_mm"][5]))
    )
    start_ep = true_end_faces[0]
    end_ep = true_end_faces[-1]

    def _compute_end_miter_deg(ep: dict[str, Any], *, is_end: bool) -> float:
        verts = ep["vertices_mm"]
        if not verts:
            return 0.0
        ys = [v[1] for v in verts]
        y_lo, y_hi = min(ys), max(ys)
        if y_hi - y_lo <= 1.0:
            return 0.0
        top_ax = [to_axial(v[2]) for v in verts if abs(v[1] - y_hi) <= 0.4]
        bot_ax = [to_axial(v[2]) for v in verts if abs(v[1] - y_lo) <= 0.4]
        if not top_ax or not bot_ax:
            return 0.0
        z_top = sum(top_ax) / len(top_ax)
        z_bot = sum(bot_ax) / len(bot_ax)
        # 始端：deg > 0 保留 +Y 顶边 (z_top=0) 切除 -Y 底边 (z_bot=+dz) -> atan2(z_bot - z_top, H)
        # 末端：deg > 0 保留 +Y 顶边 (z_top=L) 切除 -Y 底边 (z_bot=L-dz) -> atan2(z_top - z_bot, H)
        delta_ax = (z_top - z_bot) if is_end else (z_bot - z_top)
        deg = round(math.degrees(math.atan2(delta_ax, y_hi - y_lo)), 3)
        return 0.0 if abs(deg) < 0.05 else deg

    miter_start_deg = _compute_end_miter_deg(start_ep, is_end=False)
    miter_end_deg = _compute_end_miter_deg(end_ep, is_end=True)

    # 聚合圆孔与长圆槽孔特征读回：
    # - 完整圆柱面：轴向包围盒跨度 ≈ 直径 (>= 0.8 * dia) 且圆柱轴心位于包围盒 Z 中点
    # - 槽孔半圆柱端面：轴向包围盒跨度 ≈ 半径 (< 0.75 * dia)，按同面/同壁侧/同偏移/同径成对还原为 slot
    grouped_circles: dict[tuple[str, float, float, float], set[str]] = {}
    semi_buckets: dict[tuple[str, str, float, float], list[tuple[float, float, float]]] = {}
    for ch in cyl_hits:
        ax, ay, az = ch["axis"]
        ox, oy, oz = ch["origin_mm"]
        fbox = ch["box_mm"]
        dia_mm = float(ch["diameter_mm"])
        if abs(ay) > 0.99:
            face_name = "top"
            axial_pos = round(to_axial(oz), 2)
            trans_off = round(ox, 2)
            wall_side = "+Y" if (fbox[1] + fbox[4]) * 0.5 >= 0.0 else "-Y"
        elif abs(ax) > 0.99:
            face_name = "side"
            axial_pos = round(to_axial(oz), 2)
            trans_off = round(oy, 2)
            wall_side = "+X" if (fbox[0] + fbox[3]) * 0.5 >= 0.0 else "-X"
        else:
            continue
        z_span = abs(fbox[5] - fbox[2])
        is_semi = z_span < 0.75 * dia_mm
        if not is_semi:
            key = (face_name, axial_pos, trans_off, round(dia_mm, 2))
            grouped_circles.setdefault(key, set()).add(wall_side)
        else:
            semi_buckets.setdefault((face_name, wall_side, trans_off, round(dia_mm, 2)), []).append(
                (axial_pos, fbox[2], fbox[5])
            )

    grouped_slots: dict[tuple[str, float, float, float, float], set[str]] = {}
    for (face_name, wall_side, trans_off, dia_mm), items in semi_buckets.items():
        items.sort(key=lambda it: it[0])
        idx_s = 0
        while idx_s + 1 < len(items):
            ax_a = items[idx_s][0]
            ax_b = items[idx_s + 1][0]
            if abs(ax_b - ax_a) <= 0.2:
                idx_s += 1
                continue
            slot_x = round((ax_a + ax_b) * 0.5, 2)
            slot_len = round(abs(ax_b - ax_a) + dia_mm, 2)
            grouped_slots.setdefault((face_name, slot_x, trans_off, dia_mm, slot_len), set()).add(wall_side)
            idx_s += 2

    holes_readback: list[dict[str, Any]] = []
    for (face_name, axial_pos, trans_off, dia_mm), sides in sorted(
        grouped_circles.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])
    ):
        holes_readback.append(
            {
                "shape": "circle",
                "face": face_name,
                "x_mm": axial_pos,
                "offset_mm": trans_off,
                "diameter_mm": dia_mm,
                "pierced_walls": len(sides),
                "wall_sides": sorted(sides),
                "through_both_walls": len(sides) >= 2,
            }
        )
    for (face_name, slot_x, trans_off, dia_mm, slot_len), sides in sorted(
        grouped_slots.items(), key=lambda item: (item[0][1], item[0][0], item[0][2])
    ):
        holes_readback.append(
            {
                "shape": "slot",
                "face": face_name,
                "x_mm": slot_x,
                "offset_mm": trans_off,
                "diameter_mm": dia_mm,
                "slot_length_mm": slot_len,
                "pierced_walls": len(sides),
                "wall_sides": sorted(sides),
                "through_both_walls": len(sides) >= 2,
            }
        )
    holes_readback.sort(key=lambda item: (float(item["x_mm"]), str(item["face"]), str(item["shape"])))

    # 读取草图约束状态与线性阵列特征
    sketch_constraints: dict[str, int] = {}
    linear_patterns: list[dict[str, Any]] = []
    feature_names: list[str] = []
    for feat in sw._features(model, module):
        f_type = str(sw._com_read(feat, "GetTypeName2"))
        f_name = str(feat.Name)
        feature_names.append(f_name)
        if f_type == "ProfileFeature":
            try:
                sk = sw._as_interface(module, feat.GetSpecificFeature2(), "ISketch")
                sketch_constraints[f_name] = int(sw._com_read(sk, "GetConstrainedStatus"))
            except Exception:
                pass
        elif f_type == "LPattern":
            obs = read_pattern(feat, model, module)
            linear_patterns.append({"feature_name": f_name, **obs})

    # 读取方程式列表
    equations: list[str] = []
    try:
        eq_mgr = sw._as_interface(module, sw._com_read(model, "GetEquationMgr"), "IEquationMgr")
        eq_count = int(sw._com_read(eq_mgr, "GetCount") or 0)
        for i in range(eq_count):
            equations.append(str(eq_mgr.Equation(i)))
    except Exception:
        pass

    return {
        "outer_width_mm": outer_w,
        "outer_height_mm": outer_h,
        "wall_thickness_mm": wall_t,
        "length_mm": length_mm,
        "volume_mm3": round(_read_volume_mm3(model), 3),
        "miter_start_deg": miter_start_deg,
        "miter_end_deg": miter_end_deg,
        "holes": holes_readback,
        "sketch_constraints": sketch_constraints,
        "equations": equations,
        "linear_patterns": linear_patterns,
        "feature_names": feature_names,
    }


def compare_square_tube_readback(expected: SquareTubeSpec, observed: dict[str, Any]) -> dict[str, Any]:
    """将 B-Rep 特征级读回结果与计划规格逐项比对，拦截同包络同体积的孔位/孔面/单双壁/斜切反例。"""
    spec = validate_square_tube_spec(expected)
    mismatches: list[str] = []

    for field, exp_val, tol in (
        ("outer_width_mm", spec.outer_width_mm, 0.15),
        ("outer_height_mm", spec.outer_height_mm, 0.15),
        ("wall_thickness_mm", spec.wall_thickness_mm, 0.15),
        ("length_mm", spec.length_mm, 0.15),
        ("miter_start_deg", spec.miter_start_deg, 0.35),
        ("miter_end_deg", spec.miter_end_deg, 0.35),
    ):
        act_val = observed.get(field)
        if act_val is None or not math.isclose(float(act_val), float(exp_val), abs_tol=tol):
            mismatches.append(f"{field} 不匹配：期望 {exp_val!r}，实测 {act_val!r}")

    exp_vol = expected_tube_volume_mm3(spec)
    act_vol = float(observed.get("volume_mm3") or 0.0)
    if abs(act_vol - exp_vol) > max(60.0, 0.025 * exp_vol):
        mismatches.append(f"volume_mm3 不匹配：期望 {exp_vol:.1f}，实测 {act_vol:.1f}")

    exp_circles = [h for h in spec.holes if h.shape == "circle"]
    obs_circles = [h for h in observed.get("holes", ()) if h.get("shape") == "circle"]
    if len(exp_circles) != len(obs_circles):
        mismatches.append(f"圆孔数量不匹配：期望 {len(exp_circles)}，实测 {len(obs_circles)}")
    else:
        unmatched = list(obs_circles)
        for idx, eh in enumerate(exp_circles, start=1):
            found_i = next(
                (
                    i
                    for i, oh in enumerate(unmatched)
                    if oh["face"] == eh.face
                    and bool(oh["through_both_walls"]) is bool(eh.through_both_walls)
                    and math.isclose(float(oh["x_mm"]), eh.x_mm, abs_tol=0.25)
                    and math.isclose(float(oh["offset_mm"]), eh.offset_mm, abs_tol=0.25)
                    and math.isclose(float(oh["diameter_mm"]), eh.diameter_mm, abs_tol=0.2)
                ),
                None,
            )
            if found_i is None:
                mismatches.append(
                    f"圆孔 #{idx} 未匹配到实测特征：期望(face={eh.face}, x={eh.x_mm:g}, off={eh.offset_mm:g}, "
                    f"d={eh.diameter_mm:g}, both={eh.through_both_walls})，当前剩余实测={unmatched}"
                )
            else:
                unmatched.pop(found_i)

    exp_slots = [h for h in spec.holes if h.shape == "slot"]
    obs_slots = [h for h in observed.get("holes", ()) if h.get("shape") == "slot"]
    if len(exp_slots) != len(obs_slots):
        mismatches.append(f"长圆槽孔数量不匹配：期望 {len(exp_slots)}，实测 {len(obs_slots)}")
    else:
        unmatched_slots = list(obs_slots)
        for idx, sh in enumerate(exp_slots, start=1):
            found_i = next(
                (
                    i
                    for i, oh in enumerate(unmatched_slots)
                    if oh["face"] == sh.face
                    and bool(oh["through_both_walls"]) is bool(sh.through_both_walls)
                    and math.isclose(float(oh["x_mm"]), sh.x_mm, abs_tol=0.35)
                    and math.isclose(float(oh["offset_mm"]), sh.offset_mm, abs_tol=0.25)
                    and math.isclose(float(oh["diameter_mm"]), sh.diameter_mm, abs_tol=0.2)
                    and math.isclose(float(oh.get("slot_length_mm") or 0.0), sh.slot_length_mm, abs_tol=0.35)
                ),
                None,
            )
            if found_i is None:
                mismatches.append(
                    f"长圆槽孔 #{idx} 未匹配到实测特征：期望(face={sh.face}, x={sh.x_mm:g}, off={sh.offset_mm:g}, "
                    f"w={sh.diameter_mm:g}, L={sh.slot_length_mm:g}, both={sh.through_both_walls})，当前剩余实测={unmatched_slots}"
                )
            else:
                unmatched_slots.pop(found_i)

    return {
        "matched": len(mismatches) == 0,
        "mismatches": mismatches,
        "expected_volume_mm3": round(exp_vol, 3),
        "observed_volume_mm3": round(act_vol, 3),
        "feature_geometry_verified": len(mismatches) == 0,
        "production_approved": False,
    }


def inspect_saved_square_tube_native(part_path: str | Path, expected: SquareTubeSpec | None = None, *, expected_configuration: str | None = None) -> dict[str, Any]:
    """在当前独占 SolidWorks STA 会话中重开已保存的方管零件并执行特征级 B-Rep 核验。"""
    import pythoncom
    import win32com.client
    import solidworks_generator as sw
    from sw_session import close_owned_document, require_model_write, run_on_task_sta, on_task_sta

    path = Path(part_path).expanduser().resolve(strict=True)
    if not on_task_sta():
        return run_on_task_sta(
            lambda: inspect_saved_square_tube_native(path, expected, expected_configuration=expected_configuration),
            timeout=300,
            task_name="inspect_saved_square_tube_native",
        )

    lease = require_model_write()
    apartment_owned = bool(getattr(lease, "com_initialized", False))
    if not apartment_owned:
        pythoncom.CoInitialize()
    app = None
    title = None
    try:
        raw_app, _ = sw._connect_task_solidworks(lease, win32com, pythoncom)
        module = sw.ensure_solidworks_typelib()
        app = sw._as_interface(module, raw_app, "ISldWorks")
        lease.note_bound_application(app)
        if path.name in lease.owned_docs:
            close_owned_document(lease, app, path.name)
        opened = app.OpenDoc6(str(path), 1, 1, "", 0, 0)
        raw_doc = opened[0] if isinstance(opened, tuple) else opened
        if raw_doc is None:
            raise RuntimeError(f"无法打开方管零件进行特征级读回：{path}")
        model = sw._as_interface(module, raw_doc, "IModelDoc2")
        title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(title, handle_id=id(model))
        if not sw._com_read(model, "EditRebuild3"):
            raise RuntimeError("方管重开重建失败")
        configuration = str(model.ConfigurationManager.ActiveConfiguration.Name)
        if expected_configuration is not None and configuration != expected_configuration:
            raise ValueError("方管保存重开配置与绑定配置不一致")
        observed = inspect_square_tube_features_native(model, module)
        comparison = compare_square_tube_readback(expected, observed) if expected is not None else None
        if comparison is not None and not comparison["matched"]:
            raise ValueError("方管特征级几何读回与计划不一致：" + "；".join(comparison["mismatches"]))
        return {
            "path": str(path),
            "configuration": configuration,
            "observed": observed,
            "comparison": comparison,
            "production_approved": False,
        }
    finally:
        try:
            if title and app is not None and title in lease.owned_docs:
                close_owned_document(lease, app, title)
        finally:
            if not apartment_owned:
                pythoncom.CoUninitialize()


def _require_driving_dimension(dimension) -> None:
    """A reference/driven dimension cannot be the target of a CAD equation."""
    if dimension is None:
        raise ValueError("方管方程引用的尺寸不存在")
    if int(dimension.DrivenState) != 2:  # swDimensionDriving, SW2025 type library
        raise ValueError(f"方管方程目标必须是驱动尺寸：{dimension.FullName}")


def _verify_save_result(result) -> int:
    """Early-bound Save3 returns (saved, errors, warnings), not one boolean."""
    if not isinstance(result, tuple) or len(result) != 3:
        raise RuntimeError("方管保存未返回完整的成功状态/错误码/警告码")
    saved, errors, warnings = result
    if saved is not True or type(errors) is not int or errors != 0:
        raise RuntimeError(f"方管保存失败：saved={saved!r}, errors={errors!r}")
    if type(warnings) is not int or warnings < 0:
        raise RuntimeError("方管保存警告码无效")
    return warnings


def _constrain_centered_double_rect(model, module, w_mm: float, h_mm: float, t_mm: float) -> dict[str, str]:
    """在激活草图中绘制外环 W×H 与内环 (W-2t)×(H-2t)，添加驱动尺寸与原点定位尺寸并完全定义草图。"""
    import solidworks_generator as sw
    from native_plate_equations import _origin

    sk_mgr = sw._as_interface(module, model.SketchManager, "ISketchManager")
    sketch = sw._as_interface(module, sk_mgr.ActiveSketch, "ISketch")
    math_util = sw._as_interface(module, model.GetMathUtility() if hasattr(model, "GetMathUtility") else None, "IMathUtility") if hasattr(model, "GetMathUtility") else None

    # 直接在草图 2D 坐标系关于原点对称绘制内外矩形（XY 基准面原点即 (0,0)）
    iw_mm = w_mm - 2.0 * t_mm
    ih_mm = h_mm - 2.0 * t_mm

    prev_db = sk_mgr.AddToDB
    sk_mgr.AddToDB = True
    try:
        def rectangle_lines(width, height):
            x, y = width / 2000.0, height / 2000.0
            points = [(-x, -y), (x, -y), (x, y), (-x, y)]
            lines = [sk_mgr.CreateLine(a[0], a[1], 0., b[0], b[1], 0.)
                     for a, b in zip(points, points[1:] + points[:1])]
            if any(line is None for line in lines):
                raise sw.SolidWorksGenerationError("方管参数化双矩形截面草图创建失败")
            return lines
        # CreateCornerRectangle can infer a square Equal relation even with
        # AddToDB enabled. Draw explicit lines to keep width and height free.
        outer_segs = rectangle_lines(w_mm, h_mm)
        inner_segs = rectangle_lines(iw_mm, ih_mm)
    finally:
        sk_mgr.AddToDB = prev_db

    # Define only the intended rectangle geometry. Broad automatic inference
    # can make the height driven, invalidating independent W/H equations.
    for segments in (outer_segs, inner_segs):
        for raw in segments:
            line = sw._as_interface(module, raw, "ISketchLine")
            start = sw._as_interface(module, sw._com_read(line, "GetStartPoint2"), "ISketchPoint")
            end = sw._as_interface(module, sw._com_read(line, "GetEndPoint2"), "ISketchPoint")
            horizontal = abs(float(start.Y) - float(end.Y)) < 1e-9
            model.ClearSelection2(True)
            if not sw._as_interface(module, raw, "ISketchSegment").Select4(False, None):
                raise RuntimeError("无法选择矩形边添加几何约束")
            model.SketchAddConstraints("sgHORIZONTAL2D" if horizontal else "sgVERTICAL2D")
        for index, raw in enumerate(segments):
            first = sw._as_interface(module, raw, "ISketchLine")
            second = sw._as_interface(module, segments[(index + 1) % len(segments)], "ISketchLine")
            end = sw._as_interface(module, sw._com_read(first, "GetEndPoint2"), "ISketchPoint")
            start = sw._as_interface(module, sw._com_read(second, "GetStartPoint2"), "ISketchPoint")
            model.ClearSelection2(True)
            end.Select4(False, None)
            start.Select4(True, None)
            model.SketchAddConstraints("sgCOINCIDENT")

    def _classify_rect_lines(seg_tuple):
        horiz, vert = [], []
        pts = []
        for s_raw in seg_tuple:
            line = sw._as_interface(module, s_raw, "ISketchLine")
            p0 = sw._as_interface(module, sw._com_read(line, "GetStartPoint2"), "ISketchPoint")
            p1 = sw._as_interface(module, sw._com_read(line, "GetEndPoint2"), "ISketchPoint")
            c0 = (float(p0.X), float(p0.Y))
            c1 = (float(p1.X), float(p1.Y))
            pts.extend([(p0, c0), (p1, c1)])
            if abs(c0[1] - c1[1]) < 1e-9:
                horiz.append(s_raw)
            elif abs(c0[0] - c1[0]) < 1e-9:
                vert.append(s_raw)
        min_pt = min(pts, key=lambda item: (round(item[1][0], 7), round(item[1][1], 7)))
        return horiz[0], vert[0], min_pt

    def _dim_segment(seg_raw, tx: float, ty: float) -> str:
        model.ClearSelection2(True)
        if not sw._as_interface(module, seg_raw, "ISketchSegment").Select4(False, None):
            raise RuntimeError("无法选择方管截面草图边添加尺寸")
        disp = model.AddDimension2(tx, ty, 0.0)
        if disp is None:
            raise RuntimeError("方管截面驱动尺寸创建失败")
        dim = sw._as_interface(module, sw._as_interface(module, disp, "IDisplayDimension").GetDimension2(0), "IDimension")
        _require_driving_dimension(dim)
        return "@".join(str(dim.FullName).split("@")[:2])

    def _dim_datum_point(pt_info, label_offset: float) -> tuple[str, str]:
        pt_obj, (px, py) = pt_info
        names_pair = []
        for method_name in ("AddHorizontalDimension2", "AddVerticalDimension2"):
            model.ClearSelection2(True)
            if not pt_obj.Select4(False, None):
                raise RuntimeError("无法选中矩形左下角基准点")
            _origin(model, module, append=True, mark=0)
            disp = getattr(model, method_name)(px * 0.5 + label_offset, py * 0.5 + label_offset, 0.0)
            if disp is None:
                raise RuntimeError(f"方管截面定位尺寸 {method_name} 创建失败")
            dim = sw._as_interface(module, sw._as_interface(module, disp, "IDisplayDimension").GetDimension2(0), "IDimension")
            _require_driving_dimension(dim)
            names_pair.append("@".join(str(dim.FullName).split("@")[:2]))
        return names_pair[0], names_pair[1]

    oh_seg, ov_seg, o_min = _classify_rect_lines(outer_segs)
    ih_seg, iv_seg, i_min = _classify_rect_lines(inner_segs)

    dims = {
        "outer_w": _dim_segment(oh_seg, 0.0, -h_mm / 1000.0),
        "outer_h": _dim_segment(ov_seg, -w_mm / 1000.0, 0.0),
        "inner_w": _dim_segment(ih_seg, 0.0, -ih_mm / 1500.0),
        "inner_h": _dim_segment(iv_seg, -iw_mm / 1500.0, 0.0),
    }
    dims["outer_dx"], dims["outer_dy"] = _dim_datum_point(o_min, -0.01)
    dims["inner_dx"], dims["inner_dy"] = _dim_datum_point(i_min, 0.01)
    if int(sw._com_read(sketch, "GetConstrainedStatus")) != 3:
        model.ClearSelection2(True)
        _origin(model, module)
        # Only horizontal, vertical and coincident relations. Never Equal,
        # which would silently turn the independent height into a reference.
        sk_mgr.FullyDefineSketch(True, True, 2 | 4 | 512, True, 1, None, 1, None, 1, 1)
        model.ClearSelection2(True)
    if int(sw._com_read(sketch, "GetConstrainedStatus")) != 3:
        raise RuntimeError(f"方管截面草图未能达到完全定义状态：{sw._com_read(sketch, 'GetConstrainedStatus')}")
    for name in dims.values():
        _require_driving_dimension(model.Parameter(name))
    return dims


def create_parametric_square_tube_native(
    pspec: ParametricSquareTubeSpec,
    output_path: str | Path,
) -> dict[str, Any]:
    """创建带全定义草图、原生方程式与原生孔线性阵列的方管零件，支持后续原地参数联动改型。"""
    import pythoncom
    import win32com.client
    import solidworks_generator as sw
    import sw_session as session
    from native_hole_patterns import _select_direction, read_pattern
    from native_plate_equations import _origin, _unique_dimension, dimension_rows, fully_define_owned_sketch
    from part_verification import apply_part_configuration_name, assert_native_save
    from ql5050px.drawing_details import edge_catalog
    from turned_part import _feature_cut, _select_sketch

    expanded = expand_parametric_tube_spec(pspec)
    output = Path(output_path).expanduser().resolve()
    if output.exists():
        raise FileExistsError(f"输出文件已存在：{output}")

    if not session.on_task_sta():
        return session.run_on_task_sta(
            lambda: create_parametric_square_tube_native(pspec, output),
            timeout=session.SW_SESSION_CALL_TIMEOUT_SEC,
            task_name="create_parametric_square_tube_native",
        )

    lease = session.require_model_write()
    com_initialized = False
    typed_sw = None
    document_title = None
    input_dimension_pref: bool | None = None
    try:
        if not getattr(lease, "com_initialized", False):
            pythoncom.CoInitialize()
            com_initialized = True
        raw_sw, _ = sw._connect_task_solidworks(lease, win32com, pythoncom)
        module = sw.ensure_solidworks_typelib()
        typed_sw = sw._as_interface(module, raw_sw, "ISldWorks")
        lease.note_bound_application(typed_sw)
        sw._set_sw_automation_mode(typed_sw, True)
        # swconst.tlb SW2025: swInputDimValOnCreate = 10；创建草图驱动尺寸前必须关闭弹窗阻塞，退出时恢复
        input_dimension_pref = bool(typed_sw.GetUserPreferenceToggle(10))
        typed_sw.SetUserPreferenceToggle(10, False)

        tpl = typed_sw.GetUserPreferenceStringValue(sw.SW_DEFAULT_TEMPLATE_PART)
        if not tpl or not Path(tpl).is_file():
            tpl = str(Path(r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2025\templates\gb_part.prtdot"))
        raw_model = typed_sw.NewDocument(tpl, 0, 0.0, 0.0)
        if raw_model is None:
            raise sw.SolidWorksGenerationError("未能新建参数化方管零件文档")
        model = sw._as_interface(module, raw_model, "IModelDoc2")
        document_title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(document_title, handle_id=id(raw_model))

        feat_mgr = sw._as_interface(module, model.FeatureManager, "IFeatureManager")
        sk_mgr = sw._as_interface(module, model.SketchManager, "ISketchManager")
        math_util = sw._as_interface(module, typed_sw.GetMathUtility(), "IMathUtility")
        planes = _resolve_standard_planes(model, module)

        # 1. 创建全约束截面草图与拉伸基体
        known_sk = {
            str(f.Name)
            for f in sw._features(model, module)
            if str(sw._com_read(f, "GetTypeName2")) == "ProfileFeature"
        }
        model.ClearSelection2(True)
        sw._as_interface(module, planes["xy"], "IEntity").Select4(False, None)
        sk_mgr.InsertSketch(True)
        sec_dims = _constrain_centered_double_rect(
            model,
            module,
            pspec.outer_width_mm,
            pspec.outer_height_mm,
            pspec.wall_thickness_mm,
        )
        sk_mgr.InsertSketch(True)
        sec_feat = sw._latest_profile_sketch(model, module, known_sk)
        sec_feat.Name = "方管截面草图"
        sec_dims = {k: f"{v.split('@')[0]}@{sec_feat.Name}" for k, v in sec_dims.items()}

        model.ClearSelection2(True)
        sw._as_interface(module, sec_feat, "IEntity").Select4(False, None)
        boss = feat_mgr.FeatureExtrusion3(
            True, False, False, sw.SW_END_CONDITION_BLIND, 0, pspec.length_mm / 1000.0, 0.0,
            False, False, False, False, 0.0, 0.0, False, False, False, False, True, True, True,
            sw.SW_START_CONDITION_SKETCH_PLANE, 0.0, False,
        )
        if boss is None:
            raise sw.SolidWorksGenerationError("参数化方管基体拉伸失败")
        boss_feat = sw._as_interface(module, boss, "IFeature")
        boss_feat.Name = "方管拉伸基体"
        model.EditRebuild3()
        boss_rows = dimension_rows(boss_feat, module)
        length_dim = _unique_dimension(boss_rows, pspec.length_mm)

        _, box = _read_solid_body_box_mm(model, module)
        z_sign = 1.0 if abs(box[5] - pspec.length_mm) <= abs(box[2] + pspec.length_mm) else -1.0

        # 2. 种子圆孔（全约束草图）+ 原生线性阵列 LPattern
        pattern_dim_info: dict[str, Any] = {}
        if pspec.hole_pattern is not None:
            hp = pspec.hole_pattern
            plane_key = "xz" if hp.face == "top" else "yz"
            known_sk = {
                str(f.Name)
                for f in sw._features(model, module)
                if str(sw._com_read(f, "GetTypeName2")) == "ProfileFeature"
            }
            model.ClearSelection2(True)
            sw._as_interface(module, planes[plane_key], "IEntity").Select4(False, None)
            sk_mgr.InsertSketch(True)
            active_sk = sw._as_interface(module, sk_mgr.ActiveSketch, "ISketch")
            center_3d = (
                (hp.offset_mm, 0.0, z_sign * hp.seed_x_mm)
                if hp.face == "top"
                else (0.0, hp.offset_mm, z_sign * hp.seed_x_mm)
            )
            cx, cy = _model_to_sketch_xy(math_util, active_sk, center_3d)
            origin_2d = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, 0.0))
            unit_z_2d = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, z_sign * 100.0))
            axial_is_x = abs(unit_z_2d[0] - origin_2d[0]) >= abs(unit_z_2d[1] - origin_2d[1])

            prev_db = sk_mgr.AddToDB
            sk_mgr.AddToDB = True
            try:
                circ_seg = sk_mgr.CreateCircleByRadius(cx, cy, 0.0, (hp.diameter_mm / 2.0) / 1000.0)
                if circ_seg is None:
                    raise sw.SolidWorksGenerationError("种子孔圆草图创建失败")
            finally:
                sk_mgr.AddToDB = prev_db

            model.ClearSelection2(True)
            sw._as_interface(module, circ_seg, "ISketchSegment").Select4(False, None)
            d_disp = model.AddDimension2(cx + 0.015, cy + 0.015, 0.0)
            hole_dia_dim = "@".join(
                str(sw._as_interface(module, sw._as_interface(module, d_disp, "IDisplayDimension").GetDimension2(0), "IDimension").FullName).split("@")[:2]
            )

            arc_obj = sw._as_interface(module, circ_seg, "ISketchArc")
            ctr_pt = sw._as_interface(module, sw._com_read(arc_obj, "GetCenterPoint2"), "ISketchPoint")
            axial_method = "AddHorizontalDimension2" if axial_is_x else "AddVerticalDimension2"
            trans_method = "AddVerticalDimension2" if axial_is_x else "AddHorizontalDimension2"

            model.ClearSelection2(True)
            ctr_pt.Select4(False, None)
            _origin(model, module, append=True, mark=0)
            ax_disp = getattr(model, axial_method)(cx * 0.5, cy * 0.5, 0.0)
            seed_axial_dim = "@".join(
                str(sw._as_interface(module, sw._as_interface(module, ax_disp, "IDisplayDimension").GetDimension2(0), "IDimension").FullName).split("@")[:2]
            )
            if abs(hp.offset_mm) > 1e-6:
                model.ClearSelection2(True)
                ctr_pt.Select4(False, None)
                _origin(model, module, append=True, mark=0)
                getattr(model, trans_method)(cx * 0.5 + 0.01, cy * 0.5 + 0.01, 0.0)
            else:
                # 偏移为 0 时用重合/水平或竖直几何关系将圆心锁在管中轴线上
                model.ClearSelection2(True)
                ctr_pt.Select4(False, None)
                _origin(model, module, append=True, mark=0)
                rel = "sgVERTICAL2D" if axial_is_x else "sgHORIZONTAL2D"
                model.SketchAddConstraints(rel)

            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                fully_define_owned_sketch(model, module)
            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                raise sw.SolidWorksGenerationError("种子孔草图未达到完全定义状态")
            sk_mgr.InsertSketch(True)
            hole_sk_feat = sw._latest_profile_sketch(model, module, known_sk)
            hole_sk_feat.Name = "种子孔草图"
            hole_dia_dim = f"{hole_dia_dim.split('@')[0]}@{hole_sk_feat.Name}"
            seed_axial_dim = f"{seed_axial_dim.split('@')[0]}@{hole_sk_feat.Name}"

            _select_sketch(model, module, hole_sk_feat)
            if hp.through_both_walls:
                seed_cut_raw, detail = _feature_cut(
                    feat_mgr,
                    sd=False, flip=False, reverse=False,
                    end1=sw.SW_END_CONDITION_THROUGH_ALL, end2=sw.SW_END_CONDITION_THROUGH_ALL,
                    d1=0.0, d2=0.0, t0=sw.SW_START_CONDITION_SKETCH_PLANE, offset=0.0, flip_start=False,
                )
            else:
                span_m = ((pspec.outer_height_mm if hp.face == "top" else pspec.outer_width_mm) * 0.65) / 1000.0
                seed_cut_raw, detail = _feature_cut(
                    feat_mgr,
                    sd=True, flip=False, reverse=False,
                    end1=sw.SW_END_CONDITION_BLIND, end2=0,
                    d1=span_m, d2=0.0, t0=sw.SW_START_CONDITION_SKETCH_PLANE, offset=0.0, flip_start=False,
                )
            if seed_cut_raw is None:
                raise sw.SolidWorksGenerationError(f"种子孔切除失败：{detail}")
            seed_cut_feat = sw._as_interface(module, seed_cut_raw, "IFeature")
            seed_cut_feat.Name = "种子孔切除"
            model.EditRebuild3()

            # 创建沿 Z 轴纵向直边的原生线性阵列 FeatureLinearPattern4
            model.ClearSelection2(True)
            catalog = edge_catalog(model)
            if not seed_cut_feat.Select2(False, 4):
                raise sw.SolidWorksGenerationError("无法选择种子孔特征创建线性阵列")
            flip_dir1 = _select_direction(model, module, catalog, (0.0, 0.0, z_sign), 1)
            pat_raw = feat_mgr.FeatureLinearPattern4(
                int(hp.count), float(hp.pitch_mm) / 1000.0, 1, 0.0,
                bool(flip_dir1), False, "", "",
                False, False, False, False, False, False, False, False, False, False, 0.0, 0.0,
            )
            if pat_raw is None or not sw._com_read(model, "EditRebuild3"):
                raise sw.SolidWorksGenerationError("方管原生孔线性阵列创建失败")
            pat_feat = sw._as_interface(module, pat_raw, "IFeature")
            pat_feat.Name = "方管孔线性阵列"
            pat_obs = read_pattern(pat_feat, model, module)
            pat_rows = dimension_rows(pat_feat, module)
            pitch_dim = _unique_dimension(pat_rows, hp.pitch_mm)
            pattern_dim_info = {
                "pattern_feature_name": "方管孔线性阵列",
                "seed_feature_name": "种子孔切除",
                "hole_dia_dim": hole_dia_dim,
                "seed_axial_dim": seed_axial_dim,
                "pitch_dim": pitch_dim,
                "observed_pattern": pat_obs,
            }

        # 2b. 独立参数化单孔 / 非等距孔 / 长圆槽孔（随 TubeLength / anchor 方程联动）
        extra_holes_info: list[dict[str, Any]] = []
        for eh_idx, eh in enumerate(pspec.extra_holes or (), start=1):
            x_mm_val = _resolve_extra_hole_x_mm(eh, float(pspec.length_mm))
            plane_key = "xz" if eh.face == "top" else "yz"
            known_sk = {
                str(f.Name)
                for f in sw._features(model, module)
                if str(sw._com_read(f, "GetTypeName2")) == "ProfileFeature"
            }
            model.ClearSelection2(True)
            sw._as_interface(module, planes[plane_key], "IEntity").Select4(False, None)
            sk_mgr.InsertSketch(True)
            active_sk = sw._as_interface(module, sk_mgr.ActiveSketch, "ISketch")
            center_3d = (
                (eh.offset_mm, 0.0, z_sign * x_mm_val)
                if eh.face == "top"
                else (0.0, eh.offset_mm, z_sign * x_mm_val)
            )
            cx, cy = _model_to_sketch_xy(math_util, active_sk, center_3d)
            origin_2d = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, 0.0))
            unit_z_2d = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, z_sign * 100.0))
            axial_is_x = abs(unit_z_2d[0] - origin_2d[0]) >= abs(unit_z_2d[1] - origin_2d[1])
            axial_method = "AddHorizontalDimension2" if axial_is_x else "AddVerticalDimension2"
            trans_method = "AddVerticalDimension2" if axial_is_x else "AddHorizontalDimension2"

            if eh.shape == "circle":
                prev_db = sk_mgr.AddToDB
                sk_mgr.AddToDB = True
                try:
                    circ_seg = sk_mgr.CreateCircleByRadius(cx, cy, 0.0, (eh.diameter_mm / 2.0) / 1000.0)
                    if circ_seg is None:
                        raise sw.SolidWorksGenerationError(f"独立圆孔 #{eh_idx} 草图创建失败")
                finally:
                    sk_mgr.AddToDB = prev_db
                model.ClearSelection2(True)
                sw._as_interface(module, circ_seg, "ISketchSegment").Select4(False, None)
                d_disp = model.AddDimension2(cx + 0.015, cy + 0.015, 0.0)
                if d_disp is None:
                    raise sw.SolidWorksGenerationError(f"独立圆孔 #{eh_idx} 孔径尺寸创建失败")
                arc_obj = sw._as_interface(module, circ_seg, "ISketchArc")
                ctr_pt = sw._as_interface(module, sw._com_read(arc_obj, "GetCenterPoint2"), "ISketchPoint")
            else:
                span_half = (float(eh.slot_length_mm) - float(eh.diameter_mm)) / 2.0
                p2_3d = (
                    (eh.offset_mm, 0.0, z_sign * (x_mm_val + span_half))
                    if eh.face == "top"
                    else (0.0, eh.offset_mm, z_sign * (x_mm_val + span_half))
                )
                p2x, p2y = _model_to_sketch_xy(math_util, active_sk, p2_3d)
                prev_db = sk_mgr.AddToDB
                sk_mgr.AddToDB = True
                try:
                    slot_raw = sk_mgr.CreateSketchSlot(
                        1, 0, float(eh.diameter_mm) / 1000.0,
                        cx, cy, 0.0, p2x, p2y, 0.0, 0.0, 0.0, 0.0, 1, True,
                    )
                    if slot_raw is None:
                        raise sw.SolidWorksGenerationError(f"独立长圆槽孔 #{eh_idx} 草图创建失败")
                finally:
                    sk_mgr.AddToDB = prev_db
                slot_obj = sw._as_interface(module, slot_raw, "ISketchSlot")
                ctr_pt = sw._as_interface(module, sw._com_read(slot_obj, "GetCenterPointHandle"), "ISketchPoint")
                # 锁定长圆槽孔长边平行于方管轴向
                for s_raw in sw._com_read(active_sk, "GetSketchSegments") or ():
                    seg_i = sw._as_interface(module, s_raw, "ISketchSegment")
                    if int(sw._com_read(seg_i, "GetType")) == 0 and not bool(sw._com_read(seg_i, "ConstructionGeometry")):
                        model.ClearSelection2(True)
                        if seg_i.Select4(False, None):
                            model.SketchAddConstraints("sgHORIZONTAL2D" if axial_is_x else "sgVERTICAL2D")
                        break

            model.ClearSelection2(True)
            ctr_pt.Select4(False, None)
            _origin(model, module, append=True, mark=0)
            ax_disp = getattr(model, axial_method)(cx * 0.5, cy * 0.5, 0.0)
            if ax_disp is None:
                raise sw.SolidWorksGenerationError(f"独立孔 #{eh_idx} 轴向定位尺寸创建失败")
            ax_dim_obj = sw._as_interface(module, sw._as_interface(module, ax_disp, "IDisplayDimension").GetDimension2(0), "IDimension")
            _require_driving_dimension(ax_dim_obj)
            axial_dim = "@".join(str(ax_dim_obj.FullName).split("@")[:2])

            if abs(eh.offset_mm) > 1e-6:
                model.ClearSelection2(True)
                ctr_pt.Select4(False, None)
                _origin(model, module, append=True, mark=0)
                getattr(model, trans_method)(cx * 0.5 + 0.01, cy * 0.5 + 0.01, 0.0)
            else:
                model.ClearSelection2(True)
                ctr_pt.Select4(False, None)
                _origin(model, module, append=True, mark=0)
                rel = "sgVERTICAL2D" if axial_is_x else "sgHORIZONTAL2D"
                model.SketchAddConstraints(rel)

            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                fully_define_owned_sketch(model, module)
            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                raise sw.SolidWorksGenerationError(f"独立孔草图 #{eh_idx} 未达到完全定义状态")
            sk_mgr.InsertSketch(True)
            eh_sk_feat = sw._latest_profile_sketch(model, module, known_sk)
            eh_sk_feat.Name = f"独立孔草图_{eh_idx}"
            axial_dim = f"{axial_dim.split('@')[0]}@{eh_sk_feat.Name}"

            _select_sketch(model, module, eh_sk_feat)
            if eh.through_both_walls:
                eh_cut_raw, detail = _feature_cut(
                    feat_mgr,
                    sd=False, flip=False, reverse=False,
                    end1=sw.SW_END_CONDITION_THROUGH_ALL, end2=sw.SW_END_CONDITION_THROUGH_ALL,
                    d1=0.0, d2=0.0, t0=sw.SW_START_CONDITION_SKETCH_PLANE, offset=0.0, flip_start=False,
                )
            else:
                span_m = ((pspec.outer_height_mm if eh.face == "top" else pspec.outer_width_mm) * 0.65) / 1000.0
                eh_cut_raw, detail = _feature_cut(
                    feat_mgr,
                    sd=True, flip=False, reverse=False,
                    end1=sw.SW_END_CONDITION_BLIND, end2=0,
                    d1=span_m, d2=0.0, t0=sw.SW_START_CONDITION_SKETCH_PLANE, offset=0.0, flip_start=False,
                )
            if eh_cut_raw is None:
                raise sw.SolidWorksGenerationError(f"独立孔 #{eh_idx} 切除失败：{detail}")
            eh_cut_feat = sw._as_interface(module, eh_cut_raw, "IFeature")
            eh_cut_feat.Name = f"独立孔切除_{eh_idx}"
            model.EditRebuild3()
            extra_holes_info.append(
                {
                    "index": eh_idx,
                    "shape": eh.shape,
                    "x_anchor": eh.x_anchor,
                    "anchor_offset_mm": float(eh.anchor_offset_mm),
                    "sketch_name": eh_sk_feat.Name,
                    "feature_name": eh_cut_feat.Name,
                    "axial_dim": axial_dim,
                }
            )

        # 3. 始端与末端参数化斜切（在 YZ 基准面绘制带驱动尺寸的切口草图，随 TubeLength / TubeOuterH 自动联动）
        miter_dims: dict[str, dict[str, Any]] = {}
        for key_prefix, end_name, deg_val, at_end in (
            ("start", "始端斜切", pspec.miter_start_deg, False),
            ("end", "末端斜切", pspec.miter_end_deg, True),
        ):
            if abs(deg_val) <= 1e-6:
                continue
            margin = 8.0
            abs_deg = abs(deg_val)
            dz = pspec.outer_height_mm * math.tan(math.radians(abs_deg))
            h_half = pspec.outer_height_mm / 2.0
            y_keep = h_half if deg_val > 0 else -h_half
            y_cut = -h_half if deg_val > 0 else h_half
            y_out = y_cut - margin if deg_val > 0 else y_cut + margin
            slope_ext = margin * math.tan(math.radians(abs_deg))
            y_keep_ext = y_keep + (margin if deg_val > 0 else -margin)

            if not at_end:
                z_tip_ext = z_sign * (-slope_ext)
                z_inward_ext = z_sign * (dz + slope_ext)
            else:
                z_tip_ext = z_sign * (pspec.length_mm + slope_ext)
                z_inward_ext = z_sign * (pspec.length_mm - dz - slope_ext)

            # 构造严格正交直角切口三角形：P_corner (直角顶点，在管外), P_vert (沿Y立边端点), P_inward (沿Z底边端点)
            # 斜边 P_vert -> P_inward 精确穿过管端斜切平面，两条直角边分别平行于 Y 轴和 Z 轴，避免 45° 等腰数值歧义
            p_corner_3d = (0.0, y_out, z_tip_ext)
            p_vert_3d = (0.0, y_keep_ext, z_tip_ext)
            p_inward_3d = (0.0, y_out, z_inward_ext)
            tri_3d = [p_corner_3d, p_vert_3d, p_inward_3d]

            known_sk = {
                str(f.Name)
                for f in sw._features(model, module)
                if str(sw._com_read(f, "GetTypeName2")) == "ProfileFeature"
            }
            model.ClearSelection2(True)
            sw._as_interface(module, planes["yz"], "IEntity").Select4(False, None)
            sk_mgr.InsertSketch(True)
            active_sk = sw._as_interface(module, sk_mgr.ActiveSketch, "ISketch")
            origin_2d_m = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, 0.0))
            unit_z_2d_m = _model_to_sketch_xy(math_util, active_sk, (0.0, 0.0, z_sign * 100.0))
            z_is_sk_x = abs(unit_z_2d_m[0] - origin_2d_m[0]) >= abs(unit_z_2d_m[1] - origin_2d_m[1])

            pts_2d = [_model_to_sketch_xy(math_util, active_sk, p) for p in tri_3d]
            prev_db = sk_mgr.AddToDB
            sk_mgr.AddToDB = True
            created_lines = []
            try:
                # line 0: P_corner -> P_vert (沿模型 Y 方向)
                # line 1: P_vert -> P_inward (斜边)
                # line 2: P_inward -> P_corner (沿模型 Z 方向)
                for (x0, y0), (x1, y1) in zip(pts_2d, pts_2d[1:] + pts_2d[:1]):
                    ln = sk_mgr.CreateLine(x0, y0, 0.0, x1, y1, 0.0)
                    if ln is None:
                        raise sw.SolidWorksGenerationError(f"{end_name} 草图边创建失败")
                    created_lines.append(ln)
            finally:
                sk_mgr.AddToDB = prev_db

            # AddToDB=True 下逐条 CreateLine 不会自动合并端点，显式添加三处顶点重合约束使其闭合
            for idx_ln in range(3):
                ln_a = sw._as_interface(module, created_lines[idx_ln], "ISketchLine")
                ln_b = sw._as_interface(module, created_lines[(idx_ln + 1) % 3], "ISketchLine")
                pt_end = sw._as_interface(module, sw._com_read(ln_a, "GetEndPoint2"), "ISketchPoint")
                pt_start = sw._as_interface(module, sw._com_read(ln_b, "GetStartPoint2"), "ISketchPoint")
                if pt_end is not None and pt_start is not None:
                    model.ClearSelection2(True)
                    pt_end.Select4(False, None)
                    pt_start.Select4(True, None)
                    model.SketchAddConstraints("sgCOINCIDENT")

            line_y_seg = created_lines[0]
            line_z_seg = created_lines[2]
            # 给两条直角边添加水平/竖直几何约束
            model.ClearSelection2(True)
            sw._as_interface(module, line_y_seg, "ISketchSegment").Select4(False, None)
            model.SketchAddConstraints("sgVERTICAL2D" if z_is_sk_x else "sgHORIZONTAL2D")
            model.ClearSelection2(True)
            sw._as_interface(module, line_z_seg, "ISketchSegment").Select4(False, None)
            model.SketchAddConstraints("sgHORIZONTAL2D" if z_is_sk_x else "sgVERTICAL2D")

            def _add_miter_seg_dim(seg_obj, lx: float, ly: float) -> str:
                model.ClearSelection2(True)
                sw._as_interface(module, seg_obj, "ISketchSegment").Select4(False, None)
                disp = model.AddDimension2(lx, ly, 0.0)
                if disp is None:
                    raise sw.SolidWorksGenerationError(f"{end_name} 直角边驱动尺寸创建失败")
                dim = sw._as_interface(module, sw._as_interface(module, disp, "IDisplayDimension").GetDimension2(0), "IDimension")
                return "@".join(str(dim.FullName).split("@")[:2])

            leg_y_dim = _add_miter_seg_dim(line_y_seg, pts_2d[0][0] - 0.015, (pts_2d[0][1] + pts_2d[1][1]) * 0.5)
            leg_z_dim = _add_miter_seg_dim(line_z_seg, (pts_2d[0][0] + pts_2d[2][0]) * 0.5, pts_2d[0][1] - 0.015)

            # 定位直角顶点 P_corner (line_y_seg 的起点) 到草图原点
            corner_pt = sw._as_interface(
                module,
                sw._com_read(sw._as_interface(module, line_y_seg, "ISketchLine"), "GetStartPoint2"),
                "ISketchPoint",
            )
            z_dim_method = "AddHorizontalDimension2" if z_is_sk_x else "AddVerticalDimension2"
            y_dim_method = "AddVerticalDimension2" if z_is_sk_x else "AddHorizontalDimension2"

            model.ClearSelection2(True)
            corner_pt.Select4(False, None)
            _origin(model, module, append=True, mark=0)
            disp_z = getattr(model, z_dim_method)(pts_2d[0][0] * 0.5, pts_2d[0][1] * 0.5, 0.0)
            if disp_z is None:
                raise sw.SolidWorksGenerationError(f"{end_name} 轴向定位尺寸创建失败")
            corner_z_dim = "@".join(
                str(sw._as_interface(module, sw._as_interface(module, disp_z, "IDisplayDimension").GetDimension2(0), "IDimension").FullName).split("@")[:2]
            )

            model.ClearSelection2(True)
            corner_pt.Select4(False, None)
            _origin(model, module, append=True, mark=0)
            disp_y = getattr(model, y_dim_method)(pts_2d[0][0] * 0.5 + 0.01, pts_2d[0][1] * 0.5 + 0.01, 0.0)
            if disp_y is None:
                raise sw.SolidWorksGenerationError(f"{end_name} 横向定位尺寸创建失败")
            corner_y_dim = "@".join(
                str(sw._as_interface(module, sw._as_interface(module, disp_y, "IDisplayDimension").GetDimension2(0), "IDimension").FullName).split("@")[:2]
            )

            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                fully_define_owned_sketch(model, module)
            if int(sw._com_read(active_sk, "GetConstrainedStatus")) != 3:
                raise sw.SolidWorksGenerationError(f"{end_name}草图未达到完全定义状态")
            sk_mgr.InsertSketch(True)
            miter_sk_feat = sw._latest_profile_sketch(model, module, known_sk)
            miter_sk_feat.Name = f"{end_name}草图"
            leg_y_dim = f"{leg_y_dim.split('@')[0]}@{miter_sk_feat.Name}"
            leg_z_dim = f"{leg_z_dim.split('@')[0]}@{miter_sk_feat.Name}"
            corner_y_dim = f"{corner_y_dim.split('@')[0]}@{miter_sk_feat.Name}"
            corner_z_dim = f"{corner_z_dim.split('@')[0]}@{miter_sk_feat.Name}"

            _select_sketch(model, module, miter_sk_feat)
            m_cut_raw, m_detail = _feature_cut(
                feat_mgr,
                sd=False, flip=False, reverse=False,
                end1=sw.SW_END_CONDITION_THROUGH_ALL, end2=sw.SW_END_CONDITION_THROUGH_ALL,
                d1=0.0, d2=0.0, t0=sw.SW_START_CONDITION_SKETCH_PLANE, offset=0.0, flip_start=False,
            )
            if m_cut_raw is None:
                raise sw.SolidWorksGenerationError(f"{end_name} 贯穿切除失败：{m_detail}")
            m_cut_feat = sw._as_interface(module, m_cut_raw, "IFeature")
            m_cut_feat.Name = end_name
            model.EditRebuild3()
            miter_dims[key_prefix] = {
                "sketch_name": f"{end_name}草图",
                "feature_name": end_name,
                "sign": 1 if deg_val > 0 else -1,
                "initial_abs_deg": abs_deg,
                "margin_mm": margin,
                "leg_y_dim": leg_y_dim,
                "leg_z_dim": leg_z_dim,
                "corner_y_dim": corner_y_dim,
                "corner_z_dim": corner_z_dim,
            }

        # 4. 写入原生方程式（IEquationMgr）：SolidWorks 要求所有全局变量必须排在所有尺寸方程之前！
        eq_mgr = sw._as_interface(module, sw._com_read(model, "GetEquationMgr"), "IEquationMgr")
        global_eq_lines = [
            f'"TubeOuterW" = {pspec.outer_width_mm:.12g}mm',
            f'"TubeOuterH" = {pspec.outer_height_mm:.12g}mm',
            f'"TubeWallT" = {pspec.wall_thickness_mm:.12g}mm',
            f'"TubeLength" = {pspec.length_mm:.12g}mm',
        ]
        dim_eq_lines = [
            f'"{sec_dims["outer_w"]}" = "TubeOuterW"',
            f'"{sec_dims["outer_h"]}" = "TubeOuterH"',
            f'"{sec_dims["outer_dx"]}" = "TubeOuterW" / 2',
            f'"{sec_dims["outer_dy"]}" = "TubeOuterH" / 2',
            f'"{sec_dims["inner_w"]}" = "TubeOuterW" - 2 * "TubeWallT"',
            f'"{sec_dims["inner_h"]}" = "TubeOuterH" - 2 * "TubeWallT"',
            f'"{sec_dims["inner_dx"]}" = ("TubeOuterW" - 2 * "TubeWallT") / 2',
            f'"{sec_dims["inner_dy"]}" = ("TubeOuterH" - 2 * "TubeWallT") / 2',
            f'"{length_dim}" = "TubeLength"',
        ]

        if pspec.hole_pattern is not None:
            hp = pspec.hole_pattern
            end_margin = pspec.length_mm - (hp.seed_x_mm + (hp.count - 1) * hp.pitch_mm)
            global_eq_lines.extend(
                [
                    f'"HoleDiameter" = {hp.diameter_mm:.12g}mm',
                    f'"HoleStartMargin" = {hp.seed_x_mm:.12g}mm',
                    f'"HoleEndMargin" = {end_margin:.12g}mm',
                    f'"HolePitch" = {hp.pitch_mm:.12g}mm',
                ]
            )
            dim_eq_lines.extend(
                [
                    f'"{pattern_dim_info["hole_dia_dim"]}" = "HoleDiameter"',
                    f'"{pattern_dim_info["seed_axial_dim"]}" = "HoleStartMargin"',
                ]
            )
            if hp.policy == "preserve_end_margins":
                dim_eq_lines.append(
                    f'"{pattern_dim_info["pitch_dim"]}" = ("TubeLength" - "HoleStartMargin" - "HoleEndMargin") / {hp.count - 1}'
                )
            else:
                dim_eq_lines.append(f'"{pattern_dim_info["pitch_dim"]}" = "HolePitch"')

        for eh_info in extra_holes_info:
            anchor = eh_info["x_anchor"]
            a_val = float(eh_info["anchor_offset_mm"])
            ax_dim = eh_info["axial_dim"]
            if anchor == "from_end":
                dim_eq_lines.append(f'"{ax_dim}" = "TubeLength" - {a_val:.12g}mm')
            elif anchor == "center_ratio":
                dim_eq_lines.append(f'"{ax_dim}" = "TubeLength" * {a_val:.12g}')
            else:
                dim_eq_lines.append(f'"{ax_dim}" = {a_val:.12g}mm')

        # 为斜切草图的 4 个显式驱动尺寸绑定纯长度全局变量与无量纲字面系数（避免 SW 将无单位全局变量当成 mm 导致 mm*mm 量纲错误）
        if miter_dims:
            first_margin = next(iter(miter_dims.values()))["margin_mm"]
            global_eq_lines.append(f'"MiterMargin" = {first_margin:.12g}mm')
        for key_prefix in ("start", "end"):
            if key_prefix not in miter_dims:
                continue
            info = miter_dims[key_prefix]
            abs_deg = info["initial_abs_deg"]
            tan_val = math.tan(math.radians(abs_deg))
            dim_eq_lines.append(f'"{info["leg_y_dim"]}" = "TubeOuterH" + 2 * "MiterMargin"')
            dim_eq_lines.append(f'"{info["leg_z_dim"]}" = ("TubeOuterH" + 2 * "MiterMargin") * {tan_val:.12g}')
            dim_eq_lines.append(f'"{info["corner_y_dim"]}" = "TubeOuterH" / 2 + "MiterMargin"')
            if key_prefix == "start":
                dim_eq_lines.append(f'"{info["corner_z_dim"]}" = "MiterMargin" * {tan_val:.12g}')
            else:
                dim_eq_lines.append(f'"{info["corner_z_dim"]}" = "TubeLength" + "MiterMargin" * {tan_val:.12g}')

        eq_lines = global_eq_lines + dim_eq_lines

        if int(sw._com_read(eq_mgr, "GetCount")) != 0:
            raise ValueError("参数化方管模板必须没有预存方程")
        # Validate driving state before binding. Disabled(i) on the installed
        # SW2025 wrapper disagrees with GetDisabledEquationCount; it is not a
        # reliable explanation for a failed model rebuild.
        for eq in dim_eq_lines:
            name = eq.split("=", 1)[0].strip().strip('"')
            dimension = model.Parameter(name)
            if dimension is None:
                raise ValueError(f"方管方程引用的尺寸不存在：{name}")
            _require_driving_dimension(dimension)
        for eq in eq_lines:
            ret = int(eq_mgr.Add2(-1, eq, False))
            if ret < 0:
                raise sw.SolidWorksGenerationError(f"SolidWorks 拒绝方管参数方程（Add2）：{eq}")
        # EvaluateAll returns -1 on both success and failure per the API;
        # require actual equation/value readback and a successful rebuild.
        eq_mgr.EvaluateAll()
        if int(sw._com_read(eq_mgr, "GetCount")) != len(eq_lines):
            raise sw.SolidWorksGenerationError("方管方程数量与计划不一致")
        if int(eq_mgr.GetDisabledEquationCount()) != 0:
            raise sw.SolidWorksGenerationError("方管存在未启用的方程")
        if not model.ForceRebuild3(False):
            feat_errs = [
                (str(f.Name), sw._com_read(f, "GetErrorCode2"))
                for f in sw._features(model, module)
                if sw._com_read(f, "GetErrorCode2") not in (0, (0, False), None)
            ]
            eq_count = int(sw._com_read(eq_mgr, "GetCount") or 0)
            eq_states = [(i, str(eq_mgr.Equation(i)), bool(eq_mgr.Disabled(i))) for i in range(eq_count)]
            raise sw.SolidWorksGenerationError(
                f"参数化方管方程式全量重建失败: feat_errs={feat_errs}, eq_states={eq_states}"
            )

        active_cfg = apply_part_configuration_name(model, pspec.configuration_name, sw)
        live_readback = inspect_square_tube_features_native(model, module)
        check = compare_square_tube_readback(expanded, live_readback)
        if not check["matched"]:
            raise sw.SolidWorksGenerationError("参数化方管建后特征核验未通过：" + "；".join(check["mismatches"]))

        output.parent.mkdir(parents=True, exist_ok=True)
        session.require_model_write(lease)
        save_err = model.SaveAs3(str(output), 0, 2)
        assert_native_save(output, save_err)
        lease.generation_saved = True
        lease.generation_path = str(output)
        saved_title = str(sw._com_read(model, "GetTitle"))
        if saved_title and saved_title != document_title and lease.is_owned_title(document_title):
            lease.rename_owned(document_title, saved_title)
            document_title = saved_title

        binding = {
            "schema_version": 1,
            "model_sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "baseline_spec": asdict(pspec),
            "section_dimensions": sec_dims,
            "length_dimension": length_dim,
            "pattern_info": pattern_dim_info,
            "extra_holes_info": extra_holes_info,
            "miter_info": miter_dims,
            "configuration": active_cfg,
            "initial_equations": live_readback["equations"],
        }
        return {
            "status": "created_and_verified",
            "path": str(output),
            "sha256": hashlib.sha256(output.read_bytes()).hexdigest(),
            "configuration": active_cfg,
            "binding": binding,
            "readback": live_readback,
            "comparison": check,
            "production_approved": False,
        }
    finally:
        try:
            if typed_sw is not None and input_dimension_pref is not None:
                try:
                    typed_sw.SetUserPreferenceToggle(10, input_dimension_pref)
                except Exception:
                    pass
            if typed_sw is not None and document_title and document_title in lease.owned_docs:
                session.close_owned_document(lease, typed_sw, document_title)
        finally:
            if com_initialized:
                pythoncom.CoUninitialize()


def modify_square_tube_part_native(
    source_part_path: str | Path,
    working_copy_path: str | Path,
    binding: dict[str, Any],
    *,
    outer_width_mm: float | None = None,
    outer_height_mm: float | None = None,
    wall_thickness_mm: float | None = None,
    length_mm: float | None = None,
    hole_count: int | None = None,
    hole_pitch_mm: float | None = None,
    miter_start_deg: float | None = None,
    miter_end_deg: float | None = None,
) -> dict[str, Any]:
    """复制原参数化方管模型为新工作副本并在既有特征树上直接修改方程式与原生阵列定义（绝不新建模型冒充）。"""
    import pythoncom
    import win32com.client
    import solidworks_generator as sw
    import sw_session as session
    from native_hole_patterns import edit_pattern_parameters
    from part_verification import assert_native_save

    src_file = Path(source_part_path).expanduser().resolve(strict=True)
    dst_file = Path(working_copy_path).expanduser().resolve()
    if dst_file == src_file or dst_file.exists():
        raise FileExistsError(f"方管改型工作副本路径必须是新文件：{dst_file}")
    if binding.get("schema_version") != 1 or binding.get("model_sha256") != hashlib.sha256(src_file.read_bytes()).hexdigest():
        raise ValueError("方管模型与绑定记录哈希不一致，请重新核验模型，不能套用旧绑定")
    if not isinstance(binding.get("configuration"), str) or not binding["configuration"].strip():
        raise ValueError("方管绑定缺少已核验的配置名称")

    raw_base = binding["baseline_spec"]
    hp_raw = raw_base.get("hole_pattern")
    eh_raw = raw_base.get("extra_holes") or ()
    base_pspec = ParametricSquareTubeSpec(
        outer_width_mm=raw_base["outer_width_mm"],
        outer_height_mm=raw_base["outer_height_mm"],
        wall_thickness_mm=raw_base["wall_thickness_mm"],
        length_mm=raw_base["length_mm"],
        miter_start_deg=raw_base.get("miter_start_deg", 0.0),
        miter_end_deg=raw_base.get("miter_end_deg", 0.0),
        hole_pattern=SquareTubeHolePatternSpec(**hp_raw) if isinstance(hp_raw, dict) else None,
        label=raw_base.get("label", "参数化方管01"),
        configuration_name=raw_base.get("configuration_name"),
        extra_holes=tuple(SquareTubeExtraHoleSpec(**row) for row in eh_raw),
    )
    target_pspec = compute_resized_parametric_tube_spec(
        base_pspec,
        outer_width_mm=outer_width_mm,
        outer_height_mm=outer_height_mm,
        wall_thickness_mm=wall_thickness_mm,
        length_mm=length_mm,
        hole_count=hole_count,
        hole_pitch_mm=hole_pitch_mm,
        miter_start_deg=miter_start_deg,
        miter_end_deg=miter_end_deg,
    )
    # 端斜切在原地编辑中禁止翻转正负朝向符号（符号翻转需重选保留边）
    for label_s, b_deg, t_deg in (
        ("始端斜切", base_pspec.miter_start_deg, target_pspec.miter_start_deg),
        ("末端斜切", base_pspec.miter_end_deg, target_pspec.miter_end_deg),
    ):
        if abs(b_deg) <= 1e-6 and abs(t_deg) > 1e-6:
            raise ValueError(f"{label_s} 基线无斜切特征，原地参数联动不支持从 0° 新增拓扑切口")
        if b_deg * t_deg < -1e-6:
            raise ValueError(f"{label_s} 原地参数编辑不支持正负朝向翻转（{b_deg:g}° -> {t_deg:g}°），请走几何重审")
        if abs(b_deg) > 1e-6 and abs(t_deg) <= 1e-6:
            raise ValueError(f"{label_s} 不能通过零尺寸退化删除斜切特征，请走几何重审")

    target_expanded = expand_parametric_tube_spec(target_pspec)

    if not session.on_task_sta():
        return session.run_on_task_sta(
            lambda: modify_square_tube_part_native(
                src_file,
                dst_file,
                binding,
                outer_width_mm=outer_width_mm,
                outer_height_mm=outer_height_mm,
                wall_thickness_mm=wall_thickness_mm,
                length_mm=length_mm,
                hole_count=hole_count,
                hole_pitch_mm=hole_pitch_mm,
                miter_start_deg=miter_start_deg,
                miter_end_deg=miter_end_deg,
            ),
            timeout=session.SW_SESSION_CALL_TIMEOUT_SEC,
            task_name="modify_square_tube_part_native",
        )

    src_sha_before = hashlib.sha256(src_file.read_bytes()).hexdigest()
    dst_file.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation closes the exists/copy overwrite race.
    with src_file.open("rb") as source, dst_file.open("xb") as target:
        shutil.copyfileobj(source, target)
    if hashlib.sha256(dst_file.read_bytes()).hexdigest() != binding["model_sha256"]:
        raise ValueError("复制期间方管基线变化，工作副本保留供诊断，禁止继续写入")

    lease = session.require_model_write()
    com_initialized = False
    typed_sw = None
    title = None
    try:
        if not getattr(lease, "com_initialized", False):
            pythoncom.CoInitialize()
            com_initialized = True
        raw_sw, _ = sw._connect_task_solidworks(lease, win32com, pythoncom)
        module = sw.ensure_solidworks_typelib()
        typed_sw = sw._as_interface(module, raw_sw, "ISldWorks")
        lease.note_bound_application(typed_sw)

        opened = typed_sw.OpenDoc6(str(dst_file), 1, 1, "", 0, 0)
        raw_doc = opened[0] if isinstance(opened, tuple) else opened
        if raw_doc is None:
            raise sw.SolidWorksGenerationError(f"无法打开方管工作副本进行原地改型：{dst_file}")
        model = sw._as_interface(module, raw_doc, "IModelDoc2")
        title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(title, handle_id=id(model))
        if str(model.ConfigurationManager.ActiveConfiguration.Name) != binding["configuration"]:
            raise ValueError("方管实际配置与绑定不一致，拒绝修改")
        baseline_check = compare_square_tube_readback(expand_parametric_tube_spec(base_pspec), inspect_square_tube_features_native(model, module))
        if not baseline_check["matched"]:
            raise ValueError("方管基线几何与绑定参数不一致，拒绝修改")

        features_before = [str(f.Name) for f in sw._features(model, module)]
        eq_mgr = sw._as_interface(module, sw._com_read(model, "GetEquationMgr"), "IEquationMgr")
        eq_count = int(sw._com_read(eq_mgr, "GetCount") or 0)

        updates: dict[str, str] = {
            '"TubeOuterW"': f'"TubeOuterW" = {target_pspec.outer_width_mm:.12g}mm',
            '"TubeOuterH"': f'"TubeOuterH" = {target_pspec.outer_height_mm:.12g}mm',
            '"TubeWallT"': f'"TubeWallT" = {target_pspec.wall_thickness_mm:.12g}mm',
            '"TubeLength"': f'"TubeLength" = {target_pspec.length_mm:.12g}mm',
        }
        miter_bind = binding.get("miter_info") or {}
        if abs(base_pspec.miter_start_deg) > 1e-6 and "start" in miter_bind:
            s_info = miter_bind["start"]
            s_tan = math.tan(math.radians(abs(target_pspec.miter_start_deg)))
            updates[f'"{s_info["leg_z_dim"]}"'] = f'"{s_info["leg_z_dim"]}" = ("TubeOuterH" + 2 * "MiterMargin") * {s_tan:.12g}'
            updates[f'"{s_info["corner_z_dim"]}"'] = f'"{s_info["corner_z_dim"]}" = "MiterMargin" * {s_tan:.12g}'
        if abs(base_pspec.miter_end_deg) > 1e-6 and "end" in miter_bind:
            e_info = miter_bind["end"]
            e_tan = math.tan(math.radians(abs(target_pspec.miter_end_deg)))
            updates[f'"{e_info["leg_z_dim"]}"'] = f'"{e_info["leg_z_dim"]}" = ("TubeOuterH" + 2 * "MiterMargin") * {e_tan:.12g}'
            updates[f'"{e_info["corner_z_dim"]}"'] = f'"{e_info["corner_z_dim"]}" = "TubeLength" + "MiterMargin" * {e_tan:.12g}'

        pat_info = binding.get("pattern_info") or {}
        if target_pspec.hole_pattern is not None and pat_info:
            hp = target_pspec.hole_pattern
            updates['"HolePitch"'] = f'"HolePitch" = {hp.pitch_mm:.12g}mm'
            pitch_lhs = f'"{pat_info["pitch_dim"]}"'
            if hp.policy == "preserve_end_margins":
                updates[pitch_lhs] = (
                    f'{pitch_lhs} = ("TubeLength" - "HoleStartMargin" - "HoleEndMargin") / {hp.count - 1}'
                )
            else:
                updates[pitch_lhs] = f'{pitch_lhs} = "HolePitch"'

        # 原地更新 IEquationMgr 已有方程行（不新建文档、不删重建草图）
        for idx in range(eq_count):
            cur_eq = str(eq_mgr.Equation(idx))
            lhs = cur_eq.split("=", 1)[0].strip()
            if lhs in updates:
                eq_mgr.SetEquation(idx, updates[lhs])

        # 原地更新原生 LPattern 实例数量与间距
        if target_pspec.hole_pattern is not None and pat_info:
            hp = target_pspec.hole_pattern
            pat_feat = next(
                (f for f in sw._features(model, module) if str(f.Name) == pat_info["pattern_feature_name"]),
                None,
            )
            if pat_feat is None:
                raise sw.SolidWorksGenerationError("工作副本中未找到既有方管孔线性阵列特征")
            edit_pattern_parameters(
                model,
                module,
                pat_feat,
                {
                    "id": "tube_axial_holes",
                    "type": "linear",
                    "count": hp.count,
                    "pitch_mm": hp.pitch_mm,
                    "origin_xy_mm": [hp.seed_x_mm, hp.offset_mm],
                    "direction_xy": [1.0, 0.0],
                    "radius_mm": hp.diameter_mm / 2.0,
                },
            )

        eq_mgr.EvaluateAll()
        if not model.ForceRebuild3(False):
            raise sw.SolidWorksGenerationError("原地修改参数后方管全量重建失败")

        features_after = [str(f.Name) for f in sw._features(model, module)]
        if features_before != features_after:
            raise sw.SolidWorksGenerationError("原地参数编辑前后特征树序列发生变化，违反原地联动约束")

        save_warnings = _verify_save_result(model.Save3(1, 0, 0))
        assert_native_save(dst_file, 0)
        session.close_owned_document(lease, typed_sw, title)
        title = None
    finally:
        try:
            if typed_sw is not None and title and title in lease.owned_docs:
                session.close_owned_document(lease, typed_sw, title)
        finally:
            if com_initialized:
                pythoncom.CoUninitialize()

    if hashlib.sha256(src_file.read_bytes()).hexdigest() != src_sha_before:
        raise RuntimeError("原地改型期间源模型文件被修改，违反只读保护红线")

    # 保存关闭后从磁盘重新打开工作副本，执行完整 B-Rep 特征级核验
    reopened_check = inspect_saved_square_tube_native(dst_file, target_expanded, expected_configuration=binding["configuration"])
    unconstrained = {
        k: v for k, v in reopened_check["observed"]["sketch_constraints"].items() if v != 3
    }
    if unconstrained:
        raise RuntimeError(f"重开后存在未完全定义的草图：{unconstrained}")

    return {
        "status": "in_place_modified_and_reopen_verified",
        "in_place_feature_tree_preserved": True,
        "source_unchanged": True,
        "source_path": str(src_file),
        "working_copy_path": str(dst_file),
        "working_copy_sha256": hashlib.sha256(dst_file.read_bytes()).hexdigest(),
        "save_warnings": save_warnings,
        "target_spec": asdict(target_pspec),
        "reopened": reopened_check,
        "production_approved": False,
    }


def write_tube_fabrication_note(
    output_path: str | Path,
    pspec: ParametricSquareTubeSpec,
    expanded: SquareTubeSpec,
    reopen_readback: dict[str, Any],
    *,
    quantity: int = 1,
    model_sha256: str = "",
    source_info: dict[str, Any] | None = None,
) -> Path:
    """写出车间可读的《方管下料与工艺说明.txt》，包含切角方向、孔槽坐标与重开核验状态。"""
    target = Path(output_path).expanduser().resolve()
    dz_start = expanded.outer_height_mm * math.tan(math.radians(abs(expanded.miter_start_deg)))
    dz_end = expanded.outer_height_mm * math.tan(math.radians(abs(expanded.miter_end_deg)))
    obs = reopen_readback.get("observed") or {}
    cmp_res = reopen_readback.get("comparison") or {}
    lines = [
        "方管下料与切角工艺说明（未经车间首件/工程签认，不自动放行生产）",
        f"名称/代号：{expanded.label}",
        f"配置名称：{reopen_readback.get('configuration') or pspec.configuration_name or '默认'}",
        f"模型SHA256：{model_sha256 or '见同目录 tube-model.json'}",
        f"截面规格：{expanded.outer_width_mm:g} × {expanded.outer_height_mm:g} × {expanded.wall_thickness_mm:g} mm",
        f"下料总长：{expanded.length_mm:g} mm",
        f"计划支数：{int(quantity)} 支",
        f"始端斜切：{expanded.miter_start_deg:g}°（切口轴向投影 {dz_start:.2f} mm）",
        f"末端斜切：{expanded.miter_end_deg:g}°（切口轴向投影 {dz_end:.2f} mm）",
        f"理论体积：{cmp_res.get('expected_volume_mm3', expected_tube_volume_mm3(expanded)):.2f} mm³",
        f"实测体积：{cmp_res.get('observed_volume_mm3', obs.get('volume_mm3', 0.0)):.2f} mm³",
    ]
    if source_info:
        lines.append(f"改型/识别来源：{source_info}")
    if pspec.hole_pattern is not None:
        hp = pspec.hole_pattern
        policy_cn = "保持两端孔心边距" if hp.policy == "preserve_end_margins" else "固定孔距"
        lines.append(
            f"原生线性孔阵列：{hp.count} 孔，Φ{hp.diameter_mm:g} mm，孔距 {hp.pitch_mm:g} mm，策略={policy_cn}，孔面={hp.face}，双壁贯穿={'是' if hp.through_both_walls else '否'}"
        )
    if pspec.extra_holes:
        lines.append(f"独立特征孔数量：{len(pspec.extra_holes)} 处")
    lines.append(f"全部孔槽明细（共 {len(expanded.holes)} 处）：")
    for idx, hole in enumerate(expanded.holes, start=1):
        wall_txt = "双壁贯穿" if hole.through_both_walls else "单壁"
        if hole.shape == "slot":
            lines.append(
                f"  #{idx} 长圆槽孔 | 面={hole.face} ({wall_txt}) | 槽中心距始端 x={hole.x_mm:g} mm | 横偏={hole.offset_mm:g} mm | 槽宽={hole.diameter_mm:g} mm × 槽总长={hole.slot_length_mm:g} mm"
            )
        else:
            lines.append(
                f"  #{idx} 圆孔 | 面={hole.face} ({wall_txt}) | 圆心距始端 x={hole.x_mm:g} mm | 横偏={hole.offset_mm:g} mm | 孔径=Φ{hole.diameter_mm:g} mm"
            )
    constraints = obs.get("sketch_constraints") or {}
    lines.append(f"草图完全定义核验：{'全部完全定义(3)' if constraints and all(v == 3 for v in constraints.values()) else str(constraints)}")
    lines.append("说明：材料牌号、正式图号及车间首件尺寸实测请单独签认；production_approved = false。")
    target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return target
