# -*- coding: utf-8 -*-
"""磁偶/机械无杆气缸推包机构选型、偏心矩与缓冲校核、五步节拍时序冲突检测及 BOM 写入（参考选型，投产前须核对样本）。"""

from __future__ import annotations

import math
from typing import Any

# 参考滑台/磁偶无杆气缸规格目录（选型下限参考值，投产前务必对照实购品牌样本确认）
DEFAULT_RODLESS_CATALOG: list[dict[str, Any]] = [
    {'bore_mm': 16, 'series': 'CY3B/MY1B-16', 'max_m1_nm': 4.5,  'max_m2_nm': 2.0,  'max_m3_nm': 4.5,  'max_kinetic_energy_j': 0.25},
    {'bore_mm': 20, 'series': 'CY3B/MY1B-20', 'max_m1_nm': 9.0,  'max_m2_nm': 4.0,  'max_m3_nm': 9.0,  'max_kinetic_energy_j': 0.45},
    {'bore_mm': 25, 'series': 'CY3B/MY1B-25', 'max_m1_nm': 16.0, 'max_m2_nm': 7.5,  'max_m3_nm': 16.0, 'max_kinetic_energy_j': 0.80},
    {'bore_mm': 32, 'series': 'CY3B/MY1B-32', 'max_m1_nm': 32.0, 'max_m2_nm': 15.0, 'max_m3_nm': 32.0, 'max_kinetic_energy_j': 1.40},
    {'bore_mm': 40, 'series': 'CY3B/MY1B-40', 'max_m1_nm': 55.0, 'max_m2_nm': 26.0, 'max_m3_nm': 55.0, 'max_kinetic_energy_j': 2.20},
    {'bore_mm': 50, 'series': 'CY3B/MY1B-50', 'max_m1_nm': 90.0, 'max_m2_nm': 42.0, 'max_m3_nm': 90.0, 'max_kinetic_energy_j': 3.50},
    {'bore_mm': 63, 'series': 'CY3B/MY1B-63', 'max_m1_nm': 140.0, 'max_m2_nm': 65.0, 'max_m3_nm': 140.0, 'max_kinetic_energy_j': 5.20},
]

_GRAVITY = 9.81


