# -*- coding: utf-8 -*-
"""标准板材（1250×2500 / 1500×3000）二维套料张数估算与材料/激光/折弯成本汇总（仅供参考估算，未批准报价）。"""

from __future__ import annotations

import copy
import math
from typing import Any

DEFAULT_COST_RATES: dict[str, Any] = {
    'stock_sheet_width_mm': 1250.0,
    'stock_sheet_length_mm': 2500.0,
    'kerf_mm': 4.0,
    'sheet_margin_mm': 10.0,
    'default_material_rmb_per_kg': 6.0,
    'material_rmb_per_kg': {
        '碳钢板 (Q235B)': 5.2,
        '304不锈钢': 17.5,
        '6061铝合金': 24.0,
    },
    'default_laser_rmb_per_meter': 2.0,
    'laser_rmb_per_meter_by_thickness': {
        '2': 1.2,
        '3': 1.6,
        '4': 2.2,
        '6': 3.5,
    },
    'pierce_rmb_each': 0.15,
    'bend_rmb_per_hit': 1.5,
    'rate_source': '参考默认单价（请按本厂外协价核对修改）',
}


def pack_rectangles_2d(
    items: list[dict[str, Any]],
    *,
    sheet_w: float = 1250.0,
    sheet_h: float = 2500.0,
    kerf_mm: float = 4.0,
    margin_mm: float = 10.0,
) -> dict[str, Any]:
    """按分层排样法（允许 90° 旋转、扣留割缝与板边余量）估算标准整板张数与利用率。"""
    if sheet_w <= 0 or sheet_h <= 0 or kerf_mm < 0 or margin_mm < 0:
        raise ValueError('标准板材尺寸、割缝与边距参数无效。')
    usable_w = float(sheet_w) - 2.0 * float(margin_mm)
    usable_h = float(sheet_h) - 2.0 * float(margin_mm)
    if usable_w <= 0 or usable_h <= 0:
        raise ValueError('扣除板边留白后有效排样区 <= 0。')

    pieces: list[dict[str, Any]] = []
    oversized: list[dict[str, Any]] = []

    for row in items or ():
        name = str(row.get('name') or '零件').strip()
        pw = float(row['w_mm'])
        ph = float(row['h_mm'])
        qty = int(row.get('qty') or 1)
        if not (math.isfinite(pw) and math.isfinite(ph) and pw > 0 and ph > 0) or qty < 1:
            continue
        fit_normal = (pw <= usable_w + 1e-6 and ph <= usable_h + 1e-6)
        fit_rot = (ph <= usable_w + 1e-6 and pw <= usable_h + 1e-6)
        if not fit_normal and not fit_rot:
            oversized.append({
                'name': name,
                'w_mm': round(pw, 2),
                'h_mm': round(ph, 2),
                'qty': qty,
                'usable_sheet_mm': [round(usable_w, 1), round(usable_h, 1)],
                'reason': f'超出单张有效板幅 {usable_w:g}×{usable_h:g} mm（旋转亦放不下）',
            })
            continue
        for _ in range(qty):
            pieces.append({'name': name, 'w': pw, 'h': ph, 'area': pw * ph})

    pieces.sort(key=lambda p: (-max(p['w'], p['h']), -p['area'], p['name']))

    # sheets -> list of {'shelves': [{'y': float, 'h': float, 'cur_x': float}], 'used_y': float, 'placements': [...]}
    sheets: list[dict[str, Any]] = []

    def _orient_options(pw: float, ph: float) -> list[tuple[float, float, bool]]:
        opts: list[tuple[float, float, bool]] = []
        if pw <= usable_w + 1e-6 and ph <= usable_h + 1e-6:
            opts.append((pw, ph, False))
        if abs(pw - ph) > 1e-6 and ph <= usable_w + 1e-6 and pw <= usable_h + 1e-6:
            opts.append((ph, pw, True))
        return opts

    for piece in pieces:
        pw, ph = piece['w'], piece['h']
        opts = _orient_options(pw, ph)
        placed = False

        # 1) 尝试放入已有整板的已有货架层
        for sh in sheets:
            for shelf in sh['shelves']:
                need_kerf = float(kerf_mm) if shelf['cur_x'] > 1e-6 else 0.0
                rem_w = usable_w - shelf['cur_x'] - need_kerf
                fitting = [(ow, oh, rot) for ow, oh, rot in opts if ow <= rem_w + 1e-6 and oh <= shelf['h'] + 1e-6]
                if fitting:
                    # 尽量挑最贴近当前货架高度的摆放方式
                    ow, oh, rot = min(fitting, key=lambda o: (shelf['h'] - o[1], o[0]))
                    x_pos = float(margin_mm) + shelf['cur_x'] + need_kerf
                    y_pos = float(margin_mm) + shelf['y']
                    shelf['cur_x'] += need_kerf + ow
                    sh['placements'].append({
                        'name': piece['name'],
                        'x_mm': round(x_pos, 2),
                        'y_mm': round(y_pos, 2),
                        'w_mm': round(ow, 2),
                        'h_mm': round(oh, 2),
                        'rotated': rot,
                    })
                    placed = True
                    break
            if placed:
                break

        # 2) 在现有整板新开一层货架（优先让行高更矮以节省纵向余料）
        if not placed:
            by_short_h = sorted(opts, key=lambda o: (o[1], o[0]))
            for sh in sheets:
                start_y = sh['used_y'] + (float(kerf_mm) if sh['shelves'] else 0.0)
                rem_h = usable_h - start_y
                fitting = [(ow, oh, rot) for ow, oh, rot in by_short_h if ow <= usable_w + 1e-6 and oh <= rem_h + 1e-6]
                if fitting:
                    ow, oh, rot = fitting[0]
                    shelf = {'y': start_y, 'h': oh, 'cur_x': ow}
                    sh['shelves'].append(shelf)
                    sh['used_y'] = start_y + oh
                    sh['placements'].append({
                        'name': piece['name'],
                        'x_mm': round(float(margin_mm), 2),
                        'y_mm': round(float(margin_mm) + start_y, 2),
                        'w_mm': round(ow, 2),
                        'h_mm': round(oh, 2),
                        'rotated': rot,
                    })
                    placed = True
                    break

        # 3) 新开一张标准整板
        if not placed:
            ow, oh, rot = sorted(opts, key=lambda o: (o[1], o[0]))[0]
            sheets.append({
                'sheet_index': len(sheets) + 1,
                'shelves': [{'y': 0.0, 'h': oh, 'cur_x': ow}],
                'used_y': oh,
                'placements': [{
                    'name': piece['name'],
                    'x_mm': round(float(margin_mm), 2),
                    'y_mm': round(float(margin_mm), 2),
                    'w_mm': round(ow, 2),
                    'h_mm': round(oh, 2),
                    'rotated': rot,
                }],
            })

    sheets_needed = len(sheets)
    used_area_m2 = sum(p['area'] for p in pieces) / 1_000_000.0
    stock_area_m2 = sheets_needed * (float(sheet_w) * float(sheet_h) / 1_000_000.0)
    util_pct = (used_area_m2 / stock_area_m2 * 100.0) if stock_area_m2 > 0 else 0.0

    return {
        'sheet_spec_mm': [round(float(sheet_w), 1), round(float(sheet_h), 1)],
        'kerf_mm': float(kerf_mm),
        'margin_mm': float(margin_mm),
        'placed_piece_count': len(pieces),
        'sheets_needed': sheets_needed,
        'used_area_m2': round(used_area_m2, 4),
        'stock_area_m2': round(stock_area_m2, 4),
        'utilization_pct': round(util_pct, 2),
        'oversized_parts': oversized,
        'sheets': [{'sheet_index': s['sheet_index'], 'part_count': len(s['placements'])} for s in sheets],
    }


