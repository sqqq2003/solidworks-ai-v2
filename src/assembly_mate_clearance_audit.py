# -*- coding: utf-8 -*-
"""跨零件对接孔同轴/规格核对与 1D 装配间隙公差链分析（只读离线，不发明缺失公差）。"""

from __future__ import annotations

import math
import re
from typing import Any

# GB/T 5277-1985 / 机械设计手册常用公制粗牙螺栓底孔与过孔参考表 (mm)
METRIC_FASTENER_TABLE: dict[str, dict[str, float]] = {
    'M3':  {'nominal_mm': 3.0,  'tap_drill_mm': 2.5,  'clearance_close_mm': 3.2,  'clearance_medium_mm': 3.4,  'clearance_loose_mm': 3.6},
    'M4':  {'nominal_mm': 4.0,  'tap_drill_mm': 3.3,  'clearance_close_mm': 4.3,  'clearance_medium_mm': 4.5,  'clearance_loose_mm': 4.8},
    'M5':  {'nominal_mm': 5.0,  'tap_drill_mm': 4.2,  'clearance_close_mm': 5.3,  'clearance_medium_mm': 5.5,  'clearance_loose_mm': 5.8},
    'M6':  {'nominal_mm': 6.0,  'tap_drill_mm': 5.0,  'clearance_close_mm': 6.4,  'clearance_medium_mm': 6.6,  'clearance_loose_mm': 7.0},
    'M8':  {'nominal_mm': 8.0,  'tap_drill_mm': 6.8,  'clearance_close_mm': 8.4,  'clearance_medium_mm': 9.0,  'clearance_loose_mm': 10.0},
    'M10': {'nominal_mm': 10.0, 'tap_drill_mm': 8.5,  'clearance_close_mm': 10.5, 'clearance_medium_mm': 11.0, 'clearance_loose_mm': 12.0},
    'M12': {'nominal_mm': 12.0, 'tap_drill_mm': 10.2, 'clearance_close_mm': 13.0, 'clearance_medium_mm': 13.5, 'clearance_loose_mm': 14.5},
    'M16': {'nominal_mm': 16.0, 'tap_drill_mm': 14.0, 'clearance_close_mm': 17.0, 'clearance_medium_mm': 17.5, 'clearance_loose_mm': 18.5},
}


def _norm_thread(raw: Any, diameter_mm: float | None = None, kind: str = '') -> str | None:
    if raw is not None:
        m = re.search(r'M(\d+)', str(raw).upper())
        if m:
            key = f'M{m.group(1)}'
            if key in METRIC_FASTENER_TABLE:
                return key
    if kind == 'tap' and diameter_mm is not None and math.isfinite(diameter_mm):
        best = min(
            METRIC_FASTENER_TABLE.items(),
            key=lambda kv: abs(kv[1]['tap_drill_mm'] - diameter_mm),
        )
        if abs(best[1]['tap_drill_mm'] - diameter_mm) <= 0.35:
            return best[0]
    return None


def _normalize_hole(part_name: str, idx: int, raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f'{part_name} 第 {idx} 个孔位必须是对象')
    x = float(raw['x'])
    y = float(raw['y'])
    dia = float(raw['diameter_mm'])
    if not (math.isfinite(x) and math.isfinite(y) and math.isfinite(dia) and dia > 0):
        raise ValueError(f'{part_name} 孔位坐标或直径无效：{raw}')
    kind = str(raw.get('kind') or 'through').strip().lower()
    if kind not in {'through', 'tap', 'slot', 'counterbore', 'unknown'}:
        kind = 'through'
    thread = _norm_thread(raw.get('thread'), diameter_mm=dia, kind=kind)
    slot_len = raw.get('slot_length_mm')
    slot_len_val = float(slot_len) if slot_len is not None and math.isfinite(float(slot_len)) else None
    slot_axis = str(raw.get('slot_axis') or '').strip().lower()
    return {
        'part_name': part_name,
        'id': str(raw.get('id') or f'{part_name}#{idx}'),
        'x': round(x, 4),
        'y': round(y, 4),
        'diameter_mm': round(dia, 4),
        'kind': kind,
        'thread': thread,
        'slot_length_mm': round(slot_len_val, 4) if slot_len_val is not None else None,
        'slot_axis': slot_axis if slot_axis in {'x', 'y'} else '',
    }


