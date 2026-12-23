# -*- coding: utf-8 -*-
"""多实体钣金、焊件切割清单、非 90° 折弯演绎与异形轮廓面积计算支持。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from bend_allowance import (
    compute_bend_allowance,
    outside_setback_mm,
    resolve_fixed_bend_deduction,
)
from factory_craft_settings import match_craft_bend_rule


def _ensure_finite_float(val: Any, name: str, *, allow_zero: bool = False) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f'{name} 必须是数值')
    out = float(val)
    if not math.isfinite(out):
        raise ValueError(f'{name} 必须是有限数值')
    if allow_zero:
        if out < 0:
            raise ValueError(f'{name} 不能为负数')
    elif out <= 0:
        raise ValueError(f'{name} 必须大于 0')
    return out


def evaluate_part_bends(
    thickness_mm: float,
    radius_mm: float,
    bend_angles_deg: list[float | dict[str, Any]] | tuple[float | dict[str, Any], ...] | None,
    *,
    craft_cfg: dict[str, Any] | None = None,
    explicit_k_factor: float | None = None,
) -> dict[str, Any]:
    """Evaluate all bend features for a sheet part.

    Never interpolates or invents a default K-factor: unmatched bends (especially
    non-90° bends) remain ``pending_confirmation`` with ``needs_shop_confirmation=True``
    and ``production_approved=False``.
    """
    t_val = _ensure_finite_float(thickness_mm, '板厚 thickness_mm')
    r_default = _ensure_finite_float(radius_mm, '默认内R radius_mm', allow_zero=True)
    if explicit_k_factor is not None:
        k_explicit = _ensure_finite_float(explicit_k_factor, 'explicit_k_factor', allow_zero=True)
        if not 0.0 <= k_explicit <= 1.0:
            raise ValueError('explicit_k_factor 必须在 0~1 之间')
    else:
        k_explicit = None

    raw_bends = list(bend_angles_deg or ())
    evaluated: list[dict[str, Any]] = []
    angles_deg: list[float] = []
    pending_count = 0

    for idx, entry in enumerate(raw_bends, start=1):
        if isinstance(entry, dict):
            ang = _ensure_finite_float(entry.get('angle_degrees', entry.get('angle')), f'第{idx}道折弯角度')
            r_val = _ensure_finite_float(entry.get('radius_mm', r_default), f'第{idx}道内R', allow_zero=True)
            direction = str(entry.get('direction') or 'up').strip()
        else:
            ang = _ensure_finite_float(entry, f'第{idx}道折弯角度')
            r_val = r_default
            direction = 'up'

        if not 0.0 < ang < 180.0:
            raise ValueError(f'折弯角度必须在 (0°, 180°) 之间：{ang}')

        angles_deg.append(round(ang, 3))
        ossb = outside_setback_mm(t_val, r_val, ang)
        rule = match_craft_bend_rule(t_val, r_val, ang, cfg=craft_cfg)

        if rule.get('status') == 'ready' and rule.get('deduction_mm') is not None:
            bd_val = float(rule['deduction_mm'])
            spec, preview = resolve_fixed_bend_deduction(
                thickness_mm=t_val,
                radius_mm=r_val,
                angle_degrees=ang,
                deduction_mm=bd_val,
                material_name=str((rule.get('rule') or {}).get('material') or '本厂固定工艺'),
            )
            evaluated.append({
                'index': idx,
                'angle_degrees': round(ang, 3),
                'radius_mm': round(r_val, 3),
                'direction': direction,
                'is_90_deg': math.isclose(ang, 90.0, rel_tol=0.0, abs_tol=0.05),
                'status': 'confirmed_shop_rule',
                'needs_shop_confirmation': False,
                'preview_only': False,
                'rule_id': rule.get('rule_id'),
                'outside_setback_mm': round(ossb, 4),
                'deduction_mm': round(spec.bend_deduction_mm, 4),
                'bend_allowance_mm': round(preview.bend_allowance_mm, 4),
                'equivalent_k_preview_only': round(preview.k_factor, 4),
                'note': f'命中本厂已确认扣除规则 {rule.get("rule_id")}',
            })
        elif k_explicit is not None:
            comp = compute_bend_allowance(t_val, r_val, ang, k_explicit)
            pending_count += 1
            evaluated.append({
                'index': idx,
                'angle_degrees': round(ang, 3),
                'radius_mm': round(r_val, 3),
                'direction': direction,
                'is_90_deg': math.isclose(ang, 90.0, rel_tol=0.0, abs_tol=0.05),
                'status': 'pending_confirmation',
                'needs_shop_confirmation': True,
                'preview_only': True,
                'rule_id': None,
                'outside_setback_mm': round(ossb, 4),
                'deduction_mm': round(comp.bend_deduction_mm, 4),
                'bend_allowance_mm': round(comp.bend_allowance_mm, 4),
                'equivalent_k_preview_only': round(k_explicit, 4),
                'note': f'仅用显式传入 K={k_explicit:g} 计算预览参考值（禁止作为默认生产扣除，待车间试折确认）',
            })
        else:
            pending_count += 1
            evaluated.append({
                'index': idx,
                'angle_degrees': round(ang, 3),
                'radius_mm': round(r_val, 3),
                'direction': direction,
                'is_90_deg': math.isclose(ang, 90.0, rel_tol=0.0, abs_tol=0.05),
                'status': 'pending_confirmation',
                'needs_shop_confirmation': True,
                'preview_only': False,
                'rule_id': None,
                'outside_setback_mm': round(ossb, 4),
                'deduction_mm': None,
                'bend_allowance_mm': None,
                'equivalent_k_preview_only': None,
                'note': f'本厂扣除表未覆盖 ({t_val:g}T / R{r_val:g} / {ang:g}°)，禁止插值或猜测 K 因子，须车间确认',
            })

    has_non_90 = any(not item['is_90_deg'] for item in evaluated)
    if not evaluated:
        angles_summary = '0弯 (平板无折弯)'
    else:
        angles_summary = f'{len(evaluated)}弯 (' + ' / '.join(f'{a:g}°' for a in angles_deg) + ')'

    return {
        'schema_version': 1,
        'bend_count': len(evaluated),
        'has_non_90_bends': has_non_90,
        'angles_deg': angles_deg,
        'angles_summary': angles_summary,
        'all_bends_confirmed': pending_count == 0,
        'pending_bends': pending_count,
        'bends': evaluated,
        'production_approved': False,
    }


def compute_polygon_area_mm2(points: list[tuple[float, float]] | tuple[tuple[float, float], ...]) -> float:
    """Compute planar polygon area in mm² using the Shoelace formula."""
    if not points or len(points) < 3:
        raise ValueError('多边形轮廓至少需要 3 个顶点')
    acc = 0.0
    n = len(points)
    for i in range(n):
        x1, y1 = float(points[i][0]), float(points[i][1])
        x2, y2 = float(points[(i + 1) % n][0]), float(points[(i + 1) % n][1])
        if not (math.isfinite(x1) and math.isfinite(y1) and math.isfinite(x2) and math.isfinite(y2)):
            raise ValueError('多边形顶点坐标包含非法非有限数值')
        acc += (x1 * y2) - (x2 * y1)
    area = abs(acc) * 0.5
    if area <= 0:
        raise ValueError('轮廓多边形面积必须大于 0')
    return area


def _contour_polygon_points(
    *,
    contour_kind: str,
    length_mm: float,
    width_mm: float,
    contour_points: list[list[float] | tuple[float, float]] | None = None,
    notch_length_mm: float | None = None,
    notch_width_mm: float | None = None,
) -> list[tuple[float, float]]:
    L = float(length_mm)
    W = float(width_mm)
    kind = str(contour_kind or 'rect').strip().lower()
    if kind == 'polygon':
        if not contour_points or len(contour_points) < 3:
            raise ValueError('polygon 轮廓必须提供至少 3 个点 contour_points')
        return [(float(pt[0]), float(pt[1])) for pt in contour_points]
    if kind == 'l_notch':
        nl = float(notch_length_mm) if notch_length_mm else round(L * 0.35, 3)
        nw = float(notch_width_mm) if notch_width_mm else round(W * 0.35, 3)
        nl = max(5.0, min(nl, L - 5.0))
        nw = max(5.0, min(nw, W - 5.0))
        return [
            (0.0, 0.0),
            (L, 0.0),
            (L, W - nw),
            (L - nl, W - nw),
            (L - nl, W),
            (0.0, W),
        ]
    if kind == 'u_notch':
        nl = float(notch_length_mm) if notch_length_mm else round(L * 0.36, 3)
        nw = float(notch_width_mm) if notch_width_mm else round(W * 0.40, 3)
        nl = max(5.0, min(nl, L - 10.0))
        nw = max(5.0, min(nw, W - 5.0))
        x_a = round((L - nl) * 0.5, 3)
        x_b = round(x_a + nl, 3)
        return [
            (0.0, 0.0),
            (L, 0.0),
            (L, W),
            (x_b, W),
            (x_b, W - nw),
            (x_a, W - nw),
            (x_a, W),
            (0.0, W),
        ]
    return [(0.0, 0.0), (L, 0.0), (L, W), (0.0, W)]


def write_contour_dxf(
    path: str | Path,
    *,
    contour_kind: str = 'rect',
    flat_length_mm: float = 200.0,
    flat_width_mm: float = 100.0,
    contour_points: list[list[float] | tuple[float, float]] | None = None,
    notch_length_mm: float | None = None,
    notch_width_mm: float | None = None,
    holes: list[dict[str, Any]] | None = None,
    bend_lines: list[dict[str, Any] | list[Any]] | None = None,
    corner_fillet_mm: float = 0.0,
    include_bend_lines: bool = False,
) -> dict[str, Any]:
    """Write a topologically clean R2007 mm DXF supporting L/U/polygon/filleted contours, holes and bend lines."""
    import ezdxf

    L = _ensure_finite_float(flat_length_mm, 'flat_length_mm')
    W = _ensure_finite_float(flat_width_mm, 'flat_width_mm')
    fillet = _ensure_finite_float(corner_fillet_mm, 'corner_fillet_mm', allow_zero=True)
    kind = str(contour_kind or 'rect').strip().lower()

    doc = ezdxf.new('R2007')
    doc.units = 4
    msp = doc.modelspace()

    if kind == 'rect' and fillet > 0.0:
        r = min(fillet, min(L, W) * 0.45)
        if r <= 0.1:
            r = 0.0
        if r > 0.0:
            msp.add_line((r, 0.0), (L - r, 0.0))
            msp.add_arc((L - r, r), r, 270.0, 360.0)
            msp.add_line((L, r), (L, W - r))
            msp.add_arc((L - r, W - r), r, 0.0, 90.0)
            msp.add_line((L - r, W), (r, W))
            msp.add_arc((r, W - r), r, 90.0, 180.0)
            msp.add_line((0.0, W - r), (0.0, r))
            msp.add_arc((r, r), r, 180.0, 270.0)
            outer_area = L * W - (4.0 - math.pi) * (r * r)
            bbox_l, bbox_w = max(L, W), min(L, W)
        else:
            pts = [(0.0, 0.0), (L, 0.0), (L, W), (0.0, W)]
            msp.add_lwpolyline(pts, close=True)
            outer_area = L * W
            bbox_l, bbox_w = max(L, W), min(L, W)
    else:
        pts = _contour_polygon_points(
            contour_kind=kind,
            length_mm=L,
            width_mm=W,
            contour_points=contour_points,
            notch_length_mm=notch_length_mm,
            notch_width_mm=notch_width_mm,
        )
        msp.add_lwpolyline(pts, close=True)
        outer_area = compute_polygon_area_mm2(pts)
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        dx = max(xs) - min(xs)
        dy = max(ys) - min(ys)
        bbox_l, bbox_w = max(dx, dy), min(dx, dy)

    holes_area = 0.0
    hole_count = 0
    for hole in holes or ():
        if not isinstance(hole, dict):
            continue
        cx = float(hole.get('cx', 0.0))
        cy = float(hole.get('cy', 0.0))
        if hole.get('diameter_mm') is not None:
            hr = float(hole['diameter_mm']) * 0.5
        elif hole.get('radius_mm') is not None:
            hr = float(hole['radius_mm'])
        else:
            continue
        if not (math.isfinite(cx) and math.isfinite(cy) and math.isfinite(hr) and hr > 0.0):
            raise ValueError(f'孔参数非法：{hole}')
        msp.add_circle((cx, cy), hr)
        holes_area += math.pi * (hr * hr)
        hole_count += 1

    bend_lines_written = 0
    if include_bend_lines and bend_lines:
        if 'HIDDEN' not in doc.linetypes:
            doc.linetypes.add('HIDDEN', pattern=[20.0, 10.0, -5.0])
        if 'BEND_LINES' not in doc.layers:
            doc.layers.add('BEND_LINES', color=1, linetype='HIDDEN')
        for bl in bend_lines:
            if isinstance(bl, dict):
                if 'start' in bl and 'end' in bl:
                    p0 = (float(bl['start'][0]), float(bl['start'][1]))
                    p1 = (float(bl['end'][0]), float(bl['end'][1]))
                elif {'x1', 'y1', 'x2', 'y2'} <= set(bl.keys()):
                    p0 = (float(bl['x1']), float(bl['y1']))
                    p1 = (float(bl['x2']), float(bl['y2']))
                else:
                    continue
            elif isinstance(bl, (list, tuple)) and len(bl) == 2:
                p0 = (float(bl[0][0]), float(bl[0][1]))
                p1 = (float(bl[1][0]), float(bl[1][1]))
            else:
                continue
            msp.add_line(p0, p1, dxfattribs={'layer': 'BEND_LINES', 'color': 1, 'linetype': 'HIDDEN'})
            bend_lines_written += 1

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(target))
    net_area = max(0.0, outer_area - holes_area)
    return {
        'path': str(target),
        'contour_kind': kind,
        'outer_area_mm2': round(outer_area, 3),
        'holes_area_mm2': round(holes_area, 3),
        'net_area_mm2': round(net_area, 3),
        'hole_count': hole_count,
        'bend_lines_written': bend_lines_written,
        'bbox_length_mm': round(bbox_l, 3),
        'bbox_width_mm': round(bbox_w, 3),
    }


def normalize_multibody_cut_list(
    part_record: dict[str, Any],
    *,
    default_material: str = '碳钢板 (Q235B)',
    default_density: float = 7.85,
) -> dict[str, Any]:
    """Normalize a single/multi-body sheet part and optional weldment cut-list items."""
    name = str(part_record.get('name') or 'part').strip() or 'part'
    cfg_label = str(part_record.get('configuration') or '默认').strip() or '默认'
    base_qty = int(part_record.get('unit_qty') or part_record.get('qty') or 1)
    base_mat = str(part_record.get('material') or default_material)

    weldment_rows: list[dict[str, Any]] = []
    for idx, w in enumerate(part_record.get('weldment_cut_list') or (), start=1):
        if not isinstance(w, dict):
            continue
        w_qty = int(w.get('quantity') or w.get('qty') or 1) * base_qty
        ang1 = float(w.get('angle1_deg', w.get('angle1', 90.0)) or 90.0)
        ang2 = float(w.get('angle2_deg', w.get('angle2', 90.0)) or 90.0)
        len_mm = float(w.get('length_mm') or 0.0)
        prof = str(w.get('profile_spec') or w.get('description') or w.get('item_name') or '型材').strip()
        weldment_rows.append({
            'parent_part': name,
            'item_name': str(w.get('item_name') or f'{name}-型材{idx}').strip(),
            'profile_spec': prof,
            'length_mm': round(len_mm, 2),
            'angle1_deg': round(ang1, 1),
            'angle2_deg': round(ang2, 1),
            'unit_qty': w_qty,
            'material': str(w.get('material') or base_mat),
            'mass_kg': w.get('mass_kg'),
            'category': 'weldment_member',
            'source_sha256': str(part_record.get('source_sha256') or ''),
        })

    sheet_bodies: list[dict[str, Any]] = []
    raw_bodies = part_record.get('bodies')
    if isinstance(raw_bodies, list) and raw_bodies:
        sm_bodies = [b for b in raw_bodies if isinstance(b, dict) and b.get('is_sheet_metal', True)]
        is_multi = len(sm_bodies) > 1 or bool(part_record.get('is_multibody')) or bool(weldment_rows)
        for b_idx, b in enumerate(raw_bodies, start=1):
            if not isinstance(b, dict):
                continue
            if not bool(b.get('is_sheet_metal', True)):
                if b.get('length_mm'):
                    weldment_rows.append({
                        'parent_part': name,
                        'item_name': str(b.get('body_name') or f'{name}-型材实体{b_idx}').strip(),
                        'profile_spec': str(b.get('profile_spec') or b.get('category') or '结构型材'),
                        'length_mm': round(float(b.get('length_mm') or 0.0), 2),
                        'angle1_deg': round(float(b.get('angle1_deg', 90.0) or 90.0), 1),
                        'angle2_deg': round(float(b.get('angle2_deg', 90.0) or 90.0), 1),
                        'unit_qty': int(b.get('unit_qty') or b.get('qty') or 1) * base_qty,
                        'material': str(b.get('material') or base_mat),
                        'mass_kg': b.get('mass_kg'),
                        'category': 'weldment_member',
                        'source_sha256': str(part_record.get('source_sha256') or ''),
                    })
                continue
            b_name = str(b.get('body_name') or f'Entity{b_idx}').strip()
            exp_name = f'{name}__{b_name}' if is_multi else name
            merged = dict(part_record)
            merged.pop('bodies', None)
            merged.pop('weldment_cut_list', None)
            merged.update(b)
            merged['parent_name'] = name
            merged['body_name'] = b_name
            merged['export_name'] = exp_name
            merged['unit_qty'] = int(b.get('unit_qty') or b.get('qty') or 1) * base_qty
            merged['material'] = str(b.get('material') or base_mat)
            merged['configuration'] = cfg_label
            sheet_bodies.append(merged)
    elif bool(part_record.get('is_sheet_metal', True)):
        single = dict(part_record)
        single.setdefault('parent_name', name)
        single.setdefault('body_name', '')
        single.setdefault('export_name', name)
        sheet_bodies.append(single)

    return {
        'sheet_bodies': sheet_bodies,
        'weldment_cut_list': weldment_rows,
        'is_multibody': len(sheet_bodies) > 1 or bool(weldment_rows) or bool(part_record.get('is_multibody')),
    }


def extract_sw_multibody_and_cutlist(
    model: Any,
    part_doc: Any,
    features: list[Any],
    ftypes: list[str],
    sw_mod: Any,
    module: Any,
) -> dict[str, Any]:
    """Read-only extraction of SolidWorks bend angles/radii and weldment CutListFolder entries."""
    bend_angles: list[dict[str, Any]] = []
    cut_list_items: list[dict[str, Any]] = []
    sheet_bodies: list[dict[str, Any]] = []

    try:
        raw_bodies = part_doc.GetBodies2(0, True) or ()
        for b_idx, rb in enumerate(raw_bodies, start=1):
            try:
                is_sm = bool(rb.IsSheetMetal())
            except Exception:
                is_sm = False
            try:
                bname = str(sw_mod._com_read(rb, 'Name') or f'Body{b_idx}')
            except Exception:
                bname = f'Body{b_idx}'
            if is_sm:
                sheet_bodies.append({'body_name': bname, 'is_sheet_metal': True})
    except Exception:
        pass

    for feat, ftype in zip(features or (), ftypes or ()):
        if ftype in {'OneBend', 'SMEdgeFlange', 'EdgeFlange', 'SketchBend', 'SM3dBend'}:
            ang_deg = 90.0
            rad_mm = None
            try:
                defn = feat.GetDefinition()
                if defn is not None and hasattr(defn, 'BendAngle'):
                    ang_rad = float(defn.BendAngle)
                    if math.isfinite(ang_rad) and ang_rad > 0:
                        ang_deg = round(math.degrees(ang_rad), 3)
                if defn is not None and hasattr(defn, 'BendRadius'):
                    r_m = float(defn.BendRadius)
                    if math.isfinite(r_m) and r_m > 0:
                        rad_mm = round(r_m * 1000.0, 3)
            except Exception:
                pass
            item: dict[str, Any] = {'angle_degrees': ang_deg}
            if rad_mm is not None:
                item['radius_mm'] = rad_mm
            bend_angles.append(item)
        elif ftype == 'CutListFolder':
            try:
                sub_name = str(sw_mod._com_read(feat, 'Name') or '').strip()
                cpm = feat.CustomPropertyManager
                if cpm is None:
                    continue
                props: dict[str, str] = {}
                for prop_k in (
                    'LENGTH',
                    'ANGLE1',
                    'ANGLE2',
                    'QUANTITY',
                    'DESCRIPTION',
                    'MATERIAL',
                    'Bounding Box Length',
                    'Bounding Box Width',
                    'Sheet Metal Thickness',
                ):
                    try:
                        res = cpm.Get4(prop_k, False, '', '')
                        val = res[2] if isinstance(res, tuple) and len(res) >= 3 else ''
                        if str(val or '').strip():
                            props[prop_k] = str(val).strip()
                    except Exception:
                        pass
                if props.get('LENGTH') or props.get('ANGLE1') or props.get('DESCRIPTION'):
                    def _num(s: str, default: float = 0.0) -> float:
                        try:
                            return float(str(s).replace('mm', '').replace('°', '').strip())
                        except ValueError:
                            return default

                    cut_list_items.append({
                        'item_name': sub_name or props.get('DESCRIPTION') or '切割清单项',
                        'profile_spec': props.get('DESCRIPTION') or sub_name or '结构型材',
                        'length_mm': round(_num(props.get('LENGTH', '0'), 0.0), 2),
                        'angle1_deg': round(_num(props.get('ANGLE1', '90'), 90.0), 1),
                        'angle2_deg': round(_num(props.get('ANGLE2', '90'), 90.0), 1),
                        'quantity': int(max(1.0, round(_num(props.get('QUANTITY', '1'), 1.0)))),
                        'material': props.get('MATERIAL') or '',
                    })
            except Exception:
                pass

    return {
        'bend_angles': bend_angles,
        'weldment_cut_list': cut_list_items,
        'sheet_body_names': [b['body_name'] for b in sheet_bodies],
        'is_multibody_sheet': len(sheet_bodies) > 1,
    }