def _num_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def evaluate_rodless_pusher(
    spec: dict[str, Any],
    *,
    catalog: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """根据显式工艺载荷与节拍要求校核无杆气缸缸径、偏心矩、缓冲能量及五步节拍防撞时序。"""
    if not isinstance(spec, dict):
        raise ValueError('spec 必须是配置字典')

    mass = _num_or_none(spec.get('load_mass_kg'))
    stroke_mm = _num_or_none(spec.get('stroke_mm'))
    pressure_mpa = _num_or_none(spec.get('air_pressure_mpa'))
    friction = _num_or_none(spec.get('friction_coeff'))
    measured_thrust = _num_or_none(spec.get('measured_thrust_n'))
    target_cycle_s = _num_or_none(spec.get('target_cycle_s'))
    ppm = _num_or_none(spec.get('ppm'))

    if target_cycle_s is None and ppm is not None and ppm > 0:
        target_cycle_s = 60.0 / ppm

    missing: list[str] = []
    if mass is None or mass <= 0:
        missing.append('load_mass_kg (负载/推包总质量 kg)')
    if stroke_mm is None or stroke_mm <= 0:
        missing.append('stroke_mm (推包有效行程 mm)')
    if pressure_mpa is None or pressure_mpa <= 0:
        missing.append('air_pressure_mpa (供气压力 MPa)')
    if target_cycle_s is None or target_cycle_s <= 0:
        missing.append('target_cycle_s 或 ppm (目标节拍周期)')
    if (friction is None or friction < 0) and (measured_thrust is None or measured_thrust <= 0):
        missing.append('friction_coeff (滑动/滚筒摩擦系数 μ) 或 measured_thrust_n (实测推力 N)')

    if missing:
        return {
            'schema_version': 1,
            'status': 'pending_input',
            'missing_fields': missing,
            'message': '以下现场参数尚未明确提供，拒绝盲目推荐缸径：' + '；'.join(missing),
            'recommended': None,
            'bom_rows': [],
            'production_approved': False,
        }

    assert mass is not None and stroke_mm is not None and pressure_mpa is not None and target_cycle_s is not None
    mounting = str(spec.get('mounting') or 'horizontal').strip().lower()
    if mounting not in {'horizontal', 'vertical'}:
        mounting = 'horizontal'
    safety_factor = _num_or_none(spec.get('safety_factor')) or 1.5
    if safety_factor < 1.0:
        safety_factor = 1.0

    # 五步节拍时间分解
    stroke_m = stroke_mm / 1000.0
    t_infeed = _num_or_none(spec.get('infeed_detect_s'))
    t_infeed = 0.25 if t_infeed is None else max(0.05, t_infeed)
    t_push = _num_or_none(spec.get('push_time_s'))
    t_push = round(max(0.35, stroke_m / 0.55), 3) if t_push is None else max(0.1, t_push)
    t_dwell = _num_or_none(spec.get('dwell_s'))
    t_dwell = 0.20 if t_dwell is None else max(0.05, t_dwell)
    t_return = _num_or_none(spec.get('return_time_s'))
    t_return = t_push if t_return is None else max(0.1, t_return)
    t_clear = _num_or_none(spec.get('clearance_margin_s'))
    t_clear = 0.20 if t_clear is None else max(0.0, t_clear)

    # 速度与动能估算 (1.5 倍平均速度近似梯形/缓冲曲线峰值速度)
    v_avg = stroke_m / t_push
    v_max = 1.5 * v_avg
    accel = v_max / max(0.08, 0.3 * t_push)
    kinetic_energy_j = 0.5 * mass * (v_max ** 2)

    if measured_thrust is not None and measured_thrust > 0:
        required_force_n = measured_thrust
    elif mounting == 'vertical':
        required_force_n = mass * (_GRAVITY + accel)
    else:
        mu = float(friction if friction is not None else 0.3)
        required_force_n = mass * _GRAVITY * mu + mass * accel

    design_force_n = required_force_n * safety_factor

    # 偏心矩校核 (M1=俯仰, M2=侧倾, M3=偏航)
    raw_off = spec.get('load_offset_mm') or (0.0, 0.0, 0.0)
    lx_mm, ly_mm, lz_mm = (float(raw_off[0]), float(raw_off[1]), float(raw_off[2])) if len(raw_off) == 3 else (0.0, 0.0, 0.0)
    lx_m, ly_m, lz_m = abs(lx_mm) / 1000.0, abs(ly_mm) / 1000.0, abs(lz_mm) / 1000.0
    m1_nm = (mass * _GRAVITY * lx_m) + (required_force_n * lz_m)
    m2_nm = mass * _GRAVITY * ly_m
    m3_nm = required_force_n * ly_m

    rows = list(catalog or DEFAULT_RODLESS_CATALOG)
    rows.sort(key=lambda r: float(r['bore_mm']))
    candidates: list[dict[str, Any]] = []
    recommended: dict[str, Any] | None = None

    for entry in rows:
        bore_mm = float(entry['bore_mm'])
        area_m2 = math.pi * ((bore_mm / 1000.0) / 2.0) ** 2
        # 无杆气缸考虑磁耦滑块/密封效率取 0.85
        avail_thrust_n = area_m2 * (pressure_mpa * 1_000_000.0) * 0.85
        thrust_ok = avail_thrust_n >= design_force_n

        moment_ratio = (
            m1_nm / max(1e-6, float(entry['max_m1_nm']))
            + m2_nm / max(1e-6, float(entry['max_m2_nm']))
            + m3_nm / max(1e-6, float(entry['max_m3_nm']))
        )
        moment_ok = moment_ratio <= 1.0
        cushion_limit_j = float(entry['max_kinetic_energy_j'])
        needs_ext_absorber = kinetic_energy_j > cushion_limit_j

        cand = {
            'bore_mm': int(round(bore_mm)) if bore_mm.is_integer() else bore_mm,
            'series': str(entry.get('series') or f'BORE-{bore_mm:g}'),
            'effective_thrust_n': round(avail_thrust_n, 1),
            'thrust_margin_ratio': round(avail_thrust_n / max(1e-6, required_force_n), 2),
            'thrust_ok': thrust_ok,
            'moment_load_ratio': round(moment_ratio, 3),
            'moment_ok': moment_ok,
            'cushion_limit_j': cushion_limit_j,
            'needs_external_shock_absorber': needs_ext_absorber,
            'passed': bool(thrust_ok and moment_ok),
        }
        candidates.append(cand)
        if recommended is None and cand['passed']:
            recommended = cand

    # 5 步节拍防撞时序表
    steps_raw = [
        ('1. 包到位光电防抖检测', t_infeed),
        ('2. 无杆气缸推出推包', t_push),
        ('3. 推包到位稳停保压', t_dwell),
        ('4. 无杆气缸回程复位', t_return),
        ('5. 复位确认允许下包进入', t_clear),
    ]
    timeline: list[dict[str, Any]] = []
    cur_t = 0.0
    conflict_steps: list[str] = []
    for label, dur in steps_raw:
        end_t = round(cur_t + dur, 3)
        exceeds = end_t > target_cycle_s + 1e-6
        if exceeds:
            conflict_steps.append(label)
        timeline.append({
            'step': label,
            'start_s': round(cur_t, 3),
            'end_s': end_t,
            'duration_s': round(dur, 3),
            'exceeds_target_cycle': exceeds,
        })
        cur_t = end_t

    total_cycle_s = round(cur_t, 3)
    sequence_conflict = total_cycle_s > target_cycle_s + 1e-6
    overlap_s = round(max(0.0, total_cycle_s - target_cycle_s), 3)
    max_ppm = round(60.0 / total_cycle_s, 1) if total_cycle_s > 0 else 0.0

    warnings: list[str] = []
    if recommended is None:
        warnings.append('标准 Ø16~Ø63 目录内无满足推力或偏心矩的型号，请降重、加外导向滑轨或提高供气压力。')
    elif recommended['needs_external_shock_absorber']:
        warnings.append(
            f"末端冲击动能 {kinetic_energy_j:.2f} J 超过气缸内置缓冲上限 {recommended['cushion_limit_j']:g} J，"
            "必须两端外配液压缓冲器！"
        )
    if sequence_conflict:
        warnings.append(
            f"⚠ 节拍防撞冲突：动作总周期 {total_cycle_s:g} s > 目标节拍 {target_cycle_s:g} s"
            f"（重叠 {overlap_s:g} s，受影响动作：{' / '.join(conflict_steps)}），存在推杆未退回撞下包风险！"
        )

    status = 'no_match' if recommended is None else ('warning' if warnings else 'ok')
    result: dict[str, Any] = {
        'schema_version': 1,
        'status': status,
        'catalog_source': '参考选型表（CY3B/MY1B 典型系列，投产前请核对采购样本）',
        'inputs': {
            'load_mass_kg': mass,
            'stroke_mm': stroke_mm,
            'air_pressure_mpa': pressure_mpa,
            'target_cycle_s': round(target_cycle_s, 3),
            'mounting': mounting,
            'safety_factor': safety_factor,
            'load_offset_mm': [lx_mm, ly_mm, lz_mm],
        },
        'calculations': {
            'required_force_n': round(required_force_n, 2),
            'design_force_n': round(design_force_n, 2),
            'v_avg_m_s': round(v_avg, 3),
            'v_max_m_s': round(v_max, 3),
            'accel_m_s2': round(accel, 2),
            'kinetic_energy_j': round(kinetic_energy_j, 3),
            'm1_pitch_nm': round(m1_nm, 3),
            'm2_roll_nm': round(m2_nm, 3),
            'm3_yaw_nm': round(m3_nm, 3),
        },
        'sequence_timeline': timeline,
        'total_cycle_s': total_cycle_s,
        'max_achievable_ppm': max_ppm,
        'sequence_conflict': sequence_conflict,
        'overlap_s': overlap_s,
        'conflict_steps': conflict_steps,
        'recommended': recommended,
        'candidates': candidates,
        'warnings': warnings,
        'production_approved': False,
    }
    result['bom_rows'] = build_pusher_bom_rows(result, qty=int(spec.get('qty') or 1)) if recommended else []
    return result


def build_pusher_bom_rows(evaluation: dict[str, Any], *, qty: int = 1) -> list[dict[str, Any]]:
    """根据无杆气缸选型结果生成标准外购 BOM 行（可直接写入交付 BOM 表）。"""
    rec = evaluation.get('recommended')
    if not isinstance(rec, dict):
        return []
    inp = evaluation.get('inputs') or {}
    bore = rec['bore_mm']
    stroke = float(inp.get('stroke_mm') or 0)
    pressure = float(inp.get('air_pressure_mpa') or 0.5)
    mounting = str(inp.get('mounting') or 'horizontal')
    ek = float((evaluation.get('calculations') or {}).get('kinetic_energy_j') or 0.0)
    qty_val = max(1, int(qty))

    rows: list[dict[str, Any]] = [
        {
            'name': f"无杆气缸 ({rec['series']})",
            'spec': f"Ø{bore} × 行程 {stroke:g}mm ({mounting}, {pressure:g}MPa, 含磁环)",
            'qty': qty_val,
            'remark': '外购件',
        },
        {
            'name': '气缸调速阀',
            'spec': f'适配 Ø{bore} 无杆气缸 (进/排节流成对)',
            'qty': qty_val * 2,
            'remark': '外购件',
        },
        {
            'name': '磁性开关',
            'spec': f'DC24V 2线制 适配 Ø{bore} 缸筒 (伸出/退回到位检测)',
            'qty': qty_val * 2,
            'remark': '外购件',
        },
    ]
    if rec.get('needs_external_shock_absorber'):
        rows.append({
            'name': '外置液压缓冲器',
            'spec': f'两端成对配置 (单次吸收动能 ≥ {ek:.2f} J)',
            'qty': qty_val * 2,
            'remark': '外购件',
        })
    return rows