def _resolve_material_density_and_rate(
    material_name: str,
    craft_cfg: dict[str, Any],
    rates: dict[str, Any],
) -> tuple[str, float, float]:
    raw = str(material_name or '').strip()
    mats = craft_cfg.get('materials') or ()
    default_mat = next((m for m in mats if m.get('default')), None) or (mats[0] if mats else {'name': '碳钢板 (Q235B)', 'density_g_cm3': 7.85})
    chosen_label = raw or str(default_mat.get('name') or '碳钢板 (Q235B)')
    density = float(default_mat.get('density_g_cm3', 7.85))
    for m in mats:
        mn = str(m.get('name') or '')
        if raw and (raw.casefold() in mn.casefold() or mn.casefold() in raw.casefold() or ('q235' in raw.casefold() and 'q235' in mn.casefold()) or ('304' in raw and '304' in mn) or ('6061' in raw and '6061' in mn)):
            chosen_label = mn
            density = float(m.get('density_g_cm3', density))
            break

    mat_prices = rates.get('material_rmb_per_kg') if isinstance(rates.get('material_rmb_per_kg'), dict) else {}
    rate = float(rates.get('default_material_rmb_per_kg', 6.0))
    for mk, mv in mat_prices.items():
        if mk == chosen_label or (raw and (raw.casefold() in mk.casefold() or mk.casefold() in raw.casefold() or ('q235' in raw.casefold() and 'q235' in mk.casefold()) or ('304' in raw and '304' in mk) or ('6061' in raw and '6061' in mk))):
            rate = float(mv)
            break
    return chosen_label, density, rate


