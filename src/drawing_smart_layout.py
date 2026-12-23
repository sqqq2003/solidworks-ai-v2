# -*- coding: utf-8 -*-
"""工程图智能版面比例建议、无碰撞标注重排、引线交叉消解与只读 DXF 碰撞审计。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

SHEET_SIZES_MM: dict[str, tuple[float, float]] = {
    'A4': (297.0, 210.0),
    'A3': (420.0, 297.0),
    'A2': (594.0, 420.0),
    'A1': (841.0, 594.0),
    'A0': (1189.0, 841.0),
}

STANDARD_SCALES: tuple[float, ...] = (1.0, 2.0, 2.5, 5.0, 10.0, 15.0, 20.0, 25.0, 50.0, 100.0)


def _pos_float(val: Any, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)) or float(val) <= 0:
        raise ValueError(f'{name} 必须是大于 0 的有限数值：{val!r}')
    return float(val)


def _box_intersects(a: tuple[float, float, float, float], b: tuple[float, float, float, float], tol: float = 1e-4) -> bool:
    return (min(a[2], b[2]) - max(a[0], b[0]) > tol) and (min(a[3], b[3]) - max(a[1], b[1]) > tol)


def _inflate_box(box: tuple[float, float, float, float], pad: float) -> tuple[float, float, float, float]:
    h = max(0.0, float(pad)) * 0.5
    return (box[0] - h, box[1] - h, box[2] + h, box[3] + h)


def _segments_cross(
    p1: tuple[float, float],
    q1: tuple[float, float],
    p2: tuple[float, float],
    q2: tuple[float, float],
) -> bool:
    """Return True if segment p1-q1 and segment p2-q2 properly intersect (not at shared endpoints)."""
    if min(math.dist(p1, p2), math.dist(p1, q2), math.dist(q1, p2), math.dist(q1, q2)) < 1e-6:
        return False

    def _orient(a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    o1 = _orient(p1, q1, p2)
    o2 = _orient(p1, q1, q2)
    o3 = _orient(p2, q2, p1)
    o4 = _orient(p2, q2, q1)
    if (o1 > 1e-7 and o2 < -1e-7 or o1 < -1e-7 and o2 > 1e-7) and (
        o3 > 1e-7 and o4 < -1e-7 or o3 < -1e-7 and o4 > 1e-7
    ):
        return True
    return False


def recommend_sheet_and_scale(
    model_extents_mm: list[float] | tuple[float, float, float],
    *,
    preferred_sheet: str = 'A3',
    title_block_mm: tuple[float, float] = (180.0, 56.0),
    bom_box_mm: tuple[float, float] = (180.0, 90.0),
    margin_mm: float = 15.0,
    view_gap_mm: float = 28.0,
) -> dict[str, Any]:
    """Recommend ISO sheet & standard scale for 3 orthographic views without colliding with title/BOM blocks."""
    if not isinstance(model_extents_mm, (list, tuple)) or len(model_extents_mm) != 3:
        raise ValueError('model_extents_mm 必须包含 (长, 宽, 高) 3 个正数')
    L = _pos_float(model_extents_mm[0], '长 model_extents_mm[0]')
    W = _pos_float(model_extents_mm[1], '宽 model_extents_mm[1]')
    H = _pos_float(model_extents_mm[2], '高 model_extents_mm[2]')
    pref = str(preferred_sheet or 'A3').strip().upper()
    if pref not in SHEET_SIZES_MM:
        raise ValueError(f'不支持的图幅 {preferred_sheet!r}，可选：{list(SHEET_SIZES_MM)}')

    tb_w, tb_h = _pos_float(title_block_mm[0], 'title_block_w'), _pos_float(title_block_mm[1], 'title_block_h')
    bom_w, bom_h = _pos_float(bom_box_mm[0], 'bom_box_w'), _pos_float(bom_box_mm[1], 'bom_box_h')
    marg = float(margin_mm)
    vgap = float(view_gap_mm)

    ordered_sheets = [pref] + [s for s in ('A4', 'A3', 'A2', 'A1', 'A0') if s != pref]
    # Prefer sheets >= preferred_sheet size before shrinking to smaller ones
    pref_area = SHEET_SIZES_MM[pref][0] * SHEET_SIZES_MM[pref][1]
    sheet_candidates = [pref] + [
        s for s in ('A2', 'A1', 'A0', 'A3', 'A4')
        if s != pref and (SHEET_SIZES_MM[s][0] * SHEET_SIZES_MM[s][1] >= pref_area)
    ]

    valid_options: list[dict[str, Any]] = []
    for sh in ordered_sheets:
        sw, sh_h = SHEET_SIZES_MM[sh]
        usable_x0, usable_y0 = marg, marg
        usable_x1, usable_y1 = sw - marg, sh_h - marg
        keepouts = [
            {'id': 'title_block', 'bbox': [usable_x1 - tb_w, usable_y0, usable_x1, usable_y0 + tb_h]},
            {'id': 'bom_table', 'bbox': [usable_x1 - bom_w, usable_y0 + tb_h + 4.0, usable_x1, usable_y0 + tb_h + 4.0 + bom_h]},
        ]
        for denom in STANDARD_SCALES:
            fw, fh = L / denom, H / denom
            tw, th = L / denom, W / denom
            sw_view, sh_view = W / denom, H / denom

            # Standard first-angle layout: top above front, side to the right of front
            front_x0 = usable_x0 + 18.0
            top_y0 = usable_y0 + 18.0
            top_y1 = top_y0 + th
            front_y0 = top_y1 + vgap
            front_y1 = front_y0 + fh
            side_x0 = front_x0 + fw + vgap
            side_x1 = side_x0 + sw_view

            if side_x1 > usable_x1 or front_y1 > usable_y1:
                continue

            v_boxes = {
                'front': [round(front_x0, 2), round(front_y0, 2), round(front_x0 + fw, 2), round(front_y1, 2)],
                'top': [round(front_x0, 2), round(top_y0, 2), round(front_x0 + tw, 2), round(top_y1, 2)],
                'side': [round(side_x0, 2), round(front_y0, 2), round(side_x1, 2), round(front_y0 + sh_view, 2)],
            }
            hits_keepout = any(
                _box_intersects(tuple(vb), tuple(ko['bbox']))  # type: ignore[arg-type]
                for vb in v_boxes.values()
                for ko in keepouts
            )
            if not hits_keepout:
                valid_options.append({
                    'sheet': sh,
                    'sheet_size_mm': [sw, sh_h],
                    'scale': f'1:{denom:g}',
                    'denominator': denom,
                    'view_boxes': v_boxes,
                    'keepout_zones': keepouts,
                    'sheet_bounds': [0.0, 0.0, sw, sh_h],
                })
                break

    # Pick first candidate in sheet_candidates order (preferred sheet first, else next larger sheet)
    picked = None
    for s in sheet_candidates:
        picked = next((opt for opt in valid_options if opt['sheet'] == s), None)
        if picked is not None:
            break
    if picked is None and valid_options:
        picked = valid_options[0]

    if picked is None:
        # Fallback: largest scale on A0 even if tight
        sw, sh_h = SHEET_SIZES_MM['A0']
        picked = {
            'sheet': 'A0',
            'sheet_size_mm': [sw, sh_h],
            'scale': '1:100',
            'denominator': 100.0,
            'view_boxes': {},
            'keepout_zones': [
                {'id': 'title_block', 'bbox': [sw - marg - tb_w, marg, sw - marg, marg + tb_h]},
            ],
            'sheet_bounds': [0.0, 0.0, sw, sh_h],
        }

    return {
        'schema_version': 1,
        'artifact_type': 'drawing_layout_report',
        'kind': 'sheet_and_scale_recommendation',
        'model_extents_mm': [L, W, H],
        'preferred_sheet': pref,
        'fits_preferred_sheet': picked['sheet'] == pref and bool(picked['view_boxes']),
        'sheet': picked['sheet'],
        'scale': picked['scale'],
        'denominator': picked['denominator'],
        'sheet_bounds': picked['sheet_bounds'],
        'view_boxes': picked['view_boxes'],
        'keepout_zones': picked['keepout_zones'],
        'alternatives': valid_options,
        'cad_executed': False,
        'production_approved': False,
    }


def _normalize_annotation_item(raw: dict[str, Any], idx: int) -> dict[str, Any]:
    iid = str(raw.get('id') or f'ann_{idx}').strip()
    kind = str(raw.get('kind') or 'dimension').strip().lower()
    if 'bbox' in raw and raw['bbox'] is not None:
        b = [float(v) for v in raw['bbox']]
        if len(b) != 4:
            raise ValueError(f'标注 {iid} bbox 必须包含 4 个坐标')
        x0, x1 = min(b[0], b[2]), max(b[0], b[2])
        y0, y1 = min(b[1], b[3]), max(b[1], b[3])
    else:
        c = raw.get('center') or [0.0, 0.0]
        w = max(2.0, float(raw.get('width', 24.0)))
        h = max(2.0, float(raw.get('height', 10.0)))
        cx, cy = float(c[0]), float(c[1])
        x0, y0, x1, y1 = cx - w * 0.5, cy - h * 0.5, cx + w * 0.5, cy + h * 0.5

    anchor = None
    if raw.get('anchor') is not None:
        anc = raw['anchor']
        anchor = [float(anc[0]), float(anc[1])]

    return {
        'id': iid,
        'kind': kind,
        'orig_bbox': [x0, y0, x1, y1],
        'bbox': [x0, y0, x1, y1],
        'width': max(1.0, x1 - x0),
        'height': max(1.0, y1 - y0),
        'anchor': anchor,
        'allow_inside_view': bool(raw.get('allow_inside_view', False)),
        'locked': bool(raw.get('locked', False)),
    }


def _count_layout_metrics(
    norm_items: list[dict[str, Any]],
    keepouts: list[tuple[float, float, float, float]],
    views: list[tuple[float, float, float, float]],
    pad: float,
) -> tuple[int, int, int]:
    overlaps = 0
    for i in range(len(norm_items)):
        bi = _inflate_box(tuple(norm_items[i]['bbox']), pad)  # type: ignore[arg-type]
        for j in range(i + 1, len(norm_items)):
            bj = _inflate_box(tuple(norm_items[j]['bbox']), pad)  # type: ignore[arg-type]
            if _box_intersects(bi, bj):
                overlaps += 1

    ko_hits = 0
    for it in norm_items:
        b = tuple(it['bbox'])  # type: ignore[assignment]
        blocks = keepouts if it['allow_inside_view'] else (keepouts + views)
        for z in blocks:
            if _box_intersects(b, z):
                ko_hits += 1

    crossings = 0
    balloons = [it for it in norm_items if it.get('anchor') is not None]
    for i in range(len(balloons)):
        p1 = tuple(balloons[i]['anchor'])  # type: ignore[arg-type]
        bi = balloons[i]['bbox']
        q1 = ((bi[0] + bi[2]) * 0.5, (bi[1] + bi[3]) * 0.5)
        for j in range(i + 1, len(balloons)):
            p2 = tuple(balloons[j]['anchor'])  # type: ignore[arg-type]
            bj = balloons[j]['bbox']
            q2 = ((bj[0] + bj[2]) * 0.5, (bj[1] + bj[3]) * 0.5)
            if _segments_cross(p1, q1, p2, q2):
                crossings += 1

    return overlaps, ko_hits, crossings


def _clamp_box(
    bbox: list[float],
    bounds: tuple[float, float, float, float],
    edge_margin: float = 2.0,
) -> list[float]:
    sx0, sy0, sx1, sy1 = bounds
    w = bbox[2] - bbox[0]
    h = bbox[3] - bbox[1]
    min_x = sx0 + edge_margin
    max_x = max(min_x, sx1 - edge_margin - w)
    min_y = sy0 + edge_margin
    max_y = max(min_y, sy1 - edge_margin - h)
    x0 = min(max(bbox[0], min_x), max_x)
    y0 = min(max(bbox[1], min_y), max_y)
    return [x0, y0, x0 + w, y0 + h]


def solve_annotation_layout(
    items: list[dict[str, Any]],
    *,
    sheet_bounds: list[float] | tuple[float, float, float, float],
    keepout_zones: list[Any] | tuple[Any, ...] = (),
    view_boxes: list[Any] | tuple[Any, ...] | dict[str, Any] = (),
    padding_mm: float = 2.5,
    max_iterations: int = 40,
) -> dict[str, Any]:
    """Deterministically resolve annotation overlaps, keep-out collisions and balloon leader crossings."""
    if len(sheet_bounds) != 4:
        raise ValueError('sheet_bounds 必须包含 [x0, y0, x1, y1]')
    bounds = (float(sheet_bounds[0]), float(sheet_bounds[1]), float(sheet_bounds[2]), float(sheet_bounds[3]))
    pad = max(0.0, float(padding_mm))

    def _to_rect(z: Any) -> tuple[float, float, float, float]:
        raw = z.get('bbox') if isinstance(z, dict) else z
        return (min(float(raw[0]), float(raw[2])), min(float(raw[1]), float(raw[3])),
                max(float(raw[0]), float(raw[2])), max(float(raw[1]), float(raw[3])))

    keepouts = [_to_rect(z) for z in (keepout_zones or ())]
    raw_views = list(view_boxes.values()) if isinstance(view_boxes, dict) else list(view_boxes or ())
    views = [_to_rect(z) for z in raw_views]

    norm_items = [_normalize_annotation_item(dict(raw), i + 1) for i, raw in enumerate(items or ())]
    before_ov, before_ko, before_cross = _count_layout_metrics(norm_items, keepouts, views, pad)

    # Stage A: Keep-out & view interior pushout
    gap_out = max(pad, 1.5)
    for _pass in range(3):
        for it in norm_items:
            if it['locked']:
                continue
            blocks = keepouts if it['allow_inside_view'] else (keepouts + views)
            for z in blocks:
                if not _box_intersects(tuple(it['bbox']), z):  # type: ignore[arg-type]
                    continue
                w, h = it['width'], it['height']
                orig_cx = (it['orig_bbox'][0] + it['orig_bbox'][2]) * 0.5
                orig_cy = (it['orig_bbox'][1] + it['orig_bbox'][3]) * 0.5
                cands = [
                    [it['bbox'][0], z[3] + gap_out, it['bbox'][0] + w, z[3] + gap_out + h],  # above
                    [it['bbox'][0], z[1] - gap_out - h, it['bbox'][0] + w, z[1] - gap_out],  # below
                    [z[0] - gap_out - w, it['bbox'][1], z[0] - gap_out, it['bbox'][1] + h],  # left
                    [z[2] + gap_out, it['bbox'][1], z[2] + gap_out + w, it['bbox'][1] + h],  # right
                ]
                scored: list[tuple[int, float, list[float]]] = []
                for cand in cands:
                    clamped = _clamp_box(cand, bounds)
                    hits = sum(1 for oz in blocks if _box_intersects(tuple(clamped), oz))  # type: ignore[arg-type]
                    ccx = (clamped[0] + clamped[2]) * 0.5
                    ccy = (clamped[1] + clamped[3]) * 0.5
                    dist_orig = math.hypot(ccx - orig_cx, ccy - orig_cy)
                    scored.append((hits, dist_orig, clamped))
                scored.sort(key=lambda r: (r[0], r[1]))
                it['bbox'] = scored[0][2]

    def _run_deoverlap(allow_passes: int) -> None:
        half_step = max(pad, 1.0)
        for _ in range(max(1, allow_passes)):
            moved_any = False
            for i in range(len(norm_items)):
                for j in range(i + 1, len(norm_items)):
                    bi = norm_items[i]['bbox']
                    bj = norm_items[j]['bbox']
                    inf_i = _inflate_box(tuple(bi), pad)  # type: ignore[arg-type]
                    inf_j = _inflate_box(tuple(bj), pad)  # type: ignore[arg-type]
                    if not _box_intersects(inf_i, inf_j):
                        continue
                    ox = min(inf_i[2], inf_j[2]) - max(inf_i[0], inf_j[0]) + 0.5
                    oy = min(inf_i[3], inf_j[3]) - max(inf_i[1], inf_j[1]) + 0.5
                    if ox <= 0 or oy <= 0:
                        continue
                    cx_i, cy_i = (bi[0] + bi[2]) * 0.5, (bi[1] + bi[3]) * 0.5
                    cx_j, cy_j = (bj[0] + bj[2]) * 0.5, (bj[1] + bj[3]) * 0.5
                    sx = 1.0 if cx_j >= cx_i else -1.0
                    sy = 1.0 if cy_j >= cy_i else -1.0

                    blocks_i = keepouts if norm_items[i]['allow_inside_view'] else (keepouts + views)
                    blocks_j = keepouts if norm_items[j]['allow_inside_view'] else (keepouts + views)

                    def _try_shift(dx: float, dy: float) -> tuple[int, list[float], list[float]]:
                        if norm_items[i]['locked'] and norm_items[j]['locked']:
                            return (999, list(bi), list(bj))
                        if norm_items[i]['locked']:
                            ni = list(bi)
                            nj = _clamp_box([bj[0] + dx, bj[1] + dy, bj[2] + dx, bj[3] + dy], bounds)
                        elif norm_items[j]['locked']:
                            ni = _clamp_box([bi[0] - dx, bi[1] - dy, bi[2] - dx, bi[3] - dy], bounds)
                            nj = list(bj)
                        else:
                            ni = _clamp_box([bi[0] - dx * 0.5, bi[1] - dy * 0.5, bi[2] - dx * 0.5, bi[3] - dy * 0.5], bounds)
                            nj = _clamp_box([bj[0] + dx * 0.5, bj[1] + dy * 0.5, bj[2] + dx * 0.5, bj[3] + dy * 0.5], bounds)
                        pen = (
                            sum(1 for z in blocks_i if _box_intersects(tuple(ni), z))  # type: ignore[arg-type]
                            + sum(1 for z in blocks_j if _box_intersects(tuple(nj), z))  # type: ignore[arg-type]
                        )
                        still_ov = 1 if _box_intersects(_inflate_box(tuple(ni), pad), _inflate_box(tuple(nj), pad)) else 0  # type: ignore[arg-type]
                        return (still_ov * 10 + pen, ni, nj)

                    opt_y = _try_shift(0.0, sy * max(oy, half_step))
                    opt_x = _try_shift(sx * max(ox, half_step), 0.0)
                    chosen = opt_y if (opt_y[0], oy) <= (opt_x[0], ox) else opt_x
                    norm_items[i]['bbox'] = chosen[1]
                    norm_items[j]['bbox'] = chosen[2]
                    moved_any = True
            if not moved_any:
                break

    # Stage B: Pairwise de-overlap
    _run_deoverlap(max_iterations)

    # Stage C: 2-opt balloon leader uncrossing (swap balloon slot centers)
    balloon_idxs = [i for i, it in enumerate(norm_items) if it.get('anchor') is not None and not it['locked']]
    if len(balloon_idxs) >= 2:
        for _step in range(len(balloon_idxs) * len(balloon_idxs)):
            swapped = False
            _, _, cur_cross = _count_layout_metrics(norm_items, keepouts, views, pad)
            if cur_cross == 0:
                break
            for a_pos in range(len(balloon_idxs)):
                for b_pos in range(a_pos + 1, len(balloon_idxs)):
                    idx_a, idx_b = balloon_idxs[a_pos], balloon_idxs[b_pos]
                    it_a, it_b = norm_items[idx_a], norm_items[idx_b]
                    ba, bb = it_a['bbox'], it_b['bbox']
                    cxa, cya = (ba[0] + ba[2]) * 0.5, (ba[1] + ba[3]) * 0.5
                    cxb, cyb = (bb[0] + bb[2]) * 0.5, (bb[1] + bb[3]) * 0.5
                    p1, p2 = tuple(it_a['anchor']), tuple(it_b['anchor'])  # type: ignore[arg-type]
                    if not _segments_cross(p1, (cxa, cya), p2, (cxb, cyb)):
                        continue
                    wa, ha = it_a['width'], it_a['height']
                    wb, hb = it_b['width'], it_b['height']
                    new_ba = _clamp_box([cxb - wa * 0.5, cyb - ha * 0.5, cxb + wa * 0.5, cyb + ha * 0.5], bounds)
                    new_bb = _clamp_box([cxa - wb * 0.5, cya - hb * 0.5, cxa + wb * 0.5, cya + hb * 0.5], bounds)
                    it_a['bbox'], it_b['bbox'] = new_ba, new_bb
                    _, _, nxt_cross = _count_layout_metrics(norm_items, keepouts, views, pad)
                    if nxt_cross < cur_cross:
                        swapped = True
                        break
                    it_a['bbox'], it_b['bbox'] = ba, bb
                if swapped:
                    break
            if not swapped:
                break
        _run_deoverlap(min(10, max_iterations))

    after_ov, after_ko, after_cross = _count_layout_metrics(norm_items, keepouts, views, pad)
    proposed_moves: list[dict[str, Any]] = []
    out_items: list[dict[str, Any]] = []
    for it in norm_items:
        ob = it['orig_bbox']
        nb = [round(v, 3) for v in it['bbox']]
        dx = round(((nb[0] + nb[2]) - (ob[0] + ob[2])) * 0.5, 3)
        dy = round(((nb[1] + nb[3]) - (ob[1] + ob[3])) * 0.5, 3)
        moved = abs(dx) > 0.05 or abs(dy) > 0.05
        out_items.append({
            'id': it['id'],
            'kind': it['kind'],
            'orig_bbox': [round(v, 3) for v in ob],
            'bbox': nb,
            'center': [round((nb[0] + nb[2]) * 0.5, 3), round((nb[1] + nb[3]) * 0.5, 3)],
            'anchor': it['anchor'],
            'moved': moved,
            'delta_mm': [dx, dy],
        })
        if moved:
            proposed_moves.append({
                'id': it['id'],
                'kind': it['kind'],
                'delta_mm': [dx, dy],
                'new_center': [round((nb[0] + nb[2]) * 0.5, 3), round((nb[1] + nb[3]) * 0.5, 3)],
            })

    passed = after_ov == 0 and after_ko == 0 and after_cross == 0
    return {
        'schema_version': 1,
        'artifact_type': 'drawing_layout_report',
        'kind': 'annotation_collision_solver',
        'before_overlaps': before_ov,
        'after_overlaps': after_ov,
        'before_keepout_hits': before_ko,
        'after_keepout_hits': after_ko,
        'before_leader_crossings': before_cross,
        'after_leader_crossings': after_cross,
        'moved_count': len(proposed_moves),
        'passed_layout': passed,
        'items': out_items,
        'proposed_moves': proposed_moves,
        'status': 'review_required' if passed else 'failed',
        'cad_executed': False,
        'production_approved': False,
    }


def _scan_dxf_annotations(
    dxf_path: Path,
) -> tuple[Any, float, list[float], list[dict[str, Any]], dict[str, Any]]:
    import ezdxf
    from ezdxf import bbox as ezbbox
    from dxf_extract.geometry import UNITS_TO_MM

    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    unit_info = UNITS_TO_MM.get(doc.units)
    factor = float(unit_info[0]) if unit_info else 1.0

    all_ents = list(msp)
    ext = ezbbox.extents(all_ents) if all_ents else ezbbox.BoundingBox()
    if ext.has_data:
        sheet_bounds = [
            float(ext.extmin[0]) * factor - 10.0,
            float(ext.extmin[1]) * factor - 10.0,
            float(ext.extmax[0]) * factor + 10.0,
            float(ext.extmax[1]) * factor + 10.0,
        ]
    else:
        sheet_bounds = [0.0, 0.0, 420.0, 297.0]

    ann_items: list[dict[str, Any]] = []
    entity_by_id: dict[str, Any] = {}
    for idx, e in enumerate(all_ents, start=1):
        kind = e.dxftype()
        if kind not in {'TEXT', 'MTEXT', 'DIMENSION'}:
            continue
        if kind in {'TEXT', 'MTEXT'}:
            txt = (str(e.dxf.text or '') if kind == 'TEXT' else str(e.text or '')).strip()
            ins = e.dxf.insert
            raw_h = e.dxf.get('height', 3.5) if kind == 'TEXT' else e.dxf.get('char_height', 3.5)
            h = max(2.5, float(raw_h or 3.5) * factor)
            est_w = max(h * 1.5, len(txt) * h * 0.72)
            x = float(ins[0]) * factor
            y = float(ins[1]) * factor
            item_id = f'{kind}_{idx}'
            ann_items.append({
                'id': item_id,
                'kind': kind.lower(),
                'bbox': [x, y, x + est_w, y + h],
                'text': txt[:40],
            })
            entity_by_id[item_id] = e
        else:
            eb = ezbbox.extents([e])
            if eb.has_data:
                item_id = f'DIM_{idx}'
                ann_items.append({
                    'id': item_id,
                    'kind': 'dimension',
                    'bbox': [
                        float(eb.extmin[0]) * factor,
                        float(eb.extmin[1]) * factor,
                        float(eb.extmax[0]) * factor,
                        float(eb.extmax[1]) * factor,
                    ],
                })
                entity_by_id[item_id] = e
    return doc, factor, sheet_bounds, ann_items, entity_by_id


def audit_dxf_annotation_collisions(
    dxf_path: str | Path,
    *,
    keepout_zones: list[Any] | tuple[Any, ...] = (),
    padding_mm: float = 1.0,
    write_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Read-only DXF TEXT/MTEXT/DIMENSION bounding-box overlap & reflow solver."""
    dxf_p = Path(dxf_path).expanduser().resolve(strict=True)
    _doc, _factor, sheet_bounds, ann_items, _entities = _scan_dxf_annotations(dxf_p)

    solved = solve_annotation_layout(
        ann_items,
        sheet_bounds=sheet_bounds,
        keepout_zones=keepout_zones,
        padding_mm=padding_mm,
    )
    solved['dxf_path'] = str(dxf_p)
    solved['annotation_count'] = len(ann_items)

    if write_dir is not None:
        dest = Path(write_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        out_p = dest / 'drawing_layout_report.json'
        solved['report_path'] = str(out_p)
        out_p.write_text(json.dumps(solved, ensure_ascii=False, indent=2), encoding='utf-8')
    return solved


def apply_dxf_annotation_reflow_to_copy(
    dxf_path: str | Path,
    output_dxf: str | Path | None = None,
    *,
    keepout_zones: list[Any] | tuple[Any, ...] = (),
    padding_mm: float = 1.0,
    write_report_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Apply collision-free TEXT/MTEXT/DIMENSION reflow offsets onto an isolated DXF copy and verify by reopen."""
    from ezdxf.math import Matrix44
    from cad_checkpoint import digest_file

    src_p = Path(dxf_path).expanduser().resolve(strict=True)
    before_sha = digest_file(src_p)
    if output_dxf is None:
        dst_p = src_p.with_name(f'{src_p.stem}-reflow{src_p.suffix}')
    else:
        dst_p = Path(output_dxf).expanduser().resolve()
    if dst_p == src_p:
        raise ValueError('重排输出不能覆盖源 DXF 文件，请指定独立副本路径')
    if dst_p.exists():
        raise FileExistsError(f'重排目标 DXF 已存在，拒绝覆盖：{dst_p}')
    dst_p.parent.mkdir(parents=True, exist_ok=True)

    doc, factor, sheet_bounds, ann_items, entity_by_id = _scan_dxf_annotations(src_p)
    solved = solve_annotation_layout(
        ann_items,
        sheet_bounds=sheet_bounds,
        keepout_zones=keepout_zones,
        padding_mm=padding_mm,
    )

    applied_count = 0
    inv_scale = (1.0 / factor) if factor > 0 else 1.0
    for mv in solved.get('proposed_moves') or ():
        ent = entity_by_id.get(str(mv.get('id') or ''))
        delta = mv.get('delta_mm') or (0.0, 0.0)
        if ent is None or len(delta) < 2:
            continue
        dx_u = float(delta[0]) * inv_scale
        dy_u = float(delta[1]) * inv_scale
        if ent.dxftype() == 'DIMENSION':
            try:
                ent.transform(Matrix44.translate(dx_u, dy_u, 0.0))
                applied_count += 1
            except Exception:
                mp = ent.dxf.get('text_midpoint')
                if mp is not None and len(mp) >= 2:
                    z_u = float(mp[2]) if len(mp) > 2 else 0.0
                    ent.dxf.text_midpoint = (float(mp[0]) + dx_u, float(mp[1]) + dy_u, z_u)
                    applied_count += 1
        else:
            ins = ent.dxf.insert
            z_u = float(ins[2]) if len(ins) > 2 else 0.0
            ent.dxf.insert = (float(ins[0]) + dx_u, float(ins[1]) + dy_u, z_u)
            applied_count += 1

    doc.saveas(str(dst_p))
    if digest_file(src_p) != before_sha:
        raise RuntimeError(f'DXF 原图在重排副本生成过程中发生意外修改：{src_p}')

    reopened = audit_dxf_annotation_collisions(
        dst_p,
        keepout_zones=keepout_zones,
        padding_mm=padding_mm,
    )
    reopened_overlaps = int(reopened.get('before_overlaps', 0))
    reopened_keepouts = int(reopened.get('before_keepout_hits', 0))
    report = {
        'schema_version': 1,
        'artifact_type': 'drawing_layout_report',
        'kind': 'dxf_annotation_reflow_copy',
        'source_dxf': str(src_p),
        'source_sha256': before_sha,
        'source_unchanged': True,
        'output_dxf': str(dst_p),
        'output_sha256': digest_file(dst_p),
        'annotation_count': len(ann_items),
        'before_overlaps': int(solved.get('before_overlaps', 0)),
        'after_overlaps': int(solved.get('after_overlaps', 0)),
        'reopened_overlaps': reopened_overlaps,
        'before_keepout_hits': int(solved.get('before_keepout_hits', 0)),
        'after_keepout_hits': int(solved.get('after_keepout_hits', 0)),
        'reopened_keepout_hits': reopened_keepouts,
        'moved_count': int(solved.get('moved_count', 0)),
        'applied_count': applied_count,
        'proposed_moves': list(solved.get('proposed_moves') or ()),
        'reopened_passed': reopened_overlaps == 0 and reopened_keepouts == 0,
        'reopened_verified': reopened_overlaps <= int(solved.get('before_overlaps', 0)),
        'cad_executed': False,
        'production_approved': False,
    }
    if write_report_dir is not None:
        dest = Path(write_report_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        rep_p = dest / 'drawing_layout_report.json'
        report['report_path'] = str(rep_p)
        rep_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report
