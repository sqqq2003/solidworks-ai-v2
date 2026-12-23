# -*- coding: utf-8 -*-
"""焊接机架/方管框架理论重量、外表面喷塑面积与焊缝焊材工时估算器（工程报价与备料参考）。"""

from __future__ import annotations

import math
import re
from typing import Any


def parse_structural_section(raw_text: str) -> dict[str, Any] | None:
    """解析方管/矩形管、圆管、角钢或扁钢截面尺寸，返回周长(mm)与截面积(mm²)。无法识别时返回 None。"""
    txt = str(raw_text or '').strip()
    if not txt:
        return None
    has_miter = bool(re.search(r'45\s*°|45度|切角|斜切', txt))

    # 1. 圆管: Φ48x3 / φ60×3.5 / 圆管 48*3
    m_pipe = re.search(
        r'(?:[ΦφØø]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?))'
        r'|(?:圆管\s*[ΦφØø]?\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?))',
        txt,
    )
    if m_pipe:
        d_out = float(m_pipe.group(1) or m_pipe.group(3))
        t = float(m_pipe.group(2) or m_pipe.group(4))
        if d_out > 0 and 0 < t < d_out / 2.0:
            d_in = d_out - 2.0 * t
            area = math.pi * 0.25 * (d_out * d_out - d_in * d_in)
            perim = math.pi * d_out
            return {
                'kind': 'round_tube',
                'label': f'圆管 Φ{d_out:g}×{t:g}',
                'wall_mm': t,
                'area_mm2': area,
                'outer_perimeter_mm': perim,
                'joint_perimeter_mm': perim * (1.2 if has_miter else 1.0),
                'miter': has_miter,
            }

    # 2. 角钢: 角钢 50x50x5 / L40x40x4 / ∠50*5
    if any(k in txt for k in ('角钢', '角铁', '∠')) or re.search(r'\bL\s*\d+\s*[xX×\*]', txt):
        m_ang3 = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        if m_ang3:
            b1, b2, t = float(m_ang3.group(1)), float(m_ang3.group(2)), float(m_ang3.group(3))
            if b1 > t > 0 and b2 > t > 0:
                area = (b1 + b2 - t) * t
                perim = 2.0 * (b1 + b2)
                return {
                    'kind': 'angle_steel',
                    'label': f'角钢 L{b1:g}×{b2:g}×{t:g}',
                    'wall_mm': t,
                    'area_mm2': area,
                    'outer_perimeter_mm': perim,
                    'joint_perimeter_mm': b1 + b2,
                    'miter': has_miter,
                }
        m_ang2 = re.search(r'(?:角钢|角铁|∠|\bL)\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        if m_ang2:
            b, t = float(m_ang2.group(1)), float(m_ang2.group(2))
            if b > t > 0:
                area = (2.0 * b - t) * t
                perim = 4.0 * b
                return {
                    'kind': 'angle_steel',
                    'label': f'角钢 L{b:g}×{b:g}×{t:g}',
                    'wall_mm': t,
                    'area_mm2': area,
                    'outer_perimeter_mm': perim,
                    'joint_perimeter_mm': 2.0 * b,
                    'miter': has_miter,
                }

    # 3. 扁钢: 扁钢 40x5 / 扁铁 50*6
    if any(k in txt for k in ('扁钢', '扁铁')):
        m_flat = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        if m_flat:
            w, t = float(m_flat.group(1)), float(m_flat.group(2))
            if w > 0 and t > 0:
                if t > w:
                    w, t = t, w
                return {
                    'kind': 'flat_bar',
                    'label': f'扁钢 {w:g}×{t:g}',
                    'wall_mm': t,
                    'area_mm2': w * t,
                    'outer_perimeter_mm': 2.0 * (w + t),
                    'joint_perimeter_mm': 2.0 * w,
                    'miter': has_miter,
                }

    # 4. 方管 / 矩形管: 40x40x3 / 60×40×2.5 / □50*50*3
    m_rect = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
    if m_rect:
        w, h, t = float(m_rect.group(1)), float(m_rect.group(2)), float(m_rect.group(3))
        if w > 2.0 * t > 0 and h > 2.0 * t > 0:
            area = w * h - (w - 2.0 * t) * (h - 2.0 * t)
            perim = 2.0 * (w + h)
            joint_perim = 2.0 * (w * math.sqrt(2.0) + h) if has_miter else perim
            kind_lbl = '方管' if math.isclose(w, h, abs_tol=1e-3) else '矩形管'
            return {
                'kind': 'rect_tube',
                'label': f'{kind_lbl} {w:g}×{h:g}×{t:g}',
                'wall_mm': t,
                'area_mm2': area,
                'outer_perimeter_mm': perim,
                'joint_perimeter_mm': joint_perim,
                'miter': has_miter,
            }

    return None


def _extract_length_mm(row: dict[str, Any]) -> float | None:
    raw_len = row.get('length_mm')
    if raw_len is not None and not isinstance(raw_len, bool) and str(raw_len).strip() != '':
        try:
            v = float(raw_len)
            if math.isfinite(v) and v > 0:
                return v
        except (TypeError, ValueError):
            pass
    joined = f"{row.get('spec', '')} {row.get('profile_spec', '')} {row.get('section', '')} {row.get('name', '')}"
    m = re.search(r'(?:L\s*=\s*|长\s*[:：]?\s*)(\d+(?:\.\d+)?)\s*(?:mm|毫米)?', joined, flags=re.I)
    if m:
        return float(m.group(1))
    m_4 = re.search(
        r'\d+(?:\.\d+)?\s*[xX×\*]\s*\d+(?:\.\d+)?\s*[xX×\*]\s*\d+(?:\.\d+)?\s*[xX×\*L\-_]+\s*(\d{2,5}(?:\.\d+)?)\b',
        joined,
    )
    if m_4:
        return float(m_4.group(1))
    return None


def estimate_weldment_frame(
    tube_rows: list[dict[str, Any]],
    *,
    sets_qty: int = 1,
    density_g_cm3: float = 7.85,
    joint_ends_per_member: float = 2.0,
    fillet_leg_mm: float | None = None,
    wire_deposition_efficiency: float = 0.88,
    weld_speed_m_per_hour: float = 4.5,
    material_rmb_per_kg: float = 5.2,
    welder_rmb_per_hour: float = 65.0,
    wire_rmb_per_kg: float = 9.5,
    powder_coat_rmb_per_m2: float = 28.0,
) -> dict[str, Any]:
    """估算焊接机架理论总重、外表面喷塑面积(m²)、焊缝总长、焊丝保护气消耗及参考成本。"""
    sets_val = max(1, int(sets_qty))
    dens = float(density_g_cm3)
    ends = float(joint_ends_per_member)
    eff = float(wire_deposition_efficiency)
    speed = float(weld_speed_m_per_hour)
    if dens <= 0 or ends < 0 or not (0.1 <= eff <= 1.0) or speed <= 0:
        raise ValueError('密度、效率与焊接速度必须在有效正数范围内。')

    items: list[dict[str, Any]] = []
    unrecognized: list[dict[str, Any]] = []

    tot_pcs = 0
    tot_len_m = 0.0
    tot_weight_kg = 0.0
    tot_area_m2 = 0.0
    tot_weld_m = 0.0
    tot_wire_kg = 0.0

    for row in tube_rows or ():
        if not isinstance(row, dict):
            continue
        sec_raw = ' '.join(
            str(row.get(k) or '').strip()
            for k in ('section', 'profile_spec', 'name', 'spec', 'note')
            if str(row.get(k) or '').strip()
        ).strip()
        parsed = parse_structural_section(sec_raw)
        length_mm = _extract_length_mm(row)

        if row.get('total_pcs') is not None:
            qty = int(row.get('total_pcs') or 0)
        elif row.get('total_qty') is not None:
            qty = int(row.get('total_qty') or 0)
        elif row.get('qty') is not None:
            qty = int(row.get('qty') or 0) * (sets_val if 'unit_qty' not in row and row.get('sets_applied') is not True else 1)
            # 注意：若传入的是单台 BOM（含 qty 且未乘套数），按 sets_qty 放大；若已是汇总表 total_pcs 则直接使用
            if 'total_pcs' not in row and row.get('is_total_qty') is True:
                qty = int(row.get('qty') or 0)
        else:
            qty = int(row.get('unit_qty') or 1) * sets_val
        if qty < 1:
            continue

        if parsed is None or length_mm is None or length_mm <= 0:
            unrecognized.append({
                'raw_section': sec_raw,
                'length_mm': length_mm,
                'qty': qty,
                'reason': '未能解析型材截面尺寸或单支长度',
            })
            continue

        len_m_each = length_mm / 1000.0
        len_m_total = len_m_each * qty
        # area(mm²) * length(m) * density(g/cm³) / 1000 -> kg  (1 mm² * 1 m = 1 cm³; 1 cm³ * 7.85g = 7.85g = 0.00785 kg)
        weight_kg = parsed['area_mm2'] * len_m_total * dens / 1000.0
        outer_area_m2 = (parsed['outer_perimeter_mm'] / 1000.0) * len_m_total
        weld_len_m = (parsed['joint_perimeter_mm'] / 1000.0) * ends * qty

        leg = float(fillet_leg_mm) if fillet_leg_mm is not None else min(max(parsed['wall_mm'] * 0.8, 2.0), 6.0)
        # 等腰直角角焊缝截面积 ≈ 0.5 * leg² * 1.15 (含余高系数) mm²
        throat_area_mm2 = 0.5 * leg * leg * 1.15
        deposited_kg = throat_area_mm2 * weld_len_m * dens / 1000.0
        wire_kg = deposited_kg / eff

        items.append({
            'section': parsed['label'],
            'raw_section': sec_raw,
            'kind': parsed['kind'],
            'miter': parsed['miter'],
            'length_mm': round(length_mm, 2),
            'qty': qty,
            'total_length_m': round(len_m_total, 3),
            'weight_kg': round(weight_kg, 2),
            'outer_area_m2': round(outer_area_m2, 3),
            'weld_length_m': round(weld_len_m, 3),
            'fillet_leg_mm': round(leg, 2),
            'weld_wire_kg': round(wire_kg, 3),
        })

        tot_pcs += qty
        tot_len_m += len_m_total
        tot_weight_kg += weight_kg
        tot_area_m2 += outer_area_m2
        tot_weld_m += weld_len_m
        tot_wire_kg += wire_kg

    weld_hours = tot_weld_m / speed if tot_weld_m > 0 else 0.0
    # 保护气按有效电弧时间（约占组对焊接总工时 35%）× 15 L/min 估算
    gas_liters = weld_hours * 0.35 * 60.0 * 15.0
    mat_cost = tot_weight_kg * float(material_rmb_per_kg)
    weld_cost = weld_hours * float(welder_rmb_per_hour) + tot_wire_kg * float(wire_rmb_per_kg)
    coat_cost = tot_area_m2 * float(powder_coat_rmb_per_m2)
    total_cost = mat_cost + weld_cost + coat_cost

    return {
        'schema_version': 1,
        'kind': 'weldment_frame_estimate',
        'sets_qty': sets_val,
        'density_g_cm3': dens,
        'items': items,
        'unrecognized_items': unrecognized,
        'totals': {
            'member_types_count': len(items),
            'total_pieces': tot_pcs,
            'total_length_m': round(tot_len_m, 2),
            'total_weight_kg': round(tot_weight_kg, 2),
            'outer_surface_area_m2': round(tot_area_m2, 2),
            'estimated_weld_length_m': round(tot_weld_m, 2),
            'weld_wire_kg': round(tot_wire_kg, 2),
            'shielding_gas_L': round(gas_liters, 1),
            'welding_grinding_hours': round(weld_hours, 2),
            'material_cost_rmb': round(mat_cost, 2),
            'welding_cost_rmb': round(weld_cost, 2),
            'coating_cost_rmb': round(coat_cost, 2),
            'total_estimated_cost_rmb': round(total_cost, 2),
        },
        'rates': {
            'material_rmb_per_kg': float(material_rmb_per_kg),
            'welder_rmb_per_hour': float(welder_rmb_per_hour),
            'wire_rmb_per_kg': float(wire_rmb_per_kg),
            'powder_coat_rmb_per_m2': float(powder_coat_rmb_per_m2),
        },
        'estimation_only': True,
        'production_approved': False,
    }