def _resolve_laser_rate(thickness_mm: float, rates: dict[str, Any]) -> float:
    table = rates.get('laser_rmb_per_meter_by_thickness') if isinstance(rates.get('laser_rmb_per_meter_by_thickness'), dict) else {}
    t_key = f'{thickness_mm:g}'
    if t_key in table:
        return float(table[t_key])
    if table:
        nearest_k = min(table.keys(), key=lambda k: abs(float(k) - thickness_mm))
        if abs(float(nearest_k) - thickness_mm) <= 0.6:
            return float(table[nearest_k])
    return float(rates.get('default_laser_rmb_per_meter', 2.0))


def estimate_sheet_nesting_and_cost(
    sheet_parts: list[dict[str, Any]],
    *,
    sets_qty: int = 1,
    craft_cfg: dict[str, Any] | None = None,
    stock_sheet_mm: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """按材料+板厚分组估算整板套料张数、切割米数、穿孔、折弯刀数与成本构成。"""
    if isinstance(sets_qty, bool) or not isinstance(sets_qty, int) or sets_qty < 1:
        raise ValueError('sets_qty 必须是 >= 1 的正整数')

    cfg = copy.deepcopy(craft_cfg) if isinstance(craft_cfg, dict) else {}
    rates = copy.deepcopy(DEFAULT_COST_RATES)
    if isinstance(cfg.get('cost_rates'), dict):
        for k, v in cfg['cost_rates'].items():
            if isinstance(v, dict) and isinstance(rates.get(k), dict):
                rates[k] = {**rates[k], **v}
            elif v is not None:
                rates[k] = v

    if stock_sheet_mm is not None:
        sheet_w, sheet_h = float(stock_sheet_mm[0]), float(stock_sheet_mm[1])
    else:
        sheet_w = float(rates.get('stock_sheet_width_mm', 1250.0))
        sheet_h = float(rates.get('stock_sheet_length_mm', 2500.0))
    kerf_mm = float(rates.get('kerf_mm', 4.0))
    margin_mm = float(rates.get('sheet_margin_mm', 10.0))
    pierce_rate = float(rates.get('pierce_rmb_each', 0.15))
    bend_rate = float(rates.get('bend_rmb_per_hit', 1.5))

    groups_acc: dict[tuple[str, float], dict[str, Any]] = {}
    pending_dims: list[dict[str, Any]] = []
    oversized_all: list[dict[str, Any]] = []

    for raw in sheet_parts or ():
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or '钣金件').strip()
        t_raw = raw.get('thickness_mm')
        fl = raw.get('flat_length_mm')
        fw = raw.get('flat_width_mm')
        total_qty = int(raw.get('total_qty') or (int(raw.get('unit_qty') or 1) * sets_qty))
        bends_each = int(raw.get('bend_count') or 0)
        mat_label, density, mat_rate = _resolve_material_density_and_rate(str(raw.get('material') or ''), cfg, rates)

        if fl is None or fw is None or t_raw is None or float(fl) <= 0 or float(fw) <= 0 or float(t_raw) <= 0:
            pending_dims.append({
                'name': name,
                'thickness_mm': t_raw,
                'flat_length_mm': fl,
                'flat_width_mm': fw,
                'total_qty': total_qty,
                'bend_hits': bends_each * total_qty,
                'reason': '缺少实测展开长宽或板厚，暂不纳入整板套料张数估算',
            })
            continue

        t_mm = round(float(t_raw), 3)
        fl_mm, fw_mm = float(fl), float(fw)
        g = groups_acc.setdefault((mat_label, t_mm), {
            'material': mat_label,
            'thickness_mm': t_mm,
            'thickness_tag': f'{t_mm:g}T',
            'density_g_cm3': density,
            'material_rmb_per_kg': mat_rate,
            'laser_rmb_per_meter': _resolve_laser_rate(t_mm, rates),
            'pack_items': [],
            'net_weight_kg': 0.0,
            'cut_length_m': 0.0,
            'pierce_count': 0,
            'bend_hits': 0,
            'perimeter_estimated': False,
        })
        g['pack_items'].append({'name': name, 'w_mm': fl_mm, 'h_mm': fw_mm, 'qty': total_qty})

        explicit_w = raw.get('mass_kg')
        if explicit_w is None and raw.get('unit_weight_kg') is not None:
            explicit_w = raw.get('unit_weight_kg')
        if isinstance(explicit_w, (int, float)) and not isinstance(explicit_w, bool) and math.isfinite(float(explicit_w)):
            g['net_weight_kg'] += float(explicit_w) * total_qty
        else:
            # 理论重量 = 面积(m^2) * 板厚(mm) * 密度(g/cm^3) -> kg
            g['net_weight_kg'] += (fl_mm * fw_mm / 1_000_000.0) * t_mm * density * total_qty

        hole_cnt = int(raw.get('hole_count') or 0)
        cut_perim = raw.get('cut_perimeter_mm')
        if isinstance(cut_perim, (int, float)) and not isinstance(cut_perim, bool) and float(cut_perim) > 0:
            perim_m = float(cut_perim) / 1000.0
        else:
            perim_m = (2.0 * (fl_mm + fw_mm) + hole_cnt * 32.0) / 1000.0
            g['perimeter_estimated'] = True

        g['cut_length_m'] += perim_m * total_qty
        g['pierce_count'] += (1 + max(0, hole_cnt)) * total_qty
        g['bend_hits'] += max(0, bends_each) * total_qty

    group_rows: list[dict[str, Any]] = []
    tot_sheets = 0
    tot_used_area = 0.0
    tot_stock_area = 0.0
    tot_net_kg = 0.0
    tot_gross_kg = 0.0
    tot_cut_m = 0.0
    tot_pierces = 0
    tot_bends = 0
    tot_mat_rmb = 0.0
    tot_laser_rmb = 0.0
    tot_pierce_rmb = 0.0
    tot_bend_rmb = 0.0

    for (_m_lbl, _t_mm), g in sorted(groups_acc.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        packed = pack_rectangles_2d(
            g['pack_items'],
            sheet_w=sheet_w,
            sheet_h=sheet_h,
            kerf_mm=kerf_mm,
            margin_mm=margin_mm,
        )
        oversized_all.extend(packed['oversized_parts'])
        sheets_needed = packed['sheets_needed']
        sheet_area_m2 = (sheet_w * sheet_h) / 1_000_000.0
        gross_kg = sheets_needed * sheet_area_m2 * g['thickness_mm'] * g['density_g_cm3']
        net_kg = g['net_weight_kg']

        mat_cost = gross_kg * g['material_rmb_per_kg']
        laser_cost = g['cut_length_m'] * g['laser_rmb_per_meter']
        pierce_cost = g['pierce_count'] * pierce_rate
        bend_cost = g['bend_hits'] * bend_rate
        sub_total = mat_cost + laser_cost + pierce_cost + bend_cost

        tot_sheets += sheets_needed
        tot_used_area += packed['used_area_m2']
        tot_stock_area += packed['stock_area_m2']
        tot_net_kg += net_kg
        tot_gross_kg += gross_kg
        tot_cut_m += g['cut_length_m']
        tot_pierces += g['pierce_count']
        tot_bends += g['bend_hits']
        tot_mat_rmb += mat_cost
        tot_laser_rmb += laser_cost
        tot_pierce_rmb += pierce_cost
        tot_bend_rmb += bend_cost

        group_rows.append({
            'material': g['material'],
            'thickness_tag': g['thickness_tag'],
            'thickness_mm': g['thickness_mm'],
            'part_count': packed['placed_piece_count'],
            'sheet_spec_label': f'{sheet_w:g}×{sheet_h:g}',
            'sheets_needed': sheets_needed,
            'used_area_m2': packed['used_area_m2'],
            'stock_area_m2': packed['stock_area_m2'],
            'utilization_pct': packed['utilization_pct'],
            'net_weight_kg': round(net_kg, 3),
            'gross_sheet_weight_kg': round(gross_kg, 3),
            'cut_length_m': round(g['cut_length_m'], 2),
            'perimeter_estimated': g['perimeter_estimated'],
            'pierce_count': g['pierce_count'],
            'bend_hits': g['bend_hits'],
            'material_cost_rmb': round(mat_cost, 2),
            'laser_cut_cost_rmb': round(laser_cost, 2),
            'pierce_cost_rmb': round(pierce_cost, 2),
            'bend_cost_rmb': round(bend_cost, 2),
            'total_cost_rmb': round(sub_total, 2),
        })

    overall_util = round((tot_used_area / tot_stock_area) * 100.0, 2) if tot_stock_area > 0 else 0.0
    total_rmb = round(tot_mat_rmb + tot_laser_rmb + tot_pierce_rmb + tot_bend_rmb, 2)

    return {
        'schema_version': 1,
        'sets_qty': sets_qty,
        'stock_sheet_mm': [sheet_w, sheet_h],
        'kerf_mm': kerf_mm,
        'margin_mm': margin_mm,
        'rate_source': str(rates.get('rate_source') or DEFAULT_COST_RATES['rate_source']),
        'groups': group_rows,
        'oversized_parts': oversized_all,
        'pending_dimension_parts': pending_dims,
        'totals': {
            'sheets_needed': tot_sheets,
            'used_area_m2': round(tot_used_area, 4),
            'stock_area_m2': round(tot_stock_area, 4),
            'utilization_pct': overall_util,
            'net_weight_kg': round(tot_net_kg, 3),
            'gross_sheet_weight_kg': round(tot_gross_kg, 3),
            'cut_length_m': round(tot_cut_m, 2),
            'pierce_count': tot_pierces,
            'bend_hits': tot_bends,
            'material_cost_rmb': round(tot_mat_rmb, 2),
            'laser_cut_cost_rmb': round(tot_laser_rmb, 2),
            'pierce_cost_rmb': round(tot_pierce_rmb, 2),
            'bend_cost_rmb': round(tot_bend_rmb, 2),
            'total_cost_rmb': total_rmb,
        },
        'is_estimate': True,
        'production_approved': False,
    }
