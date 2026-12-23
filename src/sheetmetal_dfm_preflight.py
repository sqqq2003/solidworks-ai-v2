# -*- coding: utf-8 -*-
"""钣金可制造性（DFM）确定性预检：孔径/孔边距/孔到折弯线/最短折边/折弯内R/设备台面与非90°工艺核对。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

from factory_craft_settings import load_craft_config, match_craft_bend_rule
from multibody_and_bend_support import evaluate_part_bends
from sheet_cad_delivery import audit_cutting_dxf

DEFAULT_DFM_RULES: dict[str, float | bool] = {
    'min_hole_diameter_ratio_warn': 1.0,
    'min_hole_diameter_ratio_error': 0.8,
    'min_hole_to_edge_ratio_warn': 1.5,
    'min_hole_to_edge_ratio_error': 1.0,
    'min_hole_to_bend_t_factor': 2.0,
    'v_die_thickness_factor': 8.0,
    'min_bend_radius_ratio_warn': 0.5,
    'laser_bed_length_mm': 3000.0,
    'laser_bed_width_mm': 1500.0,
    'require_confirmed_non_90_rule': True,
}


def _pt_seg_dist(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    sq = dx * dx + dy * dy
    if sq <= 1e-18:
        return math.hypot(pt[0] - a[0], pt[1] - a[1])
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / sq))
    qx = a[0] + t * dx
    qy = a[1] + t * dy
    return math.hypot(pt[0] - qx, pt[1] - qy)


def _angle_on_ccw_arc(ang_deg: float, start_deg: float, end_deg: float) -> bool:
    s = start_deg % 360.0
    e = end_deg % 360.0
    a = ang_deg % 360.0
    span = (e - s) % 360.0
    if span <= 1e-9:
        return True
    off = (a - s) % 360.0
    return off <= span + 1e-6


def _pt_arc_dist(pt: tuple[float, float], center: tuple[float, float], radius: float, start_deg: float, end_deg: float) -> float:
    ang = math.degrees(math.atan2(pt[1] - center[1], pt[0] - center[0]))
    if _angle_on_ccw_arc(ang, start_deg, end_deg):
        return abs(math.hypot(pt[0] - center[0], pt[1] - center[1]) - radius)
    p0 = (center[0] + radius * math.cos(math.radians(start_deg)), center[1] + radius * math.sin(math.radians(start_deg)))
    p1 = (center[0] + radius * math.cos(math.radians(end_deg)), center[1] + radius * math.sin(math.radians(end_deg)))
    return min(math.hypot(pt[0] - p0[0], pt[1] - p0[1]), math.hypot(pt[0] - p1[0], pt[1] - p1[1]))


def _extract_dxf_primitives(dxf_path: Path) -> dict[str, Any]:
    import ezdxf
    from ezdxf import bbox
    from dxf_extract.geometry import UNITS_TO_MM

    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    unit_info = UNITS_TO_MM.get(doc.units)
    factor = float(unit_info[0]) if unit_info else 1.0

    line_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    arcs: list[dict[str, Any]] = []
    circles: list[dict[str, Any]] = []
    bend_like_lines: list[dict[str, Any]] = []
    all_draw_entities: list[Any] = []

    def _visit_poly(poly: Any) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
        for ve in poly.virtual_entities():
            vkind = ve.dxftype()
            if vkind == 'LINE':
                p = (float(ve.dxf.start[0]) * factor, float(ve.dxf.start[1]) * factor)
                q = (float(ve.dxf.end[0]) * factor, float(ve.dxf.end[1]) * factor)
                if math.dist(p, q) > 1e-6:
                    segs.append((p, q))
            elif vkind == 'ARC':
                c = ve.ocs().to_wcs(ve.dxf.center)
                c_mm = (float(c[0]) * factor, float(c[1]) * factor)
                r_mm = float(ve.dxf.radius) * factor
                arcs.append({
                    'center': c_mm,
                    'radius': r_mm,
                    'start_deg': float(ve.dxf.start_angle),
                    'end_deg': float(ve.dxf.end_angle),
                })
        return segs

    for e in msp:
        kind = e.dxftype()
        if kind in {'LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'POLYLINE'}:
            all_draw_entities.append(e)
        if kind in {'LWPOLYLINE', 'POLYLINE'}:
            line_segs.extend(_visit_poly(e))
        elif kind == 'LINE':
            p = (float(e.dxf.start[0]) * factor, float(e.dxf.start[1]) * factor)
            q = (float(e.dxf.end[0]) * factor, float(e.dxf.end[1]) * factor)
            if math.dist(p, q) <= 1e-6:
                continue
            layer = str(e.dxf.get('layer', '0') or '0')
            color = int(e.dxf.get('color', 256) or 256)
            ltype = str(e.dxf.get('linetype', 'BYLAYER') or 'BYLAYER').upper()
            is_bend_meta = (
                'BEND' in layer.upper()
                or '折弯' in layer
                or color == 1
                or any(k in ltype for k in ('HIDDEN', 'DASH', 'CENTER'))
            )
            if is_bend_meta:
                bend_like_lines.append({'start': p, 'end': q, 'source': 'bend_meta'})
            else:
                line_segs.append((p, q))
        elif kind == 'ARC':
            c = e.ocs().to_wcs(e.dxf.center)
            arcs.append({
                'center': (float(c[0]) * factor, float(c[1]) * factor),
                'radius': float(e.dxf.radius) * factor,
                'start_deg': float(e.dxf.start_angle),
                'end_deg': float(e.dxf.end_angle),
            })
        elif kind == 'CIRCLE':
            c = e.ocs().to_wcs(e.dxf.center)
            r_mm = float(e.dxf.radius) * factor
            circles.append({
                'cx': float(c[0]) * factor,
                'cy': float(c[1]) * factor,
                'radius_mm': r_mm,
                'diameter_mm': 2.0 * r_mm,
            })

    ext = bbox.extents(all_draw_entities) if all_draw_entities else bbox.BoundingBox()
    if ext.has_data:
        dx = float(ext.extmax[0] - ext.extmin[0]) * factor
        dy = float(ext.extmax[1] - ext.extmin[1]) * factor
        bbox_dims = (max(dx, dy), min(dx, dy))
        min_x = float(ext.extmin[0]) * factor
        min_y = float(ext.extmin[1]) * factor
        max_x = float(ext.extmax[0]) * factor
        max_y = float(ext.extmax[1]) * factor
    else:
        bbox_dims = (0.0, 0.0)
        min_x = min_y = max_x = max_y = 0.0

    return {
        'factor': factor,
        'line_segs': line_segs,
        'arcs': arcs,
        'circles': circles,
        'bend_like_lines': bend_like_lines,
        'bbox_dims': bbox_dims,
        'bbox_rect': (min_x, min_y, max_x, max_y),
    }


def _norm_seg_key(a: tuple[float, float], b: tuple[float, float]) -> tuple[tuple[int, int], tuple[int, int]]:
    pa = (int(round(a[0] * 100.0)), int(round(a[1] * 100.0)))
    pb = (int(round(b[0] * 100.0)), int(round(b[1] * 100.0)))
    return (pa, pb) if pa <= pb else (pb, pa)


def _extract_bend_segments(
    explicit_bend_lines: list[Any] | None,
    bend_ref_path: Path | None,
    cutting_line_segs: list[tuple[tuple[float, float], tuple[float, float]]],
    cutting_bend_lines: list[dict[str, Any]],
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()

    def _add_pair(p0: tuple[float, float], p1: tuple[float, float]) -> None:
        if math.dist(p0, p1) <= 0.1:
            return
        k = _norm_seg_key(p0, p1)
        if k not in seen:
            seen.add(k)
            segs.append((p0, p1))

    for bl in explicit_bend_lines or ():
        if isinstance(bl, dict):
            if 'start' in bl and 'end' in bl:
                _add_pair((float(bl['start'][0]), float(bl['start'][1])), (float(bl['end'][0]), float(bl['end'][1])))
            elif {'x1', 'y1', 'x2', 'y2'} <= set(bl.keys()):
                _add_pair((float(bl['x1']), float(bl['y1'])), (float(bl['x2']), float(bl['y2'])))
        elif isinstance(bl, (list, tuple)) and len(bl) == 2:
            _add_pair((float(bl[0][0]), float(bl[0][1])), (float(bl[1][0]), float(bl[1][1])))

    for row in cutting_bend_lines:
        _add_pair(row['start'], row['end'])

    if bend_ref_path is not None and bend_ref_path.is_file():
        ref_geom = _extract_dxf_primitives(bend_ref_path)
        for row in ref_geom['bend_like_lines']:
            _add_pair(row['start'], row['end'])
        if not ref_geom['bend_like_lines']:
            cut_keys = {_norm_seg_key(a, b) for a, b in cutting_line_segs}
            for a, b in ref_geom['line_segs']:
                if _norm_seg_key(a, b) not in cut_keys:
                    _add_pair(a, b)
    return segs


def _ray_to_seg_distance(
    origin: tuple[float, float],
    direction: tuple[float, float],
    seg: tuple[tuple[float, float], tuple[float, float]],
) -> float | None:
    """Return distance t > 1e-4 along unit ray origin + t*direction intersecting seg."""
    (x1, y1), (x2, y2) = seg
    rx, ry = direction
    sx, sy = x2 - x1, y2 - y1
    denom = rx * (-sy) - ry * (-sx)
    if abs(denom) <= 1e-9:
        return None
    wx, wy = x1 - origin[0], y1 - origin[1]
    t = (wx * (-sy) - wy * (-sx)) / denom
    u = (rx * wy - ry * wx) / denom
    if t > 1e-4 and -1e-6 <= u <= 1.0 + 1e-6:
        return float(t)
    return None


def inspect_dxf_dfm(
    dxf_path: str | Path,
    *,
    thickness_mm: float,
    radius_mm: float = 1.0,
    bend_reference_dxf: str | Path | None = None,
    bend_angles_deg: list[Any] | tuple[Any, ...] | None = None,
    bend_lines: list[Any] | None = None,
    bend_rule_confirmed: bool | None = None,
    craft_cfg: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run deterministic DFM preflight on one cutting DXF + optional bend-reference DXF."""
    dxf_p = Path(dxf_path).expanduser().resolve(strict=True)
    if isinstance(thickness_mm, bool) or float(thickness_mm) <= 0:
        raise ValueError(f'DFM 预检需要正数板厚 thickness_mm：{thickness_mm}')
    t_mm = float(thickness_mm)
    r_mm = float(radius_mm)

    cfg = copy.deepcopy(DEFAULT_DFM_RULES)
    if isinstance(rules, dict):
        cfg.update(rules)

    geom = _extract_dxf_primitives(dxf_p)
    ref_p = Path(bend_reference_dxf).expanduser().resolve() if bend_reference_dxf else None
    bend_segs = _extract_bend_segments(bend_lines, ref_p, geom['line_segs'], geom['bend_like_lines'])

    findings: list[dict[str, Any]] = []

    def add_finding(code: str, severity: str, message: str, **details: Any) -> None:
        findings.append({
            'code': code,
            'severity': severity,
            'message': message,
            **details,
        })

    # 1) Cutting topology audit (ignore native_flat_size_not_supplied)
    try:
        topo_audit = audit_cutting_dxf(dxf_p)
        topo_issues = [i for i in (topo_audit.get('issues') or ()) if i != 'native_flat_size_not_supplied']
        if topo_issues:
            add_finding(
                'cutting_topology_defect',
                'error',
                f"激光轮廓拓扑存在缺陷：{', '.join(topo_issues)}",
                topology_issues=topo_issues,
            )
    except Exception as exc:
        add_finding('cutting_topology_defect', 'error', f'无法完成 DXF 拓扑核验：{exc}')

    # 2) Blank envelope vs laser bed
    max_len, max_wid = geom['bbox_dims']
    bed_l = float(cfg['laser_bed_length_mm'])
    bed_w = float(cfg['laser_bed_width_mm'])
    if max_len > bed_l + 1e-3 or max_wid > bed_w + 1e-3:
        add_finding(
            'blank_exceeds_laser_bed',
            'error',
            f'展开料片尺寸 {max_len:.1f}x{max_wid:.1f}mm 超出激光床台面 ({bed_l:g}x{bed_w:g}mm)',
            blank_mm=[round(max_len, 2), round(max_wid, 2)],
            bed_mm=[bed_l, bed_w],
        )

    # 3) Bend radius check (respect shop-confirmed bend rule)
    confirmed = bend_rule_confirmed
    if confirmed is None:
        active_craft = craft_cfg if isinstance(craft_cfg, dict) else load_craft_config()
        matched = match_craft_bend_rule(t_mm, r_mm, 90.0, cfg=active_craft)
        confirmed = matched.get('status') == 'ready'

    if r_mm <= 0.0:
        add_finding(
            'invalid_bend_radius',
            'error',
            f'折弯内R={r_mm:g}mm 非法（须大于 0）',
            radius_mm=r_mm,
            thickness_mm=t_mm,
        )
    elif r_mm < float(cfg['min_bend_radius_ratio_warn']) * t_mm and not confirmed:
        add_finding(
            'bend_radius_too_tight',
            'warning',
            f'内R={r_mm:g}mm 小于 {cfg["min_bend_radius_ratio_warn"]:g}*T ({float(cfg["min_bend_radius_ratio_warn"]) * t_mm:g}mm) 且未命中本厂已确认规则，折弯外侧易拉裂',
            radius_mm=r_mm,
            thickness_mm=t_mm,
        )

    # 4) Non-90 degree bend rule check
    bend_eval: dict[str, Any] | None = None
    if bend_angles_deg:
        bend_eval = evaluate_part_bends(t_mm, r_mm, list(bend_angles_deg), craft_cfg=craft_cfg)
        if cfg.get('require_confirmed_non_90_rule', True) and bend_eval['has_non_90_bends'] and not bend_eval['all_bends_confirmed']:
            unconf = [b['angle_degrees'] for b in bend_eval['bends'] if not b['is_90_deg'] and b['needs_shop_confirmation']]
            if unconf:
                add_finding(
                    'unconfirmed_non_90_bend_rule',
                    'error',
                    f"含非 90° 折弯角度 ({', '.join(f'{a:g}°' for a in unconf)}) 未命中本厂已确认扣除规则，禁止默认 K 因子展开",
                    unconfirmed_angles_deg=unconf,
                )

    # 5) Circle hole checks: diameter, hole-to-edge, hole-to-bend
    outer_segs = list(geom['line_segs'])
    outer_arcs = list(geom['arcs'])
    for h_idx, h in enumerate(geom['circles'], start=1):
        diam = h['diameter_mm']
        hr = h['radius_mm']
        center = (h['cx'], h['cy'])

        if diam < float(cfg['min_hole_diameter_ratio_error']) * t_mm - 1e-6:
            add_finding(
                'hole_diameter_too_small',
                'error',
                f'孔 #{h_idx} Ø{diam:.2f}mm < {cfg["min_hole_diameter_ratio_error"]:g}*T ({float(cfg["min_hole_diameter_ratio_error"]) * t_mm:.2f}mm)，极易堵渣挂瘤或冲针折断',
                hole_index=h_idx,
                diameter_mm=round(diam, 3),
                min_error_mm=round(float(cfg['min_hole_diameter_ratio_error']) * t_mm, 3),
            )
        elif diam < float(cfg['min_hole_diameter_ratio_warn']) * t_mm - 1e-6:
            add_finding(
                'hole_diameter_too_small',
                'warning',
                f'孔 #{h_idx} Ø{diam:.2f}mm < 1.0*T ({t_mm:.2f}mm)，激光穿透/割圆质量风险偏高',
                hole_index=h_idx,
                diameter_mm=round(diam, 3),
                min_warn_mm=round(float(cfg['min_hole_diameter_ratio_warn']) * t_mm, 3),
            )

        if outer_segs or outer_arcs:
            edge_dists = [_pt_seg_dist(center, s[0], s[1]) for s in outer_segs]
            edge_dists.extend(
                _pt_arc_dist(center, ac['center'], ac['radius'], ac['start_deg'], ac['end_deg'])
                for ac in outer_arcs
            )
            wall_to_edge = min(edge_dists) - hr
            if wall_to_edge < float(cfg['min_hole_to_edge_ratio_error']) * t_mm - 1e-6:
                add_finding(
                    'hole_too_close_to_edge',
                    'error',
                    f'孔 #{h_idx} (Ø{diam:.1f}) 孔壁距外轮廓仅 {wall_to_edge:.2f}mm < 1.0*T ({t_mm:.2f}mm)，易撕裂烧边',
                    hole_index=h_idx,
                    wall_distance_mm=round(wall_to_edge, 3),
                )
            elif wall_to_edge < float(cfg['min_hole_to_edge_ratio_warn']) * t_mm - 1e-6:
                add_finding(
                    'hole_too_close_to_edge',
                    'warning',
                    f'孔 #{h_idx} (Ø{diam:.1f}) 孔壁距外轮廓 {wall_to_edge:.2f}mm < 1.5*T ({1.5 * t_mm:.2f}mm)',
                    hole_index=h_idx,
                    wall_distance_mm=round(wall_to_edge, 3),
                )

        if bend_segs:
            wall_to_bend = min(_pt_seg_dist(center, b[0], b[1]) for b in bend_segs) - hr
            bend_limit = float(cfg['min_hole_to_bend_t_factor']) * t_mm + max(0.0, r_mm)
            if wall_to_bend < bend_limit - 1e-6:
                add_finding(
                    'hole_too_close_to_bend',
                    'error',
                    f'孔 #{h_idx} (Ø{diam:.1f}) 孔壁距折弯线仅 {wall_to_bend:.2f}mm < 2*T+R ({bend_limit:.2f}mm)，折弯时孔会严重拉椭圆变形',
                    hole_index=h_idx,
                    wall_to_bend_mm=round(wall_to_bend, 3),
                    min_required_mm=round(bend_limit, 3),
                )

    # 6) Minimum flange width along bend normal vs V-die
    min_flange = max(4.0 * t_mm, 0.5 * (float(cfg['v_die_thickness_factor']) * t_mm) + t_mm)
    for b_idx, b_seg in enumerate(bend_segs, start=1):
        (x0, y0), (x1, y1) = b_seg
        blen = math.hypot(x1 - x0, y1 - y0)
        if blen <= 1e-6:
            continue
        mid = ((x0 + x1) * 0.5, (y0 + y1) * 0.5)
        nx, ny = -(y1 - y0) / blen, (x1 - x0) / blen
        other_targets = list(outer_segs) + [ob for j, ob in enumerate(bend_segs, start=1) if j != b_idx]
        side_spans: list[float] = []
        for sign in (1.0, -1.0):
            hits = [
                d for d in (
                    _ray_to_seg_distance(mid, (sign * nx, sign * ny), seg)
                    for seg in other_targets
                )
                if d is not None
            ]
            if hits:
                side_spans.append(min(hits))
        if side_spans:
            min_side = min(side_spans)
            if min_side < min_flange - 1e-6:
                add_finding(
                    'flange_too_short_for_v_die',
                    'error',
                    f'折弯线 #{b_idx} 最短折边/翻边仅 {min_side:.2f}mm < V槽最低支撑宽度 {min_flange:.2f}mm，上折弯机极易滑入V口飞件',
                    bend_index=b_idx,
                    min_flange_mm=round(min_side, 3),
                    required_flange_mm=round(min_flange, 3),
                )

    error_count = sum(1 for f in findings if f['severity'] == 'error')
    warning_count = sum(1 for f in findings if f['severity'] == 'warning')
    return {
        'schema_version': 1,
        'artifact_type': 'dfm_preflight_report',
        'dxf_path': str(dxf_p),
        'thickness_mm': t_mm,
        'radius_mm': r_mm,
        'hole_count': len(geom['circles']),
        'bend_line_count': len(bend_segs),
        'blank_dims_mm': [round(max_len, 2), round(max_wid, 2)],
        'bend_evaluation': bend_eval,
        'findings': findings,
        'error_count': error_count,
        'warning_count': warning_count,
        'passed_preflight': error_count == 0,
        'status': 'review_required' if error_count == 0 else 'failed',
        'production_approved': False,
    }


