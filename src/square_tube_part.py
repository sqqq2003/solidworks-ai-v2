# -*- coding: utf-8 -*-
"""方管/矩管零件识别、原生三维建模与单件资料包输出（T-PRT-04 / T-PRT-06）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any

from cad_analyzer import DrawingAnalysis, Primitive, primitive_bounds


class NoSquareTubeCandidateError(ValueError):
    """图纸不含方管/矩管规格标识（属于正常 0 候选，而非识别器运行故障）。"""


ALLOWED_PART_KINDS = frozenset({"sheet", "roller", "turned", "tube"})
ALLOWED_COMPANION_ROLES = frozenset({"cutting_dxf", "bend_reference_dxf", "source_dxf_copy", "slddrw", "pdf"})


_TUBE_SECTION_RE = re.compile(
    r"(?:方管|矩管|矩形管|方通|□)\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)"
    r"|(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*[×xX*]\s*(\d+(?:\.\d+)?)\s*(?:mm)?\s*(?:方管|矩管|矩形管|方通)"
    r"|(\d+(?:\.\d+)?)\s*[-×xX*]\s*(\d+(?:\.\d+)?)\s*(?:方管|矩管|矩形管|方通)\s*[-:：=]?\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?\s*厚?",
    re.IGNORECASE,
)
_CUTLIST_ITEM_RE = re.compile(
    r"(?:^\s*\d+\s*[:：、.]\s*)?(\d+(?:\.\d+)?)\s*(?:mm|毫米)\s*[xX×*]\s*(\d+)\s*(?:支|件|根)",
    re.IGNORECASE,
)
_LENGTH_RE = re.compile(r"(?:总长|长度|L)\s*[=:：]?\s*(\d+(?:\.\d+)?)\s*(?:mm)?", re.IGNORECASE)
_BOTH_MITER_RE = re.compile(r"两端\s*斜切\s*([+-]?\d+(?:\.\d+)?)\s*[°度]?")
_START_MITER_RE = re.compile(r"(?:左端?|始端|一端)\s*斜切\s*([+-]?\d+(?:\.\d+)?)\s*[°度]?")
_END_MITER_RE = re.compile(r"(?:右端?|末端|另一端)\s*斜切\s*([+-]?\d+(?:\.\d+)?)\s*[°度]?")
_SINGLE_MITER_RE = re.compile(r"斜切\s*([+-]?\d+(?:\.\d+)?)\s*[°度]?")


def _finite_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{name} 必须是有限数值")
    return float(value)


def _positive_number(value: Any, name: str) -> float:
    number = _finite_number(value, name)
    if number <= 0.0:
        raise ValueError(f"{name} 必须大于 0")
    return number


@dataclass(frozen=True)
class SquareTubeHole:
    shape: str  # "circle" | "rect" | "slot"
    x_mm: float
    offset_mm: float = 0.0
    diameter_mm: float = 0.0
    width_mm: float = 0.0
    height_mm: float = 0.0
    face: str = "top"  # "top" (normal +Y, span=outer_width) | "side" (normal +X, span=outer_height)
    through_both_walls: bool = True
    slot_length_mm: float = 0.0

    def area_mm2(self) -> float:
        if self.shape == "circle":
            return math.pi * (self.diameter_mm / 2.0) ** 2
        if self.shape == "slot":
            r = self.diameter_mm / 2.0
            return math.pi * (r ** 2) + self.diameter_mm * (self.slot_length_mm - self.diameter_mm)
        if self.shape == "rect":
            return self.width_mm * self.height_mm
        raise ValueError(f"不支持的方管孔型：{self.shape}")


@dataclass(frozen=True)
class SquareTubeSpec:
    outer_width_mm: float
    outer_height_mm: float
    wall_thickness_mm: float
    length_mm: float
    miter_start_deg: float = 0.0
    miter_end_deg: float = 0.0
    holes: tuple[SquareTubeHole, ...] = ()
    label: str = "方管01"
    material_note: str = ""

    @property
    def section_text(self) -> str:
        return f"{self.outer_width_mm:g}×{self.outer_height_mm:g}×{self.wall_thickness_mm:g}"


@dataclass(frozen=True)
class SquareTubeResult:
    path: Path
    section_text: str
    outer_width_mm: float
    outer_height_mm: float
    wall_thickness_mm: float
    length_mm: float
    miter_start_deg: float
    miter_end_deg: float
    hole_count: int
    expected_volume_mm3: float
    measured_volume_mm3: float
    bounds_mm: tuple[float, float, float]
    configuration: str


def validate_square_tube_spec(spec: SquareTubeSpec) -> SquareTubeSpec:
    w = _positive_number(spec.outer_width_mm, "outer_width_mm")
    h = _positive_number(spec.outer_height_mm, "outer_height_mm")
    t = _positive_number(spec.wall_thickness_mm, "wall_thickness_mm")
    length = _positive_number(spec.length_mm, "length_mm")
    a_start = _finite_number(spec.miter_start_deg, "miter_start_deg")
    a_end = _finite_number(spec.miter_end_deg, "miter_end_deg")

    if 2.0 * t >= min(w, h) - 0.2:
        raise ValueError(
            f"方管壁厚 {t:g} mm 过大，截面 {w:g}×{h:g} mm 无法形成有效空腔"
        )
    if abs(a_start) > 75.0 or abs(a_end) > 75.0:
        raise ValueError("方管端部斜切角度必须在 [-75°, 75°] 范围内")

    dz_start = h * math.tan(math.radians(abs(a_start)))
    dz_end = h * math.tan(math.radians(abs(a_end)))
    if dz_start + dz_end >= length - 2.0:
        raise ValueError(
            f"斜切投影长度之和 ({dz_start + dz_end:.2f} mm) 超过或逼近管长 {length:g} mm"
        )

    validated_holes: list[SquareTubeHole] = []
    for idx, hole in enumerate(spec.holes, start=1):
        if hole.face not in {"top", "side"}:
            raise ValueError(f"孔 #{idx} 所在面 {hole.face!r} 无效，仅支持 top/side")
        x_pos = _finite_number(hole.x_mm, f"hole[{idx}].x_mm")
        offset = _finite_number(hole.offset_mm, f"hole[{idx}].offset_mm")
        face_span = w if hole.face == "top" else h
        inner_half_span = face_span / 2.0 - t

        if hole.shape == "circle":
            dia = _positive_number(hole.diameter_mm, f"hole[{idx}].diameter_mm")
            half_axial = dia / 2.0
            half_trans = dia / 2.0
            norm_hole = SquareTubeHole(
                shape="circle",
                x_mm=x_pos,
                offset_mm=offset,
                diameter_mm=dia,
                face=hole.face,
                through_both_walls=bool(hole.through_both_walls),
            )
        elif hole.shape == "slot":
            dia = _positive_number(hole.diameter_mm, f"hole[{idx}].diameter_mm")
            slen = _positive_number(hole.slot_length_mm, f"hole[{idx}].slot_length_mm")
            if slen <= dia + 0.1:
                raise ValueError(f"槽孔 #{idx} 总长 ({slen:g} mm) 必须大于槽宽 ({dia:g} mm)")
            half_axial = slen / 2.0
            half_trans = dia / 2.0
            norm_hole = SquareTubeHole(
                shape="slot",
                x_mm=x_pos,
                offset_mm=offset,
                diameter_mm=dia,
                slot_length_mm=slen,
                face=hole.face,
                through_both_walls=bool(hole.through_both_walls),
            )
        elif hole.shape == "rect":
            hw = _positive_number(hole.width_mm, f"hole[{idx}].width_mm")
            hh = _positive_number(hole.height_mm, f"hole[{idx}].height_mm")
            half_axial = hw / 2.0
            half_trans = hh / 2.0
            norm_hole = SquareTubeHole(
                shape="rect",
                x_mm=x_pos,
                offset_mm=offset,
                width_mm=hw,
                height_mm=hh,
                face=hole.face,
                through_both_walls=bool(hole.through_both_walls),
            )
        else:
            raise ValueError(f"孔 #{idx} 形状 {hole.shape!r} 不支持，仅支持 circle/slot/rect")

        if abs(offset) + half_trans >= inner_half_span - 0.1:
            raise ValueError(
                f"孔 #{idx} 横向尺寸或偏移侵入方管侧壁圆角/内壁区（可用半宽 {inner_half_span:.2f} mm）"
            )
        min_x = dz_start + half_axial + 1.0
        max_x = length - dz_end - half_axial - 1.0
        if x_pos < min_x or x_pos > max_x:
            raise ValueError(
                f"孔 #{idx} 轴向位置 x={x_pos:g} mm 侵入端面或斜切区（允许范围 [{min_x:.2f}, {max_x:.2f}] mm）"
            )
        validated_holes.append(norm_hole)

    for i, first in enumerate(validated_holes):
        for j in range(i + 1, len(validated_holes)):
            second = validated_holes[j]
            if first.face != second.face and not (first.through_both_walls or second.through_both_walls):
                continue
            if first.face == second.face:
                r1_x = (
                    first.diameter_mm / 2.0
                    if first.shape == "circle"
                    else (first.slot_length_mm / 2.0 if first.shape == "slot" else first.width_mm / 2.0)
                )
                r2_x = (
                    second.diameter_mm / 2.0
                    if second.shape == "circle"
                    else (second.slot_length_mm / 2.0 if second.shape == "slot" else second.width_mm / 2.0)
                )
                r1_y = (
                    first.diameter_mm / 2.0
                    if first.shape in {"circle", "slot"}
                    else first.height_mm / 2.0
                )
                r2_y = (
                    second.diameter_mm / 2.0
                    if second.shape in {"circle", "slot"}
                    else second.height_mm / 2.0
                )
                if abs(first.x_mm - second.x_mm) < (r1_x + r2_x + 0.5) and abs(first.offset_mm - second.offset_mm) < (r1_y + r2_y + 0.5):
                    raise ValueError(f"方管孔 #{i + 1} 与 #{j + 1} 重叠或间距小于 0.5 mm")

    return SquareTubeSpec(
        outer_width_mm=w,
        outer_height_mm=h,
        wall_thickness_mm=t,
        length_mm=length,
        miter_start_deg=a_start,
        miter_end_deg=a_end,
        holes=tuple(validated_holes),
        label=str(spec.label or "方管01").strip() or "方管01",
        material_note=str(spec.material_note or "").strip(),
    )


def expected_tube_volume_mm3(spec: SquareTubeSpec) -> float:
    spec = validate_square_tube_spec(spec)
    w = spec.outer_width_mm
    h = spec.outer_height_mm
    t = spec.wall_thickness_mm
    section_area = w * h - (w - 2.0 * t) * (h - 2.0 * t)
    dz_start = h * math.tan(math.radians(abs(spec.miter_start_deg)))
    dz_end = h * math.tan(math.radians(abs(spec.miter_end_deg)))
    # 截面关于 Y=0 对称，端面斜切平面在形心 Y=0 处的切深恰为 dz / 2。
    base_volume = section_area * (spec.length_mm - 0.5 * dz_start - 0.5 * dz_end)
    hole_removed = 0.0
    for hole in spec.holes:
        walls = 2.0 if hole.through_both_walls else 1.0
        hole_removed += hole.area_mm2() * t * walls
    return base_volume - hole_removed


def spec_from_dict(payload: dict[str, Any]) -> SquareTubeSpec:
    if not isinstance(payload, dict):
        raise ValueError("方管参数必须是 JSON 对象")
    holes = tuple(
        SquareTubeHole(
            shape=str(item.get("shape", "circle")),
            x_mm=item["x_mm"],
            offset_mm=item.get("offset_mm", 0.0),
            diameter_mm=item.get("diameter_mm", 0.0),
            width_mm=item.get("width_mm", 0.0),
            height_mm=item.get("height_mm", 0.0),
            face=str(item.get("face", "top")),
            through_both_walls=bool(item.get("through_both_walls", True)),
            slot_length_mm=item.get("slot_length_mm", 0.0),
        )
        for item in payload.get("holes", ())
    )
    return validate_square_tube_spec(
        SquareTubeSpec(
            outer_width_mm=payload["outer_width_mm"],
            outer_height_mm=payload["outer_height_mm"],
            wall_thickness_mm=payload["wall_thickness_mm"],
            length_mm=payload["length_mm"],
            miter_start_deg=payload.get("miter_start_deg", 0.0),
            miter_end_deg=payload.get("miter_end_deg", 0.0),
            holes=holes,
            label=str(payload.get("label", "方管01")),
            material_note=str(payload.get("material_note", "")),
        )
    )


def _polygon_area(points: list[tuple[float, float]]) -> float:
    if len(points) < 3:
        return 0.0
    pts = points[:-1] if len(points) > 1 and math.dist(points[0], points[-1]) <= 1e-6 else points
    return abs(
        sum(x0 * y1 - x1 * y0 for (x0, y0), (x1, y1) in zip(pts, pts[1:] + pts[:1])) * 0.5
    )


def _point_in_box(pt: tuple[float, float], box: tuple[float, float, float, float], tol: float = 0.2) -> bool:
    return box[0] + tol <= pt[0] <= box[2] - tol and box[1] + tol <= pt[1] <= box[3] - tol


def _extract_rect_hole(profile: Primitive) -> tuple[float, float, float, float] | None:
    pts = list(profile.points)
    if len(pts) > 1 and math.dist(pts[0], pts[-1]) <= 1e-5:
        pts = pts[:-1]
    if len(pts) != 4:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    if w <= 0.1 or h <= 0.1:
        return None
    if abs(_polygon_area(pts) - w * h) > 0.05 * w * h:
        return None
    return ((min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0, w, h)


def _extract_trapezoid_miters(
    profile: Primitive,
    *,
    horizontal: bool,
    height_mm: float,
) -> tuple[float, float] | None:
    """从四顶点侧视梯形/矩形轮廓提取始端与末端斜切角 ``(miter_start_deg, miter_end_deg)``。

    符号与 ``generate_square_tube_part`` 保持一致：
    ``deg > 0`` 表示保留 ``+Y``（或竖直摆放时的 ``+X``）长边、切除负侧底角；
    ``deg < 0`` 表示保留 ``-Y``（或 ``-X``）长边、切除正侧顶角。
    """
    pts = list(profile.points)
    if len(pts) > 1 and math.dist(pts[0], pts[-1]) <= 1e-4:
        pts = pts[:-1]
    if len(pts) != 4 or height_mm <= 0.1:
        return None
    # 将点统一投到 (axial, trans) 局部坐标
    local = [(p[0], p[1]) if horizontal else (p[1], p[0]) for p in pts]
    trans_vals = [p[1] for p in local]
    t_min, t_max = min(trans_vals), max(trans_vals)
    if not math.isclose(t_max - t_min, height_mm, abs_tol=0.5):
        return None
    low = sorted([p for p in local if abs(p[1] - t_min) <= 0.5], key=lambda p: p[0])
    high = sorted([p for p in local if abs(p[1] - t_max) <= 0.5], key=lambda p: p[0])
    if len(low) != 2 or len(high) != 2:
        return None
    # 验证面积等于梯形面积 0.5 * ((b1 - b0) + (t1 - t0)) * H，排除自交蝴蝶形
    b0, b1 = low[0][0], low[1][0]
    u0, u1 = high[0][0], high[1][0]
    if b1 <= b0 + 0.1 or u1 <= u0 + 0.1:
        return None
    trap_area = 0.5 * ((b1 - b0) + (u1 - u0)) * (t_max - t_min)
    if abs(_polygon_area(pts) - trap_area) > max(1.0, 0.02 * trap_area):
        return None
    span_h = t_max - t_min
    deg_start = round(math.degrees(math.atan2(b0 - u0, span_h)), 4)
    deg_end = round(math.degrees(math.atan2(u1 - b1, span_h)), 4)
    return (
        0.0 if abs(deg_start) < 0.25 else deg_start,
        0.0 if abs(deg_end) < 0.25 else deg_end,
    )


def _reconcile_miter_angle(
    label: str,
    text_token: str | None,
    geom_deg: float | None,
) -> float:
    if text_token is None:
        return float(geom_deg or 0.0)
    raw = text_token.strip()
    text_val = float(raw)
    explicit_sign = raw.startswith(("+", "-"))
    if geom_deg is None or abs(geom_deg) < 0.5:
        # 矩形示意侧视图配合文字“斜切45°”属于常见工程简画法，直接采用文字值
        return text_val
    if explicit_sign:
        if not math.isclose(text_val, geom_deg, abs_tol=0.5):
            raise ValueError(
                f"{label}文字角度 {text_val:g}° 与侧视梯形实测斜角 {geom_deg:g}° 不一致，拒绝生成。"
            )
        return geom_deg
    if not math.isclose(abs(text_val), abs(geom_deg), abs_tol=0.5):
        raise ValueError(
            f"{label}文字角度 {text_val:g}° 与侧视梯形实测斜角 {abs(geom_deg):g}° 不一致，拒绝生成。"
        )
    # 无正负号文字与梯形角度数值一致时，保留几何梯形的真实朝向符号
    return geom_deg


def _detect_paired_wall_strips(
    closed_profiles: list[Primitive],
    outer_w: float,
    outer_h: float,
    wall_t: float,
    region_box: tuple[float, float, float, float] | None = None,
) -> tuple[tuple[float, float, float, float], bool, float, float] | None:
    """识别侧视图中上下/左右两条平行管壁细长条（例如 680×2 与 680×2 相距 40mm），还原外包框与朝向。"""
    strips = []
    for p in closed_profiles:
        b = primitive_bounds(p)
        if region_box is not None and not (
            region_box[0] - 1.0 <= b[0] and b[2] <= region_box[2] + 1.0
            and region_box[1] - 1.0 <= b[1] and b[3] <= region_box[3] + 1.0
        ):
            continue
        sx, sy = b[2] - b[0], b[3] - b[1]
        if sx > max(outer_w, outer_h) + 5.0 and math.isclose(sy, wall_t, abs_tol=0.35):
            strips.append(("horiz", b, sx))
        elif sy > max(outer_w, outer_h) + 5.0 and math.isclose(sx, wall_t, abs_tol=0.35):
            strips.append(("vert", b, sy))

    for i in range(len(strips)):
        for j in range(i + 1, len(strips)):
            k1, b1, len1 = strips[i]
            k2, b2, len2 = strips[j]
            if k1 != k2 or not math.isclose(len1, len2, abs_tol=0.6):
                continue
            if k1 == "horiz" and abs(b1[0] - b2[0]) <= 0.6 and abs(b1[2] - b2[2]) <= 0.6:
                y_lo = min(b1[1], b2[1])
                y_hi = max(b1[3], b2[3])
                span = y_hi - y_lo
                if math.isclose(span, outer_h, abs_tol=0.6):
                    return ((min(b1[0], b2[0]), y_lo, max(b1[2], b2[2]), y_hi), True, outer_w, outer_h)
                if math.isclose(span, outer_w, abs_tol=0.6):
                    return ((min(b1[0], b2[0]), y_lo, max(b1[2], b2[2]), y_hi), True, outer_h, outer_w)
            elif k1 == "vert" and abs(b1[1] - b2[1]) <= 0.6 and abs(b1[3] - b2[3]) <= 0.6:
                x_lo = min(b1[0], b2[0])
                x_hi = max(b1[2], b2[2])
                span = x_hi - x_lo
                if math.isclose(span, outer_h, abs_tol=0.6):
                    return ((x_lo, min(b1[1], b2[1]), x_hi, max(b1[3], b2[3])), False, outer_w, outer_h)
                if math.isclose(span, outer_w, abs_tol=0.6):
                    return ((x_lo, min(b1[1], b2[1]), x_hi, max(b1[3], b2[3])), False, outer_h, outer_w)
    return None


def _discover_boxed_cutlist_tubes(analysis: DrawingAnalysis, closed: list[Primitive]) -> tuple[SquareTubeSpec, ...] | None:
    """支持真实车间方管下料图：按独立矩形线框分区识别每个分框内的截面说明、下料长度清单及打孔侧视图。"""
    text_ents = list(getattr(analysis, "text_entities", ()) or ())
    if not text_ents or not closed:
        return None

    # 找出每个含截面说明文字所在的最小闭合外框（排除把整张图包住的总图框）
    rect_boxes: list[tuple[float, tuple[float, float, float, float]]] = []
    for p in closed:
        if p.kind == "CIRCLE":
            continue
        b = primitive_bounds(p)
        w, h = b[2] - b[0], b[3] - b[1]
        if w >= 120.0 and h >= 80.0:
            rect_boxes.append((w * h, b))
    if not rect_boxes:
        return None
    rect_boxes.sort(key=lambda item: item[0])

    box_map: dict[tuple[float, float, float, float], list[Any]] = {}
    for te in text_ents:
        txt = str(getattr(te, "text", "") or "").strip()
        if not txt or not _TUBE_SECTION_RE.search(txt):
            continue
        tx, ty = float(getattr(te, "x", 0.0)), float(getattr(te, "y", 0.0))
        enclosing = [
            b for _area, b in rect_boxes
            if b[0] <= tx <= b[2] and b[1] <= ty <= b[3]
        ]
        if not enclosing:
            return None
        smallest_box = enclosing[0]
        box_map.setdefault(smallest_box, []).append(te)

    # 若两个不同截面落入同一个最小分框，说明框内自身冲突，交回主逻辑报错
    if not box_map:
        return None
    discovered: list[SquareTubeSpec] = []
    seq = 1
    for rbox in sorted(box_map.keys(), key=lambda b: (-b[3], b[0])):
        in_box_texts = [
            str(getattr(te, "text", "") or "").strip()
            for te in text_ents
            if rbox[0] <= float(getattr(te, "x", 0.0)) <= rbox[2]
            and rbox[1] <= float(getattr(te, "y", 0.0)) <= rbox[3]
            and str(getattr(te, "text", "") or "").strip()
        ]
        box_sections: list[tuple[float, float, float]] = []
        for note in in_box_texts:
            for m in _TUBE_SECTION_RE.finditer(note):
                grps = [g for g in m.groups() if g is not None]
                if len(grps) == 3:
                    sec = (float(grps[0]), float(grps[1]), float(grps[2]))
                    if sec not in box_sections:
                        box_sections.append(sec)
        if len(box_sections) != 1:
            return None
        w, h, t = box_sections[0]

        # 1) 检查分框内是否有成对管壁侧视图（含圆孔）
        paired = _detect_paired_wall_strips(closed, w, h, t, region_box=rbox)
        if paired is not None:
            obox, horiz, eff_w, eff_h = paired
            x0, y0, x1, y1 = obox
            length_val = (x1 - x0) if horiz else (y1 - y0)
            center_tr = (y0 + y1) / 2.0 if horiz else (x0 + x1) / 2.0
            holes_in_tube: list[SquareTubeHole] = []
            for prof in closed:
                px0, py0, px1, py1 = primitive_bounds(prof)
                cx, cy = (px0 + px1) / 2.0, (py0 + py1) / 2.0
                if not _point_in_box((cx, cy), obox, tol=0.5):
                    continue
                if prof.kind == "CIRCLE" or getattr(prof, "circle_radius", None):
                    c_rad = getattr(prof, "circle_radius", None)
                    dia = (c_rad * 2.0) if c_rad else ((px1 - px0 + py1 - py0) / 2.0)
                    holes_in_tube.append(
                        SquareTubeHole(
                            shape="circle",
                            x_mm=round((cx - x0) if horiz else (cy - y0), 4),
                            offset_mm=round((cy - center_tr) if horiz else (cx - center_tr), 4),
                            diameter_mm=round(dia, 4),
                            face="top",
                            through_both_walls=True,
                        )
                    )
            discovered.append(
                validate_square_tube_spec(
                    SquareTubeSpec(
                        outer_width_mm=eff_w,
                        outer_height_mm=eff_h,
                        wall_thickness_mm=t,
                        length_mm=round(length_val, 4),
                        holes=tuple(sorted(holes_in_tube, key=lambda item: item.x_mm)),
                        label=f"方管{seq:02d}_{eff_w:g}x{eff_h:g}x{t:g}_L{length_val:g}",
                    )
                )
            )
            seq += 1
            continue

        # 2) 检查分框内是否有明确的下料长度条目（如 1：530mm X 2 支）
        cut_lengths: list[float] = []
        for note in in_box_texts:
            for cm in _CUTLIST_ITEM_RE.finditer(note):
                l_val = round(float(cm.group(1)), 4)
                if l_val not in cut_lengths:
                    cut_lengths.append(l_val)
        if not cut_lengths:
            return None
        for l_val in cut_lengths:
            discovered.append(
                validate_square_tube_spec(
                    SquareTubeSpec(
                        outer_width_mm=w,
                        outer_height_mm=h,
                        wall_thickness_mm=t,
                        length_mm=l_val,
                        label=f"方管{seq:02d}_{w:g}x{h:g}x{t:g}_L{l_val:g}",
                    )
                )
            )
            seq += 1

    return tuple(discovered) if discovered else None


def discover_square_tubes(analysis: DrawingAnalysis) -> tuple[SquareTubeSpec, ...]:
    """从 DXF 文字注释、线性标注与侧视外轮廓/梯形斜切/孔位识别方管规格；缺失或矛盾时拒绝猜测。"""
    texts = [
        (t if isinstance(t, str) else getattr(t, "text", "")).strip()
        for t in getattr(analysis, "texts", ())
        if (t if isinstance(t, str) else getattr(t, "text", "")).strip()
    ]
    dim_texts = [
        (d.text or "").replace("<>", f"{d.value:g}").strip()
        for d in getattr(analysis, "dimensions", ())
        if getattr(d, "text", "")
    ]
    all_notes = texts + dim_texts
    joined = "\n".join(all_notes)

    sections: list[tuple[float, float, float]] = []
    for note in all_notes:
        for match in _TUBE_SECTION_RE.finditer(note):
            groups = [g for g in match.groups() if g is not None]
            if len(groups) == 3:
                pair = (float(groups[0]), float(groups[1]), float(groups[2]))
                if pair not in sections:
                    sections.append(pair)
    if not sections:
        has_tube_keyword = any(tok in joined for tok in ("方管", "矩管", "矩形管", "方通", "□"))
        if not has_tube_keyword:
            raise NoSquareTubeCandidateError(
                "图纸未标注明确的方管/矩管截面与壁厚（例如：方管 50×50×3），拒绝猜测。"
            )
        raise ValueError(
            "图纸包含方管/矩管字样，但未识别到完整的截面×高×壁厚（例如：方管 50×50×3），拒绝猜测。"
        )
    closed = [p for p in analysis.profiles if getattr(p, "closed", False) and not getattr(p, "is_bend", False)]
    if len(sections) > 1:
        boxed = _discover_boxed_cutlist_tubes(analysis, closed)
        if boxed:
            return boxed
        raise ValueError(f"图纸存在多组冲突的方管截面说明：{sections}，请拆分或指定唯一规格。")
    outer_w, outer_h, wall_t = sections[0]

    explicit_lengths = {round(float(m.group(1)), 4) for m in _LENGTH_RE.finditer(joined)}
    if len(explicit_lengths) > 1:
        raise ValueError(f"图纸存在多个冲突的方管长度说明：{sorted(explicit_lengths)}")
    explicit_length = next(iter(explicit_lengths), None)
    if explicit_length is None:
        boxed_single = _discover_boxed_cutlist_tubes(analysis, closed)
        if boxed_single:
            return boxed_single

    outer_profile: Primitive | None = None
    if closed:
        outer_profile = max(closed, key=lambda p: _polygon_area(list(p.points)))

    geom_length: float | None = None
    outer_box: tuple[float, float, float, float] | None = None
    horizontal_tube = True
    geom_miters: tuple[float, float] | None = None
    if outer_profile is not None:
        x0, y0, x1, y1 = primitive_bounds(outer_profile)
        span_x = x1 - x0
        span_y = y1 - y0
        horizontal_tube = span_x >= span_y
        long_span = span_x if horizontal_tube else span_y
        short_span = span_y if horizontal_tube else span_x
        if any(math.isclose(short_span, candidate, abs_tol=0.5) for candidate in (outer_w, outer_h)):
            geom_length = long_span
            outer_box = (x0, y0, x1, y1)
            # 若视图高度对应 outer_w 而非 outer_h，则保持外宽/外高语义与侧视图一致
            if not math.isclose(short_span, outer_h, abs_tol=0.5) and math.isclose(short_span, outer_w, abs_tol=0.5):
                outer_w, outer_h = outer_h, outer_w
            geom_miters = _extract_trapezoid_miters(
                outer_profile,
                horizontal=horizontal_tube,
                height_mm=outer_h,
            )

    # 若无 L=... 文字，支持从无前缀线性尺寸标注提取唯一总长（同时与外轮廓长度交叉校验）
    dim_length: float | None = None
    if explicit_length is None:
        min_candidate = max(outer_w, outer_h) + 5.0
        raw_dim_vals: set[float] = set()
        for d in getattr(analysis, "dimensions", ()):
            val = getattr(d, "value", None)
            kind = str(getattr(d, "kind", "linear") or "linear").lower()
            if kind not in {"linear", "aligned", ""}:
                continue
            if isinstance(val, (int, float)) and math.isfinite(val) and float(val) >= min_candidate:
                raw_dim_vals.add(round(float(val), 4))
        if geom_length is None:
            if len(raw_dim_vals) > 1:
                raise ValueError(f"缺少 L=... 标注且存在多个候选线性尺寸 {sorted(raw_dim_vals)}，拒绝猜测总长。")
            if len(raw_dim_vals) == 1:
                dim_length = next(iter(raw_dim_vals))
        elif raw_dim_vals:
            # 当图上仅有 1 条大于截面尺寸的线性标注且无孔位时，若与外轮廓全长不符（且也不等于斜切短边）则报警
            short_base = None
            if geom_miters is not None and (abs(geom_miters[0]) > 0.5 or abs(geom_miters[1]) > 0.5):
                dz0 = outer_h * math.tan(math.radians(abs(geom_miters[0])))
                dz1 = outer_h * math.tan(math.radians(abs(geom_miters[1])))
                short_base = geom_length - dz0 - dz1
            has_internal = len(closed) > 1
            if len(raw_dim_vals) == 1 and not has_internal:
                only_dim = next(iter(raw_dim_vals))
                if not math.isclose(only_dim, geom_length, abs_tol=0.5) and (
                    short_base is None or not math.isclose(only_dim, short_base, abs_tol=0.5)
                ):
                    raise ValueError(
                        f"线性标注长度 {only_dim:g} mm 与轮廓实测长度 {geom_length:.2f} mm 不一致，拒绝生成。"
                    )

    chosen_text_len = explicit_length if explicit_length is not None else dim_length
    if chosen_text_len is not None and geom_length is not None:
        if not math.isclose(chosen_text_len, geom_length, abs_tol=0.5):
            raise ValueError(
                f"文字总长 {chosen_text_len:g} mm 与轮廓实测长度 {geom_length:.2f} mm 不一致，拒绝生成。"
            )
    length_mm = chosen_text_len if chosen_text_len is not None else geom_length
    if length_mm is None:
        raise ValueError("缺少方管总长（未找到 L=... 文字、唯一线性标注或匹配的侧视外轮廓）。")

    text_start_token: str | None = None
    text_end_token: str | None = None
    both_match = _BOTH_MITER_RE.search(joined)
    if both_match:
        text_start_token = both_match.group(1)
        text_end_token = both_match.group(1)
    else:
        s_match = _START_MITER_RE.search(joined)
        e_match = _END_MITER_RE.search(joined)
        if s_match or e_match:
            if s_match:
                text_start_token = s_match.group(1)
            if e_match:
                text_end_token = e_match.group(1)
        else:
            single = _SINGLE_MITER_RE.search(joined)
            if single:
                text_start_token = single.group(1)

    miter_start = _reconcile_miter_angle(
        "始端斜切",
        text_start_token,
        geom_miters[0] if geom_miters is not None else None,
    )
    miter_end = _reconcile_miter_angle(
        "末端斜切",
        text_end_token,
        geom_miters[1] if geom_miters is not None else None,
    )

    single_wall_only = any(key in joined for key in ("单壁孔", "单面穿孔", "单侧孔"))
    has_side_note = any(key in joined for key in ("侧面穿孔", "侧面孔", "侧壁穿孔"))
    has_top_note = any(key in joined for key in ("顶面穿孔", "顶面孔", "上表面孔"))
    if has_side_note and has_top_note:
        raise ValueError("单视图同时出现顶面孔与侧面孔说明，孔位所属面不唯一，请使用结构化规格或拆分视图。")
    hole_face = "side" if has_side_note else "top"

    holes: list[SquareTubeHole] = []
    if outer_profile is not None and outer_box is not None:
        x0, y0, x1, y1 = outer_box
        center_trans = (y0 + y1) / 2.0 if horizontal_tube else (x0 + x1) / 2.0
        for prof in closed:
            if prof is outer_profile:
                continue
            px0, py0, px1, py1 = primitive_bounds(prof)
            cx, cy = (px0 + px1) / 2.0, (py0 + py1) / 2.0
            if not _point_in_box((cx, cy), outer_box, tol=0.5):
                continue
            axial = (cx - x0) if horizontal_tube else (cy - y0)
            trans_offset = (cy - center_trans) if horizontal_tube else (cx - center_trans)
            c_radius = getattr(prof, "circle_radius", None)
            if prof.kind == "CIRCLE" or (
                c_radius is not None and c_radius > 0 and math.isclose(px1 - px0, py1 - py0, abs_tol=0.1)
            ):
                dia = (c_radius * 2.0) if c_radius else ((px1 - px0 + py1 - py0) / 2.0)
                holes.append(
                    SquareTubeHole(
                        shape="circle",
                        x_mm=round(axial, 4),
                        offset_mm=round(trans_offset, 4),
                        diameter_mm=round(dia, 4),
                        face=hole_face,
                        through_both_walls=not single_wall_only,
                    )
                )
            else:
                rect = _extract_rect_hole(prof)
                if rect is None:
                    raise ValueError("方管侧视内部包含暂不支持的异形孔轮廓，拒绝忽略。")
                _, _, rw, rh = rect
                axial_w, trans_h = (rw, rh) if horizontal_tube else (rh, rw)
                holes.append(
                    SquareTubeHole(
                        shape="rect",
                        x_mm=round(axial, 4),
                        offset_mm=round(trans_offset, 4),
                        width_mm=round(axial_w, 4),
                        height_mm=round(trans_h, 4),
                        face=hole_face,
                        through_both_walls=not single_wall_only,
                    )
                )

    material_note = ""
    for token in ("Q235", "Q345", "SUS304", "304不锈钢", "铝合金", "20#"):
        if token in joined:
            material_note = f"{token}（图纸文字提取，待工程确认）"
            break

    spec = validate_square_tube_spec(
        SquareTubeSpec(
            outer_width_mm=outer_w,
            outer_height_mm=outer_h,
            wall_thickness_mm=wall_t,
            length_mm=length_mm,
            miter_start_deg=miter_start,
            miter_end_deg=miter_end,
            holes=tuple(holes),
            label="方管01",
            material_note=material_note,
        )
    )
    return (spec,)


def _resolve_standard_planes(model, type_library) -> dict[str, Any]:
    """按基准面法向 (X/Y/Z) 解析 XY(前视)、XZ(上视)、YZ(右视)，兼容中英文模板。"""
    import solidworks_generator as sw

    planes = [
        feature
        for feature in sw._features(model, type_library)
        if str(sw._com_read(feature, "GetTypeName2")) == "RefPlane"
    ]
    if len(planes) < 3:
        raise sw.SolidWorksGenerationError("零件模板缺少 3 个标准基准面。")

    by_axis: dict[str, Any] = {}
    for feat in planes:
        try:
            ref_plane = sw._as_interface(type_library, feat.GetSpecificFeature2(), "IRefPlane")
            arr = list(ref_plane.Transform.ArrayData)
            # IRefPlane.Transform 的第 3 列 (索引 6,7,8) 为法向向量
            nx, ny, nz = abs(float(arr[6])), abs(float(arr[7])), abs(float(arr[8]))
            if nz > 0.9 and "xy" not in by_axis:
                by_axis["xy"] = feat
            elif ny > 0.9 and "xz" not in by_axis:
                by_axis["xz"] = feat
            elif nx > 0.9 and "yz" not in by_axis:
                by_axis["yz"] = feat
        except Exception:
            continue

    for feat in planes:
        name = str(getattr(feat, "Name", "") or "")
        low = name.casefold()
        if "xy" not in by_axis and ("前视" in name or "front" in low):
            by_axis["xy"] = feat
        elif "xz" not in by_axis and ("上视" in name or "top" in low):
            by_axis["xz"] = feat
        elif "yz" not in by_axis and ("右视" in name or "right" in low):
            by_axis["yz"] = feat

    if set(by_axis) != {"xy", "xz", "yz"}:
        # 标准模板中最后三个基准面顺序固定（倒序或正序），兜底补齐未命中项
        remaining = [p for p in planes if p not in by_axis.values()]
        for key in ("xy", "xz", "yz"):
            if key not in by_axis and remaining:
                by_axis[key] = remaining.pop(0)
    return by_axis


def _model_to_sketch_xy(math_util, sketch_obj, point_3d_mm: tuple[float, float, float]) -> tuple[float, float]:
    from sw_math_arrays import double_array

    pt = math_util.CreatePoint(double_array([v / 1000.0 for v in point_3d_mm], 3))
    sk_pt = pt.MultiplyTransform(sketch_obj.ModelToSketchTransform)
    coords = list(sk_pt.ArrayData)
    return float(coords[0]), float(coords[1])


def _read_solid_body_box_mm(model, type_library) -> tuple[int, tuple[float, float, float, float, float, float]]:
    import solidworks_generator as sw

    part = sw._as_interface(type_library, model, "IPartDoc")
    bodies = list(part.GetBodies2(0, False) or ())
    if not bodies:
        raise sw.SolidWorksGenerationError("方管建模未生成实体。")
    lows = [math.inf, math.inf, math.inf]
    highs = [-math.inf, -math.inf, -math.inf]
    for raw_body in bodies:
        body = sw._as_interface(type_library, raw_body, "IBody2")
        box = [float(v) * 1000.0 for v in body.GetBodyBox()]
        for i in range(3):
            lows[i] = min(lows[i], box[i], box[i + 3])
            highs[i] = max(highs[i], box[i], box[i + 3])
    return len(bodies), (lows[0], lows[1], lows[2], highs[0], highs[1], highs[2])


def _read_volume_mm3(model) -> float:
    props = model.Extension.CreateMassProperty()
    if props is None:
        raise RuntimeError("无法创建质量属性对象读取方管体积")
    vol_m3 = float(props.Volume)
    if not math.isfinite(vol_m3) or vol_m3 <= 0.0:
        raise RuntimeError(f"读取到的方管实体体积无效：{vol_m3}")
    return vol_m3 * 1e9


def generate_square_tube_part(
    spec: SquareTubeSpec,
    output_path: str | Path,
    *,
    configuration_name: str | None = None,
) -> SquareTubeResult:
    """在独占 SolidWorks STA 会话中生成带壁厚、斜切及侧孔的方管实体零件。"""
    import solidworks_generator as sw
    import sw_session as session

    spec = validate_square_tube_spec(spec)
    output = Path(output_path).expanduser().resolve()
    if output.exists():
        raise FileExistsError(f"方管输出文件已存在，拒绝覆盖：{output}")

    if not session.on_task_sta():
        return session.run_on_task_sta(
            lambda: generate_square_tube_part(
                spec,
                output,
                configuration_name=configuration_name,
            ),
            timeout=session.SW_SESSION_CALL_TIMEOUT_SEC,
            task_name="generate_square_tube_part",
        )

    lease = session.require_model_write()
    try:
        import pythoncom
        import win32com.client
    except ImportError as error:
        raise sw.SolidWorksGenerationError("生成方管需要 pywin32 环境。") from error

    com_initialized = False
    solidworks = None
    typed_solidworks = None
    model = None
    document_title = None
    saved = False
    post_save_error = None

    try:
        if not getattr(lease, "com_initialized", False):
            pythoncom.CoInitialize()
            com_initialized = True

        solidworks, _ = sw._connect_task_solidworks(lease, win32com, pythoncom)
        type_library = sw.ensure_solidworks_typelib()
        typed_solidworks = sw._as_interface(type_library, solidworks, "ISldWorks")
        lease.note_bound_application(solidworks)
        lease.note_bound_application(typed_solidworks)
        sw._set_sw_automation_mode(typed_solidworks, True)

        template_path = typed_solidworks.GetUserPreferenceStringValue(sw.SW_DEFAULT_TEMPLATE_PART)
        if not template_path or not Path(template_path).is_file():
            fallback = Path(r"C:\ProgramData\SOLIDWORKS\SOLIDWORKS 2025\templates\gb_part.prtdot")
            if fallback.is_file():
                template_path = str(fallback)
            else:
                raise sw.SolidWorksGenerationError("SolidWorks 默认零件模板不可用。")

        raw_model = typed_solidworks.NewDocument(template_path, 0, 0.0, 0.0)
        if raw_model is None:
            raise sw.SolidWorksGenerationError("SolidWorks 未能新建方管零件文档。")
        model = sw._as_interface(type_library, raw_model, "IModelDoc2")
        document_title = str(sw._com_read(model, "GetTitle"))
        if document_title:
            lease.note_owned_document(document_title, handle_id=id(raw_model))

        feature_manager = sw._as_interface(type_library, model.FeatureManager, "IFeatureManager")
        sketch_manager = sw._as_interface(type_library, model.SketchManager, "ISketchManager")
        math_util = sw._as_interface(type_library, typed_solidworks.GetMathUtility(), "IMathUtility")
        planes = _resolve_standard_planes(model, type_library)

        def create_3d_mapped_sketch(plane_feat, name: str, draw_callback):
            known = {
                str(f.Name)
                for f in sw._features(model, type_library)
                if str(sw._com_read(f, "GetTypeName2")) == "ProfileFeature"
            }
            model.ClearSelection2(True)
            if not sw._as_interface(type_library, plane_feat, "IEntity").Select4(False, None):
                raise sw.SolidWorksGenerationError(f"无法选择基准面创建草图：{name}")
            sketch_manager.InsertSketch(True)
            active_sketch = sw._as_interface(type_library, sketch_manager.ActiveSketch, "ISketch")
            prev_db = sketch_manager.AddToDB
            sketch_manager.AddToDB = True
            try:
                draw_callback(active_sketch)
            finally:
                sketch_manager.AddToDB = prev_db
            model.ClearSelection2(True)
            sketch_manager.InsertSketch(True)
            sk_feat = sw._latest_profile_sketch(model, type_library, known)
            if sk_feat is None:
                raise sw.SolidWorksGenerationError(f"未能定位新建的草图特征：{name}")
            try:
                sk_feat.Name = name
            except Exception:
                pass
            return sk_feat

        def draw_poly_3d(active_sketch, points_3d_mm: list[tuple[float, float, float]]) -> None:
            pts_2d = [_model_to_sketch_xy(math_util, active_sketch, p) for p in points_3d_mm]
            for (x0, y0), (x1, y1) in zip(pts_2d, pts_2d[1:] + pts_2d[:1]):
                if sketch_manager.CreateLine(x0, y0, 0.0, x1, y1, 0.0) is None:
                    raise sw.SolidWorksGenerationError("方管草图直线写入失败。")

        w_half = spec.outer_width_mm / 2.0
        h_half = spec.outer_height_mm / 2.0
        iw_half = w_half - spec.wall_thickness_mm
        ih_half = h_half - spec.wall_thickness_mm

        # 1. 基体截面草图（内外同心矩形环）与拉伸
        def _draw_section(active_sketch):
            draw_poly_3d(
                active_sketch,
                [(-w_half, -h_half, 0.0), (w_half, -h_half, 0.0), (w_half, h_half, 0.0), (-w_half, h_half, 0.0)],
            )
            draw_poly_3d(
                active_sketch,
                [(-iw_half, -ih_half, 0.0), (iw_half, -ih_half, 0.0), (iw_half, ih_half, 0.0), (-iw_half, ih_half, 0.0)],
            )

        sec_sketch = create_3d_mapped_sketch(planes["xy"], "方管截面草图", _draw_section)
        model.ClearSelection2(True)
        if not sw._as_interface(type_library, sec_sketch, "IEntity").Select4(False, None):
            raise sw.SolidWorksGenerationError("无法选中方管截面草图。")
        boss = feature_manager.FeatureExtrusion3(
            True,
            False,
            False,
            sw.SW_END_CONDITION_BLIND,
            0,
            spec.length_mm / 1000.0,
            0.0,
            False,
            False,
            False,
            False,
            0.0,
            0.0,
            False,
            False,
            False,
            False,
            True,
            True,
            True,
            sw.SW_START_CONDITION_SKETCH_PLANE,
            0.0,
            False,
        )
        if boss is None:
            raise sw.SolidWorksGenerationError("FeatureExtrusion3 未能生成方管基体。")
        try:
            boss.Name = "方管拉伸基体"
        except Exception:
            pass
        model.ClearSelection2(True)
        model.EditRebuild3()

        body_count, box = _read_solid_body_box_mm(model, type_library)
        if body_count != 1:
            raise sw.SolidWorksGenerationError(f"方管基体应为 1 个实体，实测为 {body_count} 个。")
        z_min, z_max = box[2], box[5]
        # 确定沿 Z 轴的起点与正方向符号（通常 [0, +L]，若反向则为 [-L, 0]）
        z_sign = 1.0 if abs(z_max - spec.length_mm) <= abs(z_min + spec.length_mm) else -1.0
        def z_at(axial_mm: float) -> float:
            return z_sign * axial_mm

        from turned_part import _delete_feature, _feature_cut, _select_sketch

        def cut_sketch_through_both(sk_feat, feat_name: str):
            err = _select_sketch(model, type_library, sk_feat)
            if err:
                raise sw.SolidWorksGenerationError(f"无法选中切除草图 {feat_name}：{err}")
            feat, detail = _feature_cut(
                feature_manager,
                sd=False,
                flip=False,
                reverse=False,
                end1=sw.SW_END_CONDITION_THROUGH_ALL,
                end2=sw.SW_END_CONDITION_THROUGH_ALL,
                d1=0.0,
                d2=0.0,
                t0=sw.SW_START_CONDITION_SKETCH_PLANE,
                offset=0.0,
                flip_start=False,
            )
            model.ClearSelection2(True)
            model.EditRebuild3()
            if feat is None:
                raise sw.SolidWorksGenerationError(f"{feat_name} 双向贯穿切除失败：{detail}")
            try:
                feat.Name = feat_name
            except Exception:
                pass
            return feat

        # 2. 始端与末端斜切（在 YZ 基准面 X=0 绘制带外扩余量的三角切口，双向完全贯穿）
        margin = 5.0
        for end_label, deg, at_end in (
            ("始端斜切", spec.miter_start_deg, False),
            ("末端斜切", spec.miter_end_deg, True),
        ):
            if abs(deg) <= 1e-9:
                continue
            dz = spec.outer_height_mm * math.tan(math.radians(abs(deg)))
            # deg > 0 保留 +Y 顶边全长、切除 -Y 底边一角；deg < 0 保留 -Y 底边全长、切除 +Y 顶边一角
            y_keep = h_half if deg > 0 else -h_half
            y_cut = -h_half if deg > 0 else h_half
            y_out = y_cut - margin if deg > 0 else y_cut + margin
            # 沿保留边外扩一点，使斜切平面精确通过 (y_keep, z_tip) 与 (y_cut, z_inward)
            slope_ext = margin * math.tan(math.radians(abs(deg)))
            y_keep_ext = y_keep + (margin if deg > 0 else -margin)

            if not at_end:
                z_tip_ext = z_at(-slope_ext)
                z_inward_ext = z_at(dz + slope_ext)
                z_beyond = z_at(-margin - slope_ext)
            else:
                z_tip_ext = z_at(spec.length_mm + slope_ext)
                z_inward_ext = z_at(spec.length_mm - dz - slope_ext)
                z_beyond = z_at(spec.length_mm + margin + slope_ext)

            tri_3d = [
                (0.0, y_keep_ext, z_tip_ext),
                (0.0, y_out, z_inward_ext),
                (0.0, y_out, z_beyond),
            ]
            miter_sk = create_3d_mapped_sketch(
                planes["yz"],
                f"{end_label}草图",
                lambda active, pts=tri_3d: draw_poly_3d(active, pts),
            )
            vol_before = _read_volume_mm3(model)
            cut_sketch_through_both(miter_sk, end_label)
            vol_after = _read_volume_mm3(model)
            if vol_before - vol_after <= 1.0:
                raise sw.SolidWorksGenerationError(f"{end_label} 执行后实体体积未减少，切口未命中。")

        # 3. 侧壁圆孔 / 矩形孔切除
        for idx, hole in enumerate(spec.holes, start=1):
            plane_key = "xz" if hole.face == "top" else "yz"
            hole_name = f"侧壁孔{idx}"

            def _draw_hole(active_sketch, h_spec=hole):
                if h_spec.face == "top":
                    center_3d = (h_spec.offset_mm, 0.0, z_at(h_spec.x_mm))
                else:
                    center_3d = (0.0, h_spec.offset_mm, z_at(h_spec.x_mm))
                if h_spec.shape == "circle":
                    cx, cy = _model_to_sketch_xy(math_util, active_sketch, center_3d)
                    if sketch_manager.CreateCircleByRadius(cx, cy, 0.0, (h_spec.diameter_mm / 2.0) / 1000.0) is None:
                        raise sw.SolidWorksGenerationError(f"{hole_name} 圆孔草图创建失败。")
                elif h_spec.shape == "slot":
                    span_half = (h_spec.slot_length_mm - h_spec.diameter_mm) / 2.0
                    p1_3d = (
                        (h_spec.offset_mm, 0.0, z_at(h_spec.x_mm - span_half))
                        if h_spec.face == "top"
                        else (0.0, h_spec.offset_mm, z_at(h_spec.x_mm - span_half))
                    )
                    p2_3d = (
                        (h_spec.offset_mm, 0.0, z_at(h_spec.x_mm + span_half))
                        if h_spec.face == "top"
                        else (0.0, h_spec.offset_mm, z_at(h_spec.x_mm + span_half))
                    )
                    x1, y1 = _model_to_sketch_xy(math_util, active_sketch, p1_3d)
                    x2, y2 = _model_to_sketch_xy(math_util, active_sketch, p2_3d)
                    if sketch_manager.CreateSketchSlot(0, 0, h_spec.diameter_mm / 1000.0, x1, y1, 0.0, x2, y2, 0.0, 0.0, 0.0, 0.0, 1, False) is None:
                        raise sw.SolidWorksGenerationError(f"{hole_name} 长圆槽草图创建失败。")
                else:
                    hx = h_spec.width_mm / 2.0
                    ht = h_spec.height_mm / 2.0
                    if h_spec.face == "top":
                        corners = [
                            (h_spec.offset_mm - ht, 0.0, z_at(h_spec.x_mm - hx)),
                            (h_spec.offset_mm + ht, 0.0, z_at(h_spec.x_mm - hx)),
                            (h_spec.offset_mm + ht, 0.0, z_at(h_spec.x_mm + hx)),
                            (h_spec.offset_mm - ht, 0.0, z_at(h_spec.x_mm + hx)),
                        ]
                    else:
                        corners = [
                            (0.0, h_spec.offset_mm - ht, z_at(h_spec.x_mm - hx)),
                            (0.0, h_spec.offset_mm + ht, z_at(h_spec.x_mm - hx)),
                            (0.0, h_spec.offset_mm + ht, z_at(h_spec.x_mm + hx)),
                            (0.0, h_spec.offset_mm - ht, z_at(h_spec.x_mm + hx)),
                        ]
                    draw_poly_3d(active_sketch, corners)

            hole_sk = create_3d_mapped_sketch(planes[plane_key], f"{hole_name}草图", _draw_hole)
            vol_before = _read_volume_mm3(model)
            if hole.through_both_walls:
                cut_sketch_through_both(hole_sk, hole_name)
                removed = vol_before - _read_volume_mm3(model)
                expected_drop = hole.area_mm2() * spec.wall_thickness_mm * 2.0
                if abs(removed - expected_drop) > max(25.0, 0.15 * expected_drop):
                    raise sw.SolidWorksGenerationError(
                        f"{hole_name} 双壁切除体积异常：实测减少 {removed:.1f} mm³，期望 {expected_drop:.1f} mm³"
                    )
            else:
                half_depth_m = ((spec.outer_height_mm if hole.face == "top" else spec.outer_width_mm) * 0.6) / 1000.0
                expected_drop = hole.area_mm2() * spec.wall_thickness_mm
                placed = False
                for rev in (False, True):
                    err = _select_sketch(model, type_library, hole_sk)
                    if err:
                        raise sw.SolidWorksGenerationError(f"无法选中单壁孔草图：{err}")
                    feat, _ = _feature_cut(
                        feature_manager,
                        sd=True,
                        flip=False,
                        reverse=rev,
                        end1=sw.SW_END_CONDITION_BLIND,
                        end2=0,
                        d1=half_depth_m,
                        d2=0.0,
                        t0=sw.SW_START_CONDITION_SKETCH_PLANE,
                        offset=0.0,
                        flip_start=False,
                    )
                    model.ClearSelection2(True)
                    model.EditRebuild3()
                    if feat is None:
                        continue
                    removed = vol_before - _read_volume_mm3(model)
                    if abs(removed - expected_drop) <= max(25.0, 0.15 * expected_drop):
                        try:
                            feat.Name = hole_name
                        except Exception:
                            pass
                        placed = True
                        break
                    _delete_feature(model, type_library, feat)
                    model.EditRebuild3()
                if not placed:
                    raise sw.SolidWorksGenerationError(f"{hole_name} 单壁切除未命中目标壁厚。")

        if not sw._com_read(model, "EditRebuild3"):
            raise sw.SolidWorksGenerationError("方管最终重建失败，中止保存。")

        body_count, final_box = _read_solid_body_box_mm(model, type_library)
        if body_count != 1:
            raise sw.SolidWorksGenerationError(f"方管完成后实体数异常：{body_count}（应为 1）")
        dims = (
            round(final_box[3] - final_box[0], 3),
            round(final_box[4] - final_box[1], 3),
            round(final_box[5] - final_box[2], 3),
        )
        expected_dims = (spec.outer_width_mm, spec.outer_height_mm, spec.length_mm)
        for actual_d, exp_d, axis_label in zip(dims, expected_dims, ("宽X", "高Y", "长Z")):
            if not math.isclose(actual_d, exp_d, abs_tol=0.15):
                raise sw.SolidWorksGenerationError(
                    f"方管外包尺寸 {axis_label} 不符：实测 {actual_d:.3f} mm，期望 {exp_d:.3f} mm"
                )

        measured_vol = _read_volume_mm3(model)
        expected_vol = expected_tube_volume_mm3(spec)
        if abs(measured_vol - expected_vol) > max(60.0, 0.025 * expected_vol):
            raise sw.SolidWorksGenerationError(
                f"方管实体体积校验未通过：实测 {measured_vol:.1f} mm³，理论 {expected_vol:.1f} mm³"
            )

        # 写入自定义属性供 BOM、焊件分组与零件资料输出核对
        try:
            mgr = model.Extension.CustomPropertyManager("")
            for prop_key, prop_val in (
                ("PartCategory", "方管"),
                ("TubeSection", spec.section_text),
                ("WallThickness_mm", f"{spec.wall_thickness_mm:g}"),
                ("Length_mm", f"{spec.length_mm:g}"),
                ("MiterStart_deg", f"{spec.miter_start_deg:g}"),
                ("MiterEnd_deg", f"{spec.miter_end_deg:g}"),
                ("HoleCount", str(len(spec.holes))),
                ("MaterialStatus", spec.material_note or "待工程确认"),
            ):
                mgr.Add3(prop_key, 30, prop_val, 2)
        except Exception:
            pass

        from part_verification import (
            PostSaveComDisconnect,
            PostSaveRebindFailed,
            apply_part_configuration_name,
            assert_native_save,
            product_file_ready,
            read_active_document,
            read_com_property,
            rebind_model_after_save,
        )

        active_cfg = apply_part_configuration_name(model, configuration_name, sw)
        output.parent.mkdir(parents=True, exist_ok=True)
        session.require_model_write(lease)
        save_errors = model.SaveAs3(str(output), 0, 2)

        assert_native_save(output, save_errors)
        saved = True
        lease.generation_saved = True
        lease.generation_path = str(output)

        def _wrap_model(raw):
            return None if raw is None else sw._as_interface(type_library, raw, "IModelDoc2")

        def _active_model(app):
            return _wrap_model(read_active_document(app))

        def _open_saved(app):
            opened = app.OpenDoc6(str(output), 1, 1, "", 0, 0)
            raw = opened[0] if isinstance(opened, tuple) else opened
            return _wrap_model(raw)

        def _saved_title(rebound):
            return read_com_property(rebound, "GetTitle")

        rebound_title = document_title
        try:
            model, rebound_title = rebind_model_after_save(
                typed_solidworks,
                _active_model,
                _saved_title,
                lease=lease,
                open_saved=_open_saved,
            )
        except (PostSaveComDisconnect, PostSaveRebindFailed) as error:
            post_save_error = error
            if not product_file_ready(output):
                raise

        if (
            document_title
            and rebound_title
            and rebound_title != document_title
            and lease.is_owned_title(document_title)
        ):
            lease.rename_owned(document_title, str(rebound_title))
        document_title = str(rebound_title) if rebound_title else document_title

        return SquareTubeResult(
            path=output,
            section_text=spec.section_text,
            outer_width_mm=spec.outer_width_mm,
            outer_height_mm=spec.outer_height_mm,
            wall_thickness_mm=spec.wall_thickness_mm,
            length_mm=spec.length_mm,
            miter_start_deg=spec.miter_start_deg,
            miter_end_deg=spec.miter_end_deg,
            hole_count=len(spec.holes),
            expected_volume_mm3=round(expected_vol, 2),
            measured_volume_mm3=round(measured_vol, 2),
            bounds_mm=dims,
            configuration=active_cfg,
        )
    finally:
        keep_prev = bool(getattr(lease, "keep_application_open", False))
        try:
            lease.keep_application_open = True
            app_ref = typed_solidworks if typed_solidworks is not None else solidworks
            if app_ref is not None and post_save_error is None:
                from part_verification import read_com_property

                session.release_task_documents(
                    lease,
                    app_ref,
                    title=str(document_title) if document_title else None,
                    close=bool(document_title),
                    resolve_title=(lambda: read_com_property(model, "GetTitle")) if saved and model is not None else None,
                )
        finally:
            lease.keep_application_open = keep_prev
            if com_initialized:
                pythoncom.CoUninitialize()


def _sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _is_link_or_junction(path: Path) -> bool:
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _require_regular_input_file(path: str | Path, label: str) -> Path:
    raw = Path(path).expanduser()
    if _is_link_or_junction(raw):
        raise ValueError(f"{label} 不能是符号链接或联接点：{raw}")
    resolved = raw.resolve(strict=True)
    st = os.lstat(resolved)
    if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
        raise ValueError(f"{label} 必须是普通文件：{resolved}")
    if st.st_size <= 0:
        raise ValueError(f"{label} 为空文件：{resolved}")
    return resolved


def _validate_bundle_member(folder_resolved: Path, raw_name: Any, label: str) -> Path:
    if not isinstance(raw_name, str) or not raw_name.strip() or raw_name != raw_name.strip():
        raise ValueError(f"{label} 文件名必须是非空单段字符串")
    if (
        "/" in raw_name
        or "\\" in raw_name
        or ":" in raw_name
        or raw_name in {".", ".."}
        or Path(raw_name).is_absolute()
        or Path(raw_name).name != raw_name
    ):
        raise ValueError(f"{label} 文件名包含越界或绝对路径：{raw_name!r}")
    candidate = folder_resolved / raw_name
    if _is_link_or_junction(candidate):
        raise ValueError(f"{label} 禁止使用符号链接或目录联接：{raw_name!r}")
    try:
        st = os.lstat(candidate)
    except FileNotFoundError as exc:
        raise ValueError(f"{label} 缺失：{raw_name}") from exc
    if not stat.S_ISREG(st.st_mode) or stat.S_ISLNK(st.st_mode):
        raise ValueError(f"{label} 不是普通文件：{raw_name}")
    if getattr(st, "st_nlink", 1) != 1:
        raise ValueError(f"{label} 存在硬链接别名（nlink={st.st_nlink}），拒绝验收：{raw_name}")
    if st.st_size <= 0:
        raise ValueError(f"{label} 为空文件：{raw_name}")
    resolved = candidate.resolve(strict=True)
    if resolved.parent != folder_resolved:
        raise ValueError(f"{label} 解析后越出资料包目录：{raw_name}")
    return resolved


def export_part_delivery_bundle(
    model_path: str | Path,
    bundle_dir: str | Path,
    *,
    part_kind: str,
    source_path: str | Path,
    expected_source_sha256: str | None = None,
    expected_model_sha256: str | None = None,
    configuration: str,
    verified_configuration: str,
    quantity: int,
    dimensions_summary_mm: list[float] | tuple[float, ...],
    companion_files: dict[str, str | Path] | None = None,
    material_value: str | None = None,
    material_confirmed: bool = False,
    process_notes: list[str] | tuple[str, ...] = (),
) -> dict[str, Any]:
    """统一输出零件交付资料包（模型 + DXF/工程图/PDF + 数量 + 材料说明，严格绑定同一版本与配置）。"""
    if part_kind not in ALLOWED_PART_KINDS:
        raise ValueError(f"不支持的零件资料类别：{part_kind!r}")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError("零件交付数量必须是大于 0 的整数")
    if not isinstance(configuration, str) or not configuration.strip():
        raise ValueError("必须显式声明配置名称")
    if not isinstance(verified_configuration, str) or not verified_configuration.strip():
        raise ValueError("必须提供保存重开读回的已验证配置名称")
    configuration = configuration.strip()
    verified_configuration = verified_configuration.strip()
    if configuration != verified_configuration:
        raise ValueError(
            f"请求导出的配置 {configuration!r} 与已验证配置 {verified_configuration!r} 不一致，拒绝混出资料"
        )

    model_file = _require_regular_input_file(model_path, "三维模型文件")
    source_file = _require_regular_input_file(source_path, "来源图纸文件")
    raw_out = Path(bundle_dir).expanduser()
    if _is_link_or_junction(raw_out):
        raise ValueError(f"资料包输出路径不能是符号链接：{raw_out}")
    out_dir = raw_out.resolve()
    if out_dir.exists():
        raise FileExistsError(f"零件资料输出目录已存在，拒绝混入旧件：{out_dir}")

    actual_source_sha = _sha256_file(source_file)
    if expected_source_sha256 is not None and actual_source_sha != expected_source_sha256:
        raise ValueError("来源图纸哈希已变化，拒绝使用旧模型生成零件资料包")

    actual_model_sha = _sha256_file(model_file)
    if expected_model_sha256 is not None and actual_model_sha != expected_model_sha256:
        raise ValueError("三维模型哈希与已核验版本不一致，拒绝混入旧件")

    if not isinstance(dimensions_summary_mm, (list, tuple)) or not dimensions_summary_mm:
        raise ValueError("缺少核验后的关键外包尺寸摘要")
    dims = [_positive_number(v, "dimensions_summary_mm") for v in dimensions_summary_mm]

    if not isinstance(companion_files, dict) or not companion_files:
        raise ValueError("零件资料输出至少需要绑定一份已核验的二维图纸/下料 DXF 或工程图文件")

    resolved_companions: dict[str, Path] = {}
    for role, c_path in companion_files.items():
        if not isinstance(role, str) or role not in ALLOWED_COMPANION_ROLES:
            raise ValueError(f"不支持的配套图纸角色：{role!r}")
        resolved_companions[role] = _require_regular_input_file(c_path, f"配套文件[{role}]")

    mat_clean = (material_value or "").strip()
    if material_confirmed and not mat_clean:
        raise ValueError("已确认材料必须提供明确材料牌号")
    material_record = {
        "value": mat_clean if mat_clean else "待工程确认",
        "confirmed": bool(material_confirmed),
        "display_text": mat_clean if material_confirmed else f"{mat_clean + '（待工程确认）' if mat_clean else '待工程确认（禁止AI编造材料牌号）'}",
    }

    out_dir.mkdir(parents=True, exist_ok=False)
    copied_model = out_dir / model_file.name
    shutil.copy2(model_file, copied_model)

    copied_companions: dict[str, dict[str, Any]] = {}
    for role, src_comp in resolved_companions.items():
        dst_name = f"{role}_{src_comp.name}" if (out_dir / src_comp.name).exists() else src_comp.name
        dst_comp = out_dir / dst_name
        shutil.copy2(src_comp, dst_comp)
        copied_companions[role] = {
            "filename": dst_comp.name,
            "path": str(dst_comp),
            "sha256": _sha256_file(dst_comp),
        }

    if _sha256_file(copied_model) != actual_model_sha:
        raise RuntimeError("复制后的零件模型哈希校验失败")

    kind_cn = {"sheet": "钣金件", "roller": "滚筒组件/零件", "turned": "车削旋转件", "tube": "方管/矩管件"}[part_kind]
    notes_lines = [
        f"零件资料说明（{kind_cn}）",
        f"模型文件：{copied_model.name}",
        f"模型SHA256：{actual_model_sha}",
        f"对应配置：{configuration}",
        f"来源文件：{source_file.name}（SHA256={actual_source_sha}）",
        f"外包尺寸摘要(mm)：{' × '.join(f'{v:g}' for v in dims)}",
        f"交付数量：{quantity} 件",
        f"材料说明：{material_record['display_text']}",
    ]
    for role, info in copied_companions.items():
        notes_lines.append(f"配套文件[{role}]：{info['filename']}（SHA256={info['sha256']}）")
    for extra in process_notes:
        notes_lines.append(f"工艺备注：{extra}")
    notes_lines.append("生产放行状态：未放行（production_approved=false，须首件试制与工程签字确认）")

    note_file = out_dir / "零件资料说明.txt"
    note_file.write_text("\n".join(notes_lines) + "\n", encoding="utf-8")

    manifest = {
        "schema_version": 1,
        "part_kind": part_kind,
        "part_kind_cn": kind_cn,
        "configuration": configuration,
        "verified_configuration": verified_configuration,
        "quantity": quantity,
        "dimensions_summary_mm": dims,
        "material": material_record,
        "source": {"path": str(source_file), "sha256": actual_source_sha},
        "model": {
            "filename": copied_model.name,
            "path": str(copied_model),
            "sha256": actual_model_sha,
        },
        "companion_files": copied_companions,
        "note_file": {"filename": note_file.name, "sha256": _sha256_file(note_file)},
        "process_notes": list(process_notes),
        "production_approved": False,
    }
    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def part_delivery_directory(model_path: str | Path) -> Path:
    """单件非钣金（滚筒/车件/方管）标准交付资料目录路径，紧邻新生成的模型文件。"""
    model = Path(model_path).expanduser().resolve()
    return model.with_name(model.stem + "_part_delivery")


def verify_part_delivery_bundle(
    bundle_dir: str | Path,
    *,
    expected_source_sha256: str | None = None,
    expected_model_sha256: str | None = None,
    expected_part_kind: str | None = None,
    expected_configuration: str | None = None,
    expected_quantity: int | None = None,
    expected_dimensions_mm: list[float] | tuple[float, ...] | None = None,
) -> dict[str, Any]:
    """校验零件资料包内路径边界、普通非空文件属性、链接别名、元数据及本次产物/配置/尺寸绑定。"""
    raw_folder = Path(bundle_dir).expanduser()
    if _is_link_or_junction(raw_folder):
        raise ValueError("资料包目录不能是符号链接或目录联接点")
    folder = raw_folder.resolve(strict=True)
    if not folder.is_dir():
        raise ValueError(f"零件资料包路径不是目录：{folder}")

    manifest_path = _validate_bundle_member(folder, "manifest.json", "零件资料清单")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("零件资料清单 manifest.json 不是合法的 UTF-8 JSON") from exc
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != 1:
        raise ValueError("零件资料清单 schema_version 非法")

    part_kind = manifest.get("part_kind")
    if not isinstance(part_kind, str) or part_kind not in ALLOWED_PART_KINDS:
        raise ValueError(f"清单内零件类别非法：{part_kind!r}")
    if expected_part_kind is not None and part_kind != expected_part_kind:
        raise ValueError(f"资料包零件类别 {part_kind!r} 与当前任务类别 {expected_part_kind!r} 不一致")

    quantity = manifest.get("quantity")
    if type(quantity) is not int or quantity <= 0:
        raise ValueError(f"资料包交付数量必须是正整数，实际为：{quantity!r}")
    if expected_quantity is not None:
        if type(expected_quantity) is not int or expected_quantity <= 0:
            raise ValueError("expected_quantity 必须是正整数")
        if quantity != expected_quantity:
            raise ValueError(f"资料包交付数量 {quantity} 与任务期望数量 {expected_quantity} 不一致")

    cfg = manifest.get("configuration")
    v_cfg = manifest.get("verified_configuration")
    if not isinstance(cfg, str) or not cfg.strip() or not isinstance(v_cfg, str) or not v_cfg.strip():
        raise ValueError("清单内配置名称缺失或非法")
    if cfg != v_cfg:
        raise ValueError("清单内配置与已核验配置不一致")
    if expected_configuration is not None:
        if not isinstance(expected_configuration, str) or not expected_configuration.strip():
            raise ValueError("expected_configuration 必须是非空字符串")
        if cfg != expected_configuration.strip():
            raise ValueError(
                f"资料包记录的配置 {cfg!r} 与保存重开读回配置 {expected_configuration.strip()!r} 不一致"
            )

    if manifest.get("production_approved") is not False:
        raise ValueError("软件自动生成的零件资料包不得标记 production_approved=true")

    raw_dims = manifest.get("dimensions_summary_mm")
    if not isinstance(raw_dims, list) or not raw_dims:
        raise ValueError("清单缺少有效的外包尺寸数组 dimensions_summary_mm")
    dims = [_positive_number(v, "manifest.dimensions_summary_mm") for v in raw_dims]
    if expected_dimensions_mm is not None:
        exp_dims = [_positive_number(v, "expected_dimensions_mm") for v in expected_dimensions_mm]
        if len(dims) != len(exp_dims) or any(
            not math.isclose(a, b, rel_tol=1e-4, abs_tol=0.05)
            for a, b in zip(sorted(dims), sorted(exp_dims))
        ):
            raise ValueError(
                f"资料包外包尺寸 {dims} 与本次重开实测尺寸 {exp_dims} 不一致"
            )

    source_info = manifest.get("source")
    if not isinstance(source_info, dict) or not isinstance(source_info.get("sha256"), str) or len(source_info["sha256"]) != 64:
        raise ValueError("清单缺少合法的来源图纸哈希记录")
    if expected_source_sha256 is not None and source_info["sha256"] != expected_source_sha256:
        raise ValueError("零件资料包记录的来源图纸哈希与当前任务不一致")

    model_info = manifest.get("model")
    if not isinstance(model_info, dict) or not isinstance(model_info.get("sha256"), str) or len(model_info["sha256"]) != 64:
        raise ValueError("清单缺少合法的三维模型记录")
    model_file = _validate_bundle_member(folder, model_info.get("filename"), "资料包三维模型")
    actual_model_sha = _sha256_file(model_file)
    if actual_model_sha != model_info["sha256"]:
        raise ValueError("资料包内三维模型哈希不匹配（与清单记录不一致，疑似混入旧件或被篡改）")
    if expected_model_sha256 is not None and actual_model_sha != expected_model_sha256:
        raise ValueError(
            "资料包内三维模型哈希与本次任务生成的模型产物不一致（拒绝复用同源旧模型）"
        )

    note_info = manifest.get("note_file")
    if not isinstance(note_info, dict) or not isinstance(note_info.get("sha256"), str):
        raise ValueError("清单缺少合法的零件资料说明记录")
    note_file = _validate_bundle_member(folder, note_info.get("filename"), "零件资料说明文件")
    if _sha256_file(note_file) != note_info["sha256"]:
        raise ValueError("零件资料说明文件已被篡改")

    companions = manifest.get("companion_files")
    if not isinstance(companions, dict) or not companions:
        raise ValueError("资料包缺少配套二维 DXF/工程图记录")
    for role, info in companions.items():
        if not isinstance(role, str) or role not in ALLOWED_COMPANION_ROLES:
            raise ValueError(f"资料包含有非法配套文件角色：{role!r}")
        if not isinstance(info, dict) or not isinstance(info.get("sha256"), str) or len(info["sha256"]) != 64:
            raise ValueError(f"配套文件 [{role}] 元数据格式非法")
        comp_file = _validate_bundle_member(folder, info.get("filename"), f"配套文件[{role}]")
        if _sha256_file(comp_file) != info["sha256"]:
            raise ValueError(f"配套文件 [{role}] 哈希不匹配")

    return {
        "status": "verified",
        "bundle_dir": str(folder),
        "part_kind": part_kind,
        "configuration": cfg,
        "quantity": quantity,
        "model_sha256": actual_model_sha,
        "source_sha256": source_info["sha256"],
    }
