# -*- coding: utf-8 -*-
"""动力滚筒线 / 皮带线主传动电机功率、减速比、链轮/同步带配速及滚筒轴径挠度校核（参考选型，须工程复核）。"""

from __future__ import annotations

import math
from typing import Any

STANDARD_GEARMOTOR_POWER_KW: tuple[float, ...] = (0.12, 0.18, 0.25, 0.37, 0.55, 0.75, 1.1, 1.5, 2.2, 3.0, 4.0)
STANDARD_GEAR_RATIOS: tuple[float, ...] = (5.0, 7.5, 10.0, 15.0, 20.0, 25.0, 30.0, 40.0, 50.0, 60.0, 80.0, 100.0)
_GRAVITY = 9.81
_STEEL_E_MPA = 210000.0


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


def evaluate_conveyor_drive(spec: dict[str, Any]) -> dict[str, Any]:
    """根据线体总载重、线速、滚筒直径与摩擦系数校核驱动功率、减速比、链轮速比与可选滚筒挠度。"""
    if not isinstance(spec, dict):
        raise ValueError('spec 必须是配置字典')

    load_kg = _num_or_none(spec.get('total_load_kg'))
    speed_m_min = _num_or_none(spec.get('line_speed_m_min'))
    roller_dia_mm = _num_or_none(spec.get('roller_diameter_mm'))
    mu = _num_or_none(spec.get('friction_coeff'))

    missing: list[str] = []
    if load_kg is None or load_kg <= 0:
        missing.append('total_load_kg (输送线总载重 kg)')
    if speed_m_min is None or speed_m_min <= 0:
        missing.append('line_speed_m_min (输送线速度 m/min)')
    if roller_dia_mm is None or roller_dia_mm <= 0:
        missing.append('roller_diameter_mm (驱动滚筒外径 mm)')
    if mu is None or mu <= 0:
        missing.append('friction_coeff (滚动/滑动综合摩擦系数 μ)')

    if missing:
        return {
            'schema_version': 1,
            'status': 'pending_input',
            'missing_fields': missing,
            'message': '以下输送线工况参数缺失，拒绝估算功率或拍脑袋定型：' + '；'.join(missing),
            'recommended': None,
            'bom_rows': [],
            'production_approved': False,
        }

    assert load_kg is not None and speed_m_min is not None and roller_dia_mm is not None and mu is not None
    conveyor_type = str(spec.get('conveyor_type') or 'roller').strip().lower()
    if conveyor_type not in {'roller', 'belt'}:
        conveyor_type = 'roller'
    incline_deg = _num_or_none(spec.get('incline_deg')) or 0.0
    if not (-45.0 <= incline_deg <= 45.0):
        raise ValueError('爬坡倾角 incline_deg 必须在 [-45°, 45°] 之间')
    eta = _num_or_none(spec.get('drive_efficiency')) or 0.80
    if not (0.2 <= eta <= 0.99):
        raise ValueError('传动总效率 drive_efficiency 必须在 [0.2, 0.99] 之间')
    sf = _num_or_none(spec.get('safety_factor')) or 1.5
    if sf < 1.0:
        sf = 1.0
    motor_rpm = _num_or_none(spec.get('motor_rpm')) or 1400.0
    if motor_rpm <= 0:
        raise ValueError('电机额定转速 motor_rpm 必须 > 0')

    theta = math.radians(incline_deg)
    pull_n = max(0.0, load_kg * _GRAVITY * (mu * math.cos(theta) + math.sin(theta)))
    radius_m = (roller_dia_mm / 1000.0) / 2.0
    torque_req_nm = pull_n * radius_m
    torque_design_nm = torque_req_nm * sf
    speed_m_s = speed_m_min / 60.0
    power_req_kw = (pull_n * speed_m_s) / (1000.0 * eta)
    power_design_kw = power_req_kw * sf
    roller_rpm = (speed_m_min * 1000.0) / (math.pi * roller_dia_mm)
    exact_total_ratio = motor_rpm / max(1e-6, roller_rpm)

    sel_power = next((p for p in STANDARD_GEARMOTOR_POWER_KW if p >= power_design_kw - 1e-9), None)
    power_exceeded = sel_power is None
    chosen_power = sel_power if sel_power is not None else STANDARD_GEARMOTOR_POWER_KW[-1]

    # 从标准齿轮比选最接近的速比，并推荐链轮/同步带齿数补偿至实际期望线速
    # 目标在链条二次减速比控制在 0.67 ~ 2.0 范围内选标准减速比
    best_ratio = min(
        STANDARD_GEAR_RATIOS,
        key=lambda r: abs(math.log((exact_total_ratio / r))) if exact_total_ratio > 0 else 999.0,
    )
    stage2_ratio = exact_total_ratio / best_ratio
    z_driver = 17
    z_driven = max(12, min(48, int(round(z_driver * stage2_ratio))))
    actual_total_ratio = best_ratio * (z_driven / z_driver)
    actual_roller_rpm = motor_rpm / actual_total_ratio
    actual_speed_m_min = (actual_roller_rpm * math.pi * roller_dia_mm) / 1000.0
    speed_error_pct = ((actual_speed_m_min - speed_m_min) / speed_m_min) * 100.0

    # 可选：滚筒管壁弯曲挠度校核（提供长度+外径+壁厚+单包最大重时才核算）
    r_len = _num_or_none(spec.get('roller_length_mm'))
    r_od = _num_or_none(spec.get('roller_od_mm')) or roller_dia_mm
    r_wall = _num_or_none(spec.get('roller_wall_mm'))
    box_kg = _num_or_none(spec.get('max_single_box_kg'))
    deflection_check: dict[str, Any] | None = None
    warnings: list[str] = []

    if r_len is not None and r_wall is not None and box_kg is not None:
        if r_len <= 0 or r_od <= 0 or r_wall <= 0 or (2.0 * r_wall) >= r_od or box_kg <= 0:
            raise ValueError('滚筒长度、外径、壁厚与单包重量参数无效')
        r_id = r_od - 2.0 * r_wall
        moment_i = (math.pi / 64.0) * (r_od ** 4 - r_id ** 4)
        w_n = box_kg * _GRAVITY
        delta_mm = (w_n * (r_len ** 3)) / (48.0 * _STEEL_E_MPA * moment_i)
        limit_mm = r_len / 500.0
        deflection_ok = delta_mm <= limit_mm + 1e-6
        deflection_check = {
            'roller_length_mm': round(r_len, 2),
            'roller_od_mm': round(r_od, 2),
            'roller_wall_mm': round(r_wall, 2),
            'max_single_box_kg': round(box_kg, 2),
            'deflection_mm': round(delta_mm, 4),
            'allowable_limit_mm': round(limit_mm, 4),
            'passed': deflection_ok,
        }
        if not deflection_ok:
            warnings.append(
                f"⚠ 滚筒挠度超限：跨度 {r_len:g} mm 实算挠度 {delta_mm:.3f} mm > 许用 {limit_mm:.3f} mm (L/500)，请加厚管壁或增大滚筒直径！"
            )

    if power_exceeded:
        warnings.append(f'计算设计功率 {power_design_kw:.3f} kW 超出内置 4.0 kW 参考系列，需按非标大功率电机核型。')
    if abs(speed_error_pct) > 10.0:
        warnings.append(f'机械分级速比与目标线速偏差 {speed_error_pct:+.1f}%，建议选配变频器调速微调线速。')

    status = 'warning' if warnings else 'ok'
    recommended = {
        'motor_power_kw': chosen_power,
        'gear_ratio': best_ratio,
        'motor_rpm': motor_rpm,
        'driver_sprocket_teeth': z_driver,
        'driven_sprocket_teeth': z_driven,
        'actual_roller_rpm': round(actual_roller_rpm, 2),
        'actual_speed_m_min': round(actual_speed_m_min, 2),
        'speed_error_pct': round(speed_error_pct, 2),
        'inverter_recommended': abs(speed_error_pct) > 10.0,
    }
    res: dict[str, Any] = {
        'schema_version': 1,
        'status': status,
        'catalog_source': '参考4极三相异步齿轮减速电机系列 (1400rpm，投产前请对照厂家样本复核)',
        'inputs': {
            'conveyor_type': conveyor_type,
            'total_load_kg': load_kg,
            'line_speed_m_min': speed_m_min,
            'roller_diameter_mm': roller_dia_mm,
            'friction_coeff': mu,
            'incline_deg': incline_deg,
            'drive_efficiency': eta,
            'safety_factor': sf,
        },
        'calculations': {
            'tangential_pull_n': round(pull_n, 2),
            'required_torque_nm': round(torque_req_nm, 2),
            'design_torque_nm': round(torque_design_nm, 2),
            'target_roller_rpm': round(roller_rpm, 2),
            'exact_total_ratio': round(exact_total_ratio, 2),
            'required_power_kw': round(power_req_kw, 4),
            'design_power_kw': round(power_design_kw, 4),
        },
        'recommended': recommended,
        'deflection_check': deflection_check,
        'warnings': warnings,
        'production_approved': False,
    }
    res['bom_rows'] = build_conveyor_drive_bom_rows(res, qty=int(spec.get('qty') or 1))
    return res