def audit_mated_hole_pairs(
    parts_holes: list[dict[str, Any]],
    *,
    search_radius_mm: float = 5.0,
    max_offset_mm: float = 0.3,
) -> dict[str, Any]:
    """跨零件核对对接孔组的同轴度偏差、底孔/过孔紧固件匹配与孤立未配对孔。"""
    if not isinstance(parts_holes, list) or len(parts_holes) < 2:
        raise ValueError('至少需要 2 个零件的孔位表才能执行跨零件对接孔核对。')
    if search_radius_mm <= 0 or max_offset_mm < 0:
        raise ValueError('search_radius_mm 必须 > 0，max_offset_mm 必须 >= 0。')

    norm_parts: list[tuple[str, list[dict[str, Any]]]] = []
    for p_idx, part in enumerate(parts_holes, start=1):
        pname = str(part.get('part_name') or f'零件{p_idx}').strip()
        holes = [_normalize_hole(pname, h_i, h) for h_i, h in enumerate(part.get('holes') or (), start=1)]
        norm_parts.append((pname, holes))

    pairs: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    matched_keys: set[tuple[int, int]] = set()

    for i in range(len(norm_parts)):
        pname_a, holes_a = norm_parts[i]
        for j in range(i + 1, len(norm_parts)):
            pname_b, holes_b = norm_parts[j]
            # 对零件 A 的每个孔在 B 中找最近邻，同时要求互为最近或严格唯一
            best_b_for_a: dict[int, tuple[int, float]] = {}
            best_a_for_b: dict[int, tuple[int, float]] = {}
            for ia, ha in enumerate(holes_a):
                cand = [
                    (ib, math.hypot(ha['x'] - hb['x'], ha['y'] - hb['y']))
                    for ib, hb in enumerate(holes_b)
                ]
                cand = [(ib, d) for ib, d in cand if d <= search_radius_mm]
                if cand:
                    best_b_for_a[ia] = min(cand, key=lambda item: item[1])
            for ib, hb in enumerate(holes_b):
                cand = [
                    (ia, math.hypot(ha['x'] - hb['x'], ha['y'] - hb['y']))
                    for ia, ha in enumerate(holes_a)
                ]
                cand = [(ia, d) for ia, d in cand if d <= search_radius_mm]
                if cand:
                    best_a_for_b[ib] = min(cand, key=lambda item: item[1])

            for ia, (ib, dist) in sorted(best_b_for_a.items()):
                if ib not in best_a_for_b or best_a_for_b[ib][0] != ia:
                    continue
                ha, hb = holes_a[ia], holes_b[ib]
                matched_keys.add((i, ia))
                matched_keys.add((j, ib))
                dx = round(hb['x'] - ha['x'], 4)
                dy = round(hb['y'] - ha['y'], 4)
                offset = round(dist, 4)
                pair_issues: list[dict[str, Any]] = []

                # 1) 同轴偏心检测（考虑长圆槽定向让位）
                effective_offset = offset
                slot_hole = ha if ha['kind'] == 'slot' and ha['slot_length_mm'] else (
                    hb if hb['kind'] == 'slot' and hb['slot_length_mm'] else None
                )
                if slot_hole and slot_hole['slot_axis'] in {'x', 'y'}:
                    half_travel = max(0.0, (slot_hole['slot_length_mm'] - slot_hole['diameter_mm']) / 2.0)
                    cross = abs(dy) if slot_hole['slot_axis'] == 'x' else abs(dx)
                    along = abs(dx) if slot_hole['slot_axis'] == 'x' else abs(dy)
                    along_excess = max(0.0, along - half_travel)
                    effective_offset = round(math.hypot(cross, along_excess), 4)

                if effective_offset > max_offset_mm + 1e-6:
                    iss = {
                        'issue_code': 'hole_center_offset',
                        'severity': 'error',
                        'parts': [pname_a, pname_b],
                        'hole_ids': [ha['id'], hb['id']],
                        'offset_mm': offset,
                        'effective_offset_mm': effective_offset,
                        'limit_mm': max_offset_mm,
                        'message': (
                            f"{pname_a}({ha['id']}) 与 {pname_b}({hb['id']}) 孔心偏心 {effective_offset:g} mm "
                            f"(Δx={dx:+g}, Δy={dy:+g})，超过允许值 {max_offset_mm:g} mm"
                        ),
                    }
                    pair_issues.append(iss)
                    issues.append(iss)

                # 2) 螺纹底孔 vs 过孔 / 直径配合检查
                tap_hole, clr_hole = None, None
                if ha['kind'] == 'tap' and hb['kind'] != 'tap':
                    tap_hole, clr_hole = ha, hb
                elif hb['kind'] == 'tap' and ha['kind'] != 'tap':
                    tap_hole, clr_hole = hb, ha

                if tap_hole is not None and clr_hole is not None and tap_hole['thread'] in METRIC_FASTENER_TABLE:
                    spec = METRIC_FASTENER_TABLE[tap_hole['thread']]
                    clr_d = clr_hole['diameter_mm']
                    if clr_d + 1e-6 < spec['nominal_mm'] + 0.2:
                        iss = {
                            'issue_code': 'hole_undersized_clearance',
                            'severity': 'error',
                            'parts': [pname_a, pname_b],
                            'hole_ids': [ha['id'], hb['id']],
                            'thread': tap_hole['thread'],
                            'clearance_diameter_mm': clr_d,
                            'recommended_range_mm': [spec['clearance_close_mm'], spec['clearance_medium_mm']],
                            'message': (
                                f"{tap_hole['thread']} 螺纹孔({tap_hole['id']}) 对接 {clr_hole['id']} "
                                f"过孔 Ø{clr_d:g} mm 过小（建议 Ø{spec['clearance_close_mm']:g}~Ø{spec['clearance_medium_mm']:g} mm），螺栓无法穿过"
                            ),
                        }
                        pair_issues.append(iss)
                        issues.append(iss)
                    elif clr_d > spec['clearance_loose_mm'] + 1.0 + 1e-6:
                        iss = {
                            'issue_code': 'hole_oversized_clearance',
                            'severity': 'warning',
                            'parts': [pname_a, pname_b],
                            'hole_ids': [ha['id'], hb['id']],
                            'thread': tap_hole['thread'],
                            'clearance_diameter_mm': clr_d,
                            'recommended_range_mm': [spec['clearance_close_mm'], spec['clearance_medium_mm']],
                            'message': (
                                f"{tap_hole['thread']} 对接孔 {clr_hole['id']} 直径 Ø{clr_d:g} mm 明显偏大"
                                f"（宽松上限 Ø{spec['clearance_loose_mm']:g} mm），建议加平垫或复核定位"
                            ),
                        }
                        pair_issues.append(iss)
                        issues.append(iss)
                elif ha['kind'] != 'tap' and hb['kind'] != 'tap' and 'counterbore' not in {ha['kind'], hb['kind']}:
                    diff_d = abs(ha['diameter_mm'] - hb['diameter_mm'])
                    if diff_d > 1.5 + 1e-6:
                        iss = {
                            'issue_code': 'hole_diameter_mismatch',
                            'severity': 'warning',
                            'parts': [pname_a, pname_b],
                            'hole_ids': [ha['id'], hb['id']],
                            'diameters_mm': [ha['diameter_mm'], hb['diameter_mm']],
                            'message': (
                                f"{pname_a}({ha['id']}, Ø{ha['diameter_mm']:g}) 与 "
                                f"{pname_b}({hb['id']}, Ø{hb['diameter_mm']:g}) 对接过孔直径差 {diff_d:g} mm"
                            ),
                        }
                        pair_issues.append(iss)
                        issues.append(iss)

                pairs.append({
                    'part_a': pname_a,
                    'hole_a': ha['id'],
                    'part_b': pname_b,
                    'hole_b': hb['id'],
                    'thread': ha.get('thread') or hb.get('thread'),
                    'fastener_kind': 'tap' if 'tap' in {ha['kind'], hb['kind']} else 'through',
                    'dx_mm': dx,
                    'dy_mm': dy,
                    'offset_mm': offset,
                    'effective_offset_mm': effective_offset,
                    'status': 'issue' if pair_issues else 'ok',
                    'issues': pair_issues,
                })

    unmatched: list[dict[str, Any]] = []
    for p_idx, (pname, holes) in enumerate(norm_parts):
        for h_idx, h in enumerate(holes):
            if (p_idx, h_idx) not in matched_keys:
                unmatched.append(h)

    return {
        'schema_version': 1,
        'pair_count': len(pairs),
        'issue_count': len(issues),
        'unmatched_count': len(unmatched),
        'passed': len(issues) == 0,
        'pairs': pairs,
        'issues': issues,
        'unmatched_holes': unmatched,
        'production_approved': False,
    }


