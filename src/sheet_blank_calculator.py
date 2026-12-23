# -*- coding: utf-8 -*-
"""多道折弯展开料长试算与车间试折实测反推校准器（严禁猜测默认 K 因子）。"""

from __future__ import annotations

import math
from typing import Any

from bend_allowance import (
    compute_bend_allowance,
    k_factor_from_bend_deduction,
    outside_setback_mm,
)
from factory_craft_settings import load_craft_config, match_craft_bend_rule


def _parse_positive_floats(values: list[float] | tuple[float, ...] | str, label: str) -> list[float]:
    if isinstance(values, str):
        parts = [p.strip() for p in values.replace('，', ',').replace(';', ',').replace('+', ',').split(',') if p.strip()]
        raw = [float(p) for p in parts]
    else:
        raw = [float(v) for v in (values or ())]
    if not raw:
        raise ValueError(f'{label}不能为空')
    for v in raw:
        if not math.isfinite(v) or v <= 0:
            raise ValueError(f'{label}必须为大于 0 的有限数值')
    return raw


def calculate_multibend_flat_length(
    thickness_mm: float,
    legs_mm: list[float] | tuple[float, ...] | str,
    bends: list[dict[str, Any]] | None = None,
    *,
    default_radius_mm: float = 1.0,
    default_angle_degrees: float = 90.0,
    explicit_deduction_mm: float | None = None,
    explicit_k_factor: float | None = None,
    craft_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calculate total flat blank length for an N-leg, (N-1)-bend profile without guessing K."""
    if isinstance(thickness_mm, bool) or not math.isfinite(float(thickness_mm)) or float(thickness_mm) <= 0:
        raise ValueError('板厚必须大于 0 mm')
    t_mm = float(thickness_mm)
    clean_legs = _parse_positive_floats(legs_mm, '外尺寸边长')
    if len(clean_legs) < 2:
        raise ValueError('至少需要输入 2 段外尺寸边长（至少 1 道折弯）')

    expected_bends = len(clean_legs) - 1
    if bends is None:
        bend_specs = [
            {'radius_mm': float(default_radius_mm), 'angle_degrees': float(default_angle_degrees)}
            for _ in range(expected_bends)
        ]
    else:
        if len(bends) == 1 and expected_bends > 1:
            bend_specs = [dict(bends[0]) for _ in range(expected_bends)]
        elif len(bends) == expected_bends:
            bend_specs = [dict(b) for b in bends]
        else:
            raise ValueError(f'{len(clean_legs)} 段边长对应 {expected_bends} 道折弯，当前传入了 {len(bends)} 道折弯参数')

    cfg = craft_config if craft_config is not None else load_craft_config()
    bend_details: list[dict[str, Any]] = []
    unconfirmed_bends: list[dict[str, Any]] = []
    missing_bends: list[dict[str, Any]] = []
    total_deduction = 0.0

    for idx, b in enumerate(bend_specs, start=1):
        r_mm = float(b.get('radius_mm', default_radius_mm))
        ang_deg = float(b.get('angle_degrees', default_angle_degrees))
        b_bd = b.get('deduction_mm', explicit_deduction_mm)
        b_k = b.get('k_factor', explicit_k_factor)

        if b_bd is not None and str(b_bd).strip() != '':
            bd_val = float(b_bd)
            ossb = outside_setback_mm(t_mm, r_mm, ang_deg)
            ba_val = 2.0 * ossb - bd_val
            derived_k = k_factor_from_bend_deduction(t_mm, r_mm, ang_deg, bd_val)
            detail = {
                'bend_index': idx,
                'radius_mm': r_mm,
                'angle_degrees': ang_deg,
                'deduction_mm': round(bd_val, 4),
                'bend_allowance_mm': round(ba_val, 4),
                'outside_setback_mm': round(ossb, 4),
                'derived_k_factor': round(derived_k, 4),
                'source': 'explicit_deduction',
                'confirmed': False,
                'rule_id': '',
            }
            unconfirmed_bends.append(detail)
            bend_details.append(detail)
            total_deduction += bd_val
        elif b_k is not None and str(b_k).strip() != '':
            k_val = float(b_k)
            comp = compute_bend_allowance(t_mm, r_mm, ang_deg, k_val)
            detail = {
                'bend_index': idx,
                'radius_mm': r_mm,
                'angle_degrees': ang_deg,
                'deduction_mm': round(comp.bend_deduction_mm, 4),
                'bend_allowance_mm': round(comp.bend_allowance_mm, 4),
                'outside_setback_mm': round(comp.outside_setback_mm, 4),
                'derived_k_factor': round(comp.k_factor, 4),
                'source': 'explicit_k_factor',
                'confirmed': False,
                'rule_id': '',
            }
            unconfirmed_bends.append(detail)
            bend_details.append(detail)
            total_deduction += comp.bend_deduction_mm
        else:
            hit = match_craft_bend_rule(t_mm, r_mm, ang_deg, cfg=cfg)
            if not hit.get('matched'):
                miss = {
                    'bend_index': idx,
                    'thickness_mm': t_mm,
                    'radius_mm': r_mm,
                    'angle_degrees': ang_deg,
                    'reason': hit.get('label', '本厂折弯规则表未覆盖该参数，禁止猜测默认 K 因子'),
                }
                missing_bends.append(miss)
                bend_details.append({
                    'bend_index': idx,
                    'radius_mm': r_mm,
                    'angle_degrees': ang_deg,
                    'deduction_mm': None,
                    'source': 'missing_rule',
                    'confirmed': False,
                    'rule_id': '',
                    'reason': miss['reason'],
                })
                continue
            bd_val = float(hit['deduction_mm'])
            ossb = outside_setback_mm(t_mm, r_mm, ang_deg)
            ba_val = 2.0 * ossb - bd_val
            derived_k = k_factor_from_bend_deduction(t_mm, r_mm, ang_deg, bd_val)
            conf = bool(hit.get('confirmed'))
            detail = {
                'bend_index': idx,
                'radius_mm': r_mm,
                'angle_degrees': ang_deg,
                'deduction_mm': round(bd_val, 4),
                'bend_allowance_mm': round(ba_val, 4),
                'outside_setback_mm': round(ossb, 4),
                'derived_k_factor': round(derived_k, 4),
                'source': 'factory_rule',
                'confirmed': conf,
                'rule_id': str(hit.get('rule_id') or ''),
            }
            if not conf:
                unconfirmed_bends.append(detail)
            bend_details.append(detail)
            total_deduction += bd_val

    sum_legs = sum(clean_legs)
    if missing_bends:
        return {
            'schema_version': 1,
            'kind': 'sheet_multibend_blank_calc',
            'status': 'pending_confirmation',
            'thickness_mm': t_mm,
            'legs_mm': clean_legs,
            'bend_count': expected_bends,
            'sum_outer_legs_mm': round(sum_legs, 4),
            'total_deduction_mm': None,
            'flat_length_mm': None,
            'bends': bend_details,
            'missing_bends': missing_bends,
            'unconfirmed_bends': unconfirmed_bends,
            'formula_text': '缺本厂折弯扣除规则或显式扣数，拒绝猜测通用 K 因子',
            'estimation_only': True,
            'production_approved': False,
        }

    flat_mm = sum_legs - total_deduction
    if flat_mm <= 0:
        raise ValueError(f'计算所得展开长 ({flat_mm:.2f} mm) <= 0，请核对外边长与扣除量是否合理')

    legs_expr = ' + '.join(f'{v:g}' for v in clean_legs)
    bds_expr = ' - '.join(f"{b['deduction_mm']:g}" for b in bend_details)
    all_confirmed = len(unconfirmed_bends) == 0
    return {
        'schema_version': 1,
        'kind': 'sheet_multibend_blank_calc',
        'status': 'ready' if all_confirmed else 'review_required',
        'thickness_mm': t_mm,
        'legs_mm': clean_legs,
        'bend_count': expected_bends,
        'sum_outer_legs_mm': round(sum_legs, 4),
        'total_deduction_mm': round(total_deduction, 4),
        'flat_length_mm': round(flat_mm, 3),
        'bends': bend_details,
        'missing_bends': [],
        'unconfirmed_bends': unconfirmed_bends,
        'formula_text': f"L = ({legs_expr}) - ({bds_expr}) = {flat_mm:.2f} mm",
        'estimation_only': not all_confirmed,
        'production_approved': False,
    }


def calibrate_bend_from_measured_flat(
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float,
    legs_mm: list[float] | tuple[float, ...] | str,
    measured_flat_mm: float,
    *,
    bend_count: int | None = None,
) -> dict[str, Any]:
    """Back-calculate single-bend BD and equivalent K factor from shop-floor measured flat blank."""
    if isinstance(thickness_mm, bool) or not math.isfinite(float(thickness_mm)) or float(thickness_mm) <= 0:
        raise ValueError('板厚必须大于 0 mm')
    t_mm = float(thickness_mm)
    r_mm = float(radius_mm)
    ang_deg = float(angle_degrees)
    meas = float(measured_flat_mm)
    if not math.isfinite(meas) or meas <= 0:
        raise ValueError('实测展开总长必须大于 0 mm')

    clean_legs = _parse_positive_floats(legs_mm, '试折样件外边长')
    n_bends = int(bend_count) if bend_count is not None else (len(clean_legs) - 1)
    if n_bends <= 0:
        raise ValueError('折弯道数必须 >= 1（至少 2 段边长）')

    sum_legs = sum(clean_legs)
    total_bd = sum_legs - meas
    per_bend_bd = total_bd / n_bends
    ossb = outside_setback_mm(t_mm, r_mm, ang_deg)
    ba_val = 2.0 * ossb - per_bend_bd
    derived_k = k_factor_from_bend_deduction(t_mm, r_mm, ang_deg, per_bend_bd)

    warnings: list[str] = []
    if per_bend_bd < 0:
        warnings.append(f'反推每弯扣除为负值 ({per_bend_bd:.3f} mm)，请核对是否误用内尺寸代替外尖角尺寸')
    if ba_val <= 0:
        warnings.append(f'反推折弯补偿 BA <= 0 ({ba_val:.3f} mm)，物理上不成立，请复核实测值与内R')
    if not (0.0 <= derived_k <= 1.0):
        warnings.append(f'反推等效 K={derived_k:.3f} 超出常规中性层范围 [0, 1]，建议复测折弯样件')

    rule_id = f"shop_t{t_mm:g}_r{r_mm:g}_a{ang_deg:g}".replace('.', 'p')
    return {
        'schema_version': 1,
        'kind': 'bend_trial_calibration',
        'thickness_mm': t_mm,
        'radius_mm': r_mm,
        'angle_degrees': ang_deg,
        'legs_mm': clean_legs,
        'bend_count': n_bends,
        'sum_outer_legs_mm': round(sum_legs, 4),
        'measured_flat_mm': round(meas, 4),
        'total_deduction_mm': round(total_bd, 4),
        'per_bend_deduction_mm': round(per_bend_bd, 3),
        'bend_allowance_mm': round(ba_val, 4),
        'outside_setback_mm': round(ossb, 4),
        'derived_k_factor': round(derived_k, 4),
        'deduction_to_thickness_ratio': round(per_bend_bd / t_mm, 3),
        'physical_plausible': len(warnings) == 0,
        'warnings': warnings,
        'suggested_rule': {
            'id': rule_id,
            'thickness_mm': t_mm,
            'radius_mm': r_mm,
            'angle_degrees': ang_deg,
            'deduction_mm': round(max(0.0, per_bend_bd), 2),
            'confirmed': False,
            'source': f'车间试折实测校准 (外尺寸和 {sum_legs:g}mm -> 展开 {meas:g}mm / {n_bends}弯)',
        },
        'production_approved': False,
    }