def build_conveyor_drive_bom_rows(evaluation: dict[str, Any], *, qty: int = 1) -> list[dict[str, Any]]:
    rec = evaluation.get('recommended')
    if not isinstance(rec, dict):
        return []
    qty_val = max(1, int(qty))
    ctype = (evaluation.get('inputs') or {}).get('conveyor_type', 'roller')
    pwr = rec['motor_power_kw']
    ratio = rec['gear_ratio']
    rows: list[dict[str, Any]] = [
        {
            'name': f'齿轮减速电机 ({pwr:g}kW)',
            'spec': f"{pwr:g}kW · i={ratio:g} · 380V 4极卧式 (约{round(rec['motor_rpm']/ratio, 1)}rpm)",
            'qty': qty_val,
            'remark': '外购件',
        },
        {
            'name': '主动链轮 / 同步带轮' if ctype == 'roller' else '驱动联轴器/链轮组',
            'spec': f"Z={rec['driver_sprocket_teeth']} 齿 (匹配减速机出轴)",
            'qty': qty_val,
            'remark': '外购件',
        },
        {
            'name': '从动链轮 / 滚筒链轮',
            'spec': f"Z={rec['driven_sprocket_teeth']} 齿 (实算线速 {rec['actual_speed_m_min']:g} m/min)",
            'qty': qty_val,
            'remark': '外购件',
        },
    ]
    if rec.get('inverter_recommended'):
        rows.append({
            'name': f'变频器 ({pwr:g}kW)',
            'spec': f'适配 {pwr:g}kW 减速电机调速微调',
            'qty': qty_val,
            'remark': '外购件',
        })
    return rows