def analyze_clearance_stackup(
    chain_name: str,
    contributors: list[dict[str, Any]],
    *,
    min_clearance_mm: float = 0.5,
    max_clearance_mm: float | None = None,
) -> dict[str, Any]:
    """一维装配间隙公差链校核（极值法 Worst-Case + 方和根 RSS；绝不替缺失公差瞎猜默认值）。"""
    if not isinstance(contributors, list) or not contributors:
        raise ValueError('公差链至少需要 1 个构成尺寸。')
    if isinstance(min_clearance_mm, bool) or not math.isfinite(float(min_clearance_mm)):
        raise ValueError('min_clearance_mm 必须是有限数值。')
    min_clr = float(min_clearance_mm)
    max_clr: float | None = None
    if max_clearance_mm is not None:
        if isinstance(max_clearance_mm, bool) or not math.isfinite(float(max_clearance_mm)):
            raise ValueError('max_clearance_mm 必须是有限数值。')
        max_clr = float(max_clearance_mm)

    rows: list[dict[str, Any]] = []
    missing_tol: list[str] = []
    nominal_sum = 0.0
    wc_min = 0.0
    wc_max = 0.0
    rss_mid = 0.0
    var_terms: list[tuple[int, float]] = []

    for idx, raw in enumerate(contributors):
        if not isinstance(raw, dict):
            raise ValueError(f'第 {idx + 1} 项尺寸必须是对象')
        name = str(raw.get('name') or f'尺寸{idx + 1}').strip()
        nom = float(raw['nominal_mm'])
        sign_raw = int(raw.get('sign', 1))
        if sign_raw not in (-1, 1):
            raise ValueError(f'{name} 方向系数 sign 只能是 +1（增环）或 -1（减环）')
        if not math.isfinite(nom):
            raise ValueError(f'{name} 公称尺寸无效')
        nominal_sum += sign_raw * nom

        # 支持 tol_plus_mm/tol_minus_mm（均记作对称偏差幅度），或显式上下偏差 upper_dev_mm/lower_dev_mm
        if raw.get('upper_dev_mm') is not None and raw.get('lower_dev_mm') is not None:
            up_dev = float(raw['upper_dev_mm'])
            lo_dev = float(raw['lower_dev_mm'])
            if lo_dev > up_dev:
                raise ValueError(f'{name} 下偏差不能大于上偏差')
            has_tol = True
        elif raw.get('tol_plus_mm') is not None and raw.get('tol_minus_mm') is not None:
            tp = float(raw['tol_plus_mm'])
            tm = float(raw['tol_minus_mm'])
            if not (math.isfinite(tp) and math.isfinite(tm)) or tp < 0:
                raise ValueError(f'{name} 公差数值无效')
            up_dev = tp
            lo_dev = -abs(tm)
            has_tol = True
        else:
            up_dev = None
            lo_dev = None
            has_tol = False
            missing_tol.append(name)

        row_info: dict[str, Any] = {
            'name': name,
            'nominal_mm': round(nom, 4),
            'sign': sign_raw,
            'sign_label': '增环 (+)' if sign_raw > 0 else '减环 (-)',
            'upper_dev_mm': round(up_dev, 4) if up_dev is not None else None,
            'lower_dev_mm': round(lo_dev, 4) if lo_dev is not None else None,
            'has_tolerance': has_tol,
        }
        if has_tol and up_dev is not None and lo_dev is not None:
            c_min = (nom + lo_dev) if sign_raw > 0 else -(nom + up_dev)
            c_max = (nom + up_dev) if sign_raw > 0 else -(nom + lo_dev)
            mid = (c_min + c_max) / 2.0
            half = (c_max - c_min) / 2.0
            wc_min += c_min
            wc_max += c_max
            rss_mid += mid
            var_terms.append((len(rows), half * half))
            row_info['half_band_mm'] = round(half, 4)
        rows.append(row_info)

    total_var = sum(v for _, v in var_terms)
    for row_idx, var_v in var_terms:
        pct = round((var_v / total_var) * 100.0, 2) if total_var > 1e-12 else 0.0
        rows[row_idx]['variance_share_pct'] = pct

    if missing_tol:
        return {
            'schema_version': 1,
            'chain_name': chain_name,
            'status': 'pending_tolerance',
            'nominal_clearance_mm': round(nominal_sum, 4),
            'worst_case_min_mm': None,
            'worst_case_max_mm': None,
            'rss_min_mm': None,
            'rss_max_mm': None,
            'min_clearance_limit_mm': min_clr,
            'max_clearance_limit_mm': max_clr,
            'missing_tolerance_items': missing_tol,
            'contributors': rows,
            'top_contributors': [],
            'message': f"以下尺寸缺少上下公差，无法核算极限间隙：{', '.join(missing_tol)}",
            'production_approved': False,
        }

    rss_half = math.sqrt(total_var)
    wc_min_r = round(wc_min, 4)
    wc_max_r = round(wc_max, 4)
    rss_min_r = round(rss_mid - rss_half, 4)
    rss_max_r = round(rss_mid + rss_half, 4)

    if wc_min_r + 1e-6 < min_clr:
        status = 'interference_risk'
        msg = (
            f"⚠ 极值最小间隙 {wc_min_r:g} mm < 下限 {min_clr:g} mm"
            f"（RSS 统计最小 {rss_min_r:g} mm），存在装配卡滞/干涉风险！"
        )
    elif max_clr is not None and wc_max_r > max_clr + 1e-6:
        status = 'excessive_clearance'
        msg = (
            f"⚠ 极值最大间隙 {wc_max_r:g} mm > 上限 {max_clr:g} mm"
            f"（RSS 统计最大 {rss_max_r:g} mm），存在窜动过大风险！"
        )
    else:
        status = 'ok'
        msg = (
            f"间隙公差链通过：名义 {round(nominal_sum, 4):g} mm，"
            f"极值 [{wc_min_r:g}, {wc_max_r:g}] mm，RSS [{rss_min_r:g}, {rss_max_r:g}] mm"
        )

    ranked = sorted(rows, key=lambda r: float(r.get('variance_share_pct') or 0.0), reverse=True)
    return {
        'schema_version': 1,
        'chain_name': chain_name,
        'status': status,
        'nominal_clearance_mm': round(nominal_sum, 4),
        'worst_case_min_mm': wc_min_r,
        'worst_case_max_mm': wc_max_r,
        'rss_min_mm': rss_min_r,
        'rss_max_mm': rss_max_r,
        'min_clearance_limit_mm': min_clr,
        'max_clearance_limit_mm': max_clr,
        'missing_tolerance_items': [],
        'contributors': rows,
        'top_contributors': [
            {'name': r['name'], 'variance_share_pct': r.get('variance_share_pct', 0.0), 'half_band_mm': r.get('half_band_mm', 0.0)}
            for r in ranked[:3]
        ],
        'message': msg,
        'production_approved': False,
    }