def _resolve_laser_manifest(pack_or_manifest: str | Path | dict[str, Any]) -> tuple[Path | None, dict[str, Any]]:
    if isinstance(pack_or_manifest, dict):
        return None, pack_or_manifest
    p = Path(pack_or_manifest).expanduser().resolve(strict=True)
    if p.is_file():
        data = json.loads(p.read_text(encoding='utf-8-sig'))
        return p.parent, data
    for cand in (
        p / 'laser_export_manifest.json',
        p / '01_整机激光下料' / 'laser_export_manifest.json',
    ):
        if cand.is_file():
            data = json.loads(cand.read_text(encoding='utf-8-sig'))
            return cand.parent, data
    raise FileNotFoundError(f'目录下未找到 laser_export_manifest.json：{p}')


def run_laser_pack_dfm_preflight(
    pack_or_manifest: str | Path | dict[str, Any],
    *,
    craft_cfg: dict[str, Any] | None = None,
    rules: dict[str, Any] | None = None,
    write_report: bool = True,
    report_out_path: str | Path | None = None,
) -> dict[str, Any]:
    """Run deterministic DFM preflight across all sheet parts in a laser export pack."""
    base_dir, manifest = _resolve_laser_manifest(pack_or_manifest)
    active_craft = craft_cfg if isinstance(craft_cfg, dict) else load_craft_config()

    part_reports: list[dict[str, Any]] = []
    total_errors = 0
    total_warnings = 0

    for row in manifest.get('sheet_parts') or ():
        if not isinstance(row, dict):
            continue
        dxf_raw = row.get('dxf_path') or (str(base_dir / str(row.get('dxf_relpath') or '')) if base_dir else '')
        if not dxf_raw:
            continue
        dxf_p = Path(dxf_raw)
        if not dxf_p.is_file() and base_dir is not None and row.get('dxf_relpath'):
            dxf_p = base_dir / str(row['dxf_relpath'])
        ref_p = None
        if base_dir is not None and row.get('bend_reference_relpath'):
            cand_ref = base_dir / str(row['bend_reference_relpath'])
            if cand_ref.is_file():
                ref_p = cand_ref
        rule_info = row.get('bend_rule') or {}
        bend_eval = row.get('bend_evaluation') if isinstance(row.get('bend_evaluation'), dict) else {}
        angles_arg = row.get('bend_angles_deg') or bend_eval.get('angles_deg') or None
        rep = inspect_dxf_dfm(
            dxf_p,
            thickness_mm=float(row.get('thickness_mm') or 4.0),
            radius_mm=float(row.get('radius_mm') or 1.0),
            bend_reference_dxf=ref_p,
            bend_angles_deg=angles_arg,
            bend_lines=row.get('bend_lines'),
            bend_rule_confirmed=bool(rule_info.get('confirmed')) if 'confirmed' in rule_info else None,
            craft_cfg=active_craft,
            rules=rules,
        )
        rep['part_name'] = str(row.get('name') or dxf_p.stem)
        part_reports.append(rep)
        total_errors += rep['error_count']
        total_warnings += rep['warning_count']

    passed = total_errors == 0
    out: dict[str, Any] = {
        'schema_version': 1,
        'artifact_type': 'dfm_preflight_report',
        'kind': 'laser_pack_dfm_preflight',
        'source_dir': str(base_dir) if base_dir else '',
        'parts_checked': len(part_reports),
        'error_count': total_errors,
        'warning_count': total_warnings,
        'passed_preflight': passed,
        'status': 'review_required' if passed else 'failed',
        'production_approved': False,
        'parts': part_reports,
    }

    target_json: Path | None = None
    if write_report:
        if report_out_path is not None:
            target_json = Path(report_out_path).expanduser().resolve()
        elif base_dir is not None:
            target_json = base_dir / 'dfm_preflight_report.json'
        if target_json is not None:
            target_json.parent.mkdir(parents=True, exist_ok=True)
            out['report_path'] = str(target_json)
            target_json.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding='utf-8')
    return out
