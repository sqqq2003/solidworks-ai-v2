# -*- coding: utf-8 -*-
"""气动回路耗气量校核（ANR）与气管/调速阀/磁性开关/浮动接头/阀岛防漏买配套汇总器。"""

from __future__ import annotations

import math
from typing import Any

# 标准气缸缸径对应的常见活塞杆径、气口螺纹与活塞杆端螺纹
CYLINDER_BORE_TABLE: list[tuple[int, float, str, str, str, str]] = [
    # (max_bore_mm, rod_d_mm, port_thread, branch_tube, speed_valve, rod_thread)
    (10, 4.0, 'M5', 'Φ4×2.5', 'ASL4-M5', 'M4×0.7'),
    (16, 6.0, 'M5', 'Φ4×2.5', 'ASL4-M5', 'M6×1.0'),
    (20, 8.0, 'G1/8(01)', 'Φ6×4', 'ASL6-01', 'M8×1.25'),
    (25, 10.0, 'G1/8(01)', 'Φ6×4', 'ASL6-01', 'M10×1.25'),
    (32, 12.0, 'G1/8(01)', 'Φ6×4', 'ASL6-01', 'M10×1.25'),
    (40, 16.0, 'G1/4(02)', 'Φ8×5', 'ASL8-02', 'M12×1.25'),
    (50, 20.0, 'G1/4(02)', 'Φ8×5', 'ASL8-02', 'M16×1.5'),
    (63, 20.0, 'G3/8(03)', 'Φ8×5', 'ASL8-03', 'M16×1.5'),
    (80, 25.0, 'G3/8(03)', 'Φ10×6.5', 'ASL10-03', 'M20×1.5'),
    (100, 30.0, 'G1/2(04)', 'Φ10×6.5', 'ASL10-04', 'M20×1.5'),
    (200, 32.0, 'G1/2(04)', 'Φ12×8', 'ASL12-04', 'M24×2.0'),
]


def _match_bore_hardware(bore_mm: float) -> tuple[float, str, str, str, str]:
    for max_b, rod_d, port, tube, valve, r_thd in CYLINDER_BORE_TABLE:
        if bore_mm <= max_b + 1e-6:
            return rod_d, port, tube, valve, r_thd
    _, rod_d, port, tube, valve, r_thd = CYLINDER_BORE_TABLE[-1]
    return rod_d, port, tube, valve, r_thd


def rollup_pneumatic_kit(
    cylinders: list[dict[str, Any]],
    *,
    supply_pressure_mpa: float = 0.5,
    tubing_meters_per_cyl: float = 3.5,
    spare_fitting_ratio: float = 0.10,
    sets_qty: int = 1,
) -> dict[str, Any]:
    """核算多工位气缸平均/峰值耗气量 (L/min ANR)，并自动生成调速接头、磁开、浮动接头、阀岛、二联件与PU管防漏买清单。"""
    if not isinstance(cylinders, list) or not cylinders:
        raise ValueError('请至少录入 1 组气缸参数')
    p_mpa = float(supply_pressure_mpa)
    if not math.isfinite(p_mpa) or p_mpa <= 0.05 or p_mpa > 1.2:
        raise ValueError('工作气压 supply_pressure_mpa 应在 0.1 ~ 1.0 MPa 范围内')
    tube_per_cyl = max(0.5, float(tubing_meters_per_cyl))
    spare_ratio = max(0.0, min(0.5, float(spare_fitting_ratio)))
    sets_i = max(1, int(sets_qty))

    pressure_ratio = (p_mpa + 0.1013) / 0.1013
    dead_volume_factor = 1.15

    station_rows: list[dict[str, Any]] = []
    speed_valve_counts: dict[str, int] = {}
    branch_tube_meters: dict[str, float] = {}
    floating_joint_counts: dict[str, int] = {}
    total_cylinders_single_machine = 0
    total_sensors_single_machine = 0
    avg_air_single_l_min = 0.0
    station_peaks: list[float] = []

    for idx, raw in enumerate(cylinders, start=1):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or f'工位{idx}气缸').strip()
        bore = float(raw.get('bore_mm', 32.0))
        stroke = float(raw.get('stroke_mm', 100.0))
        cpm = float(raw.get('cycles_per_min', 10.0))
        qty = max(1, int(raw.get('qty', 1)))
        kind = str(raw.get('kind') or 'standard').strip().lower()
        sensors_per = max(0, int(raw.get('sensors_per_cyl', 2)))
        default_fj = kind in {'standard', 'compact'}
        use_fj = bool(raw.get('use_floating_joint', default_fj))

        if bore <= 4 or stroke <= 0 or cpm < 0:
            raise ValueError(f'{name} 缸径/行程/节拍参数无效')

        rod_d, port_thd, br_tube, spd_valve, rod_thd = _match_bore_hardware(bore)
        area_ext_mm2 = 0.25 * math.pi * bore * bore
        area_ret_mm2 = area_ext_mm2 if kind == 'rodless' else 0.25 * math.pi * max(0.0, bore * bore - rod_d * rod_d)

        cycle_air_anr_l = dead_volume_factor * ((area_ext_mm2 + area_ret_mm2) * stroke / 1_000_000.0) * pressure_ratio
        avg_station_l_min = qty * cpm * cycle_air_anr_l

        # 峰值瞬时流量：按典型活塞平均速度 300 mm/s 估算单行程充气时间（不少于 0.18s）
        stroke_time_s = max(0.18, stroke / 300.0)
        single_ext_air_l = dead_volume_factor * (area_ext_mm2 * stroke / 1_000_000.0) * pressure_ratio
        peak_station_l_min = qty * (single_ext_air_l / (stroke_time_s / 60.0))

        # 理论推力/拉力（负载率建议 <= 50%~70%）
        push_force_n = area_ext_mm2 * p_mpa
        pull_force_n = area_ret_mm2 * p_mpa

        total_cylinders_single_machine += qty
        total_sensors_single_machine += qty * sensors_per
        avg_air_single_l_min += avg_station_l_min
        station_peaks.append(peak_station_l_min)

        speed_valve_counts[spd_valve] = speed_valve_counts.get(spd_valve, 0) + 2 * qty
        branch_tube_meters[br_tube] = branch_tube_meters.get(br_tube, 0.0) + qty * 2.0 * tube_per_cyl
        if use_fj:
            floating_joint_counts[rod_thd] = floating_joint_counts.get(rod_thd, 0) + qty

        station_rows.append({
            'index': idx,
            'name': name,
            'kind': kind,
            'bore_mm': bore,
            'stroke_mm': stroke,
            'cycles_per_min': cpm,
            'qty': qty,
            'port_thread': port_thd,
            'branch_tube': br_tube,
            'speed_controller': spd_valve,
            'theoretical_push_n': round(push_force_n, 1),
            'safe_load_70pct_n': round(0.7 * push_force_n, 1),
            'theoretical_pull_n': round(pull_force_n, 1),
            'cycle_air_l_anr': round(cycle_air_anr_l, 3),
            'avg_air_l_min_anr': round(avg_station_l_min, 2),
            'peak_air_l_min_anr': round(peak_station_l_min, 1),
            'sensors_qty': qty * sensors_per,
            'floating_joint_thread': rod_thd if use_fj else '',
        })

    if not station_rows:
        raise ValueError('未解析到有效气缸条目')

    # 同时动作峰值系数：1~2 组按全并发，多工位按最大两组 + 其余 35% 并发包络
    station_peaks_sorted = sorted(station_peaks, reverse=True)
    if len(station_peaks_sorted) <= 2:
        peak_air_single_l_min = sum(station_peaks_sorted)
    else:
        peak_air_single_l_min = sum(station_peaks_sorted[:2]) + 0.35 * sum(station_peaks_sorted[2:])

    design_flow_l_min = max(avg_air_single_l_min * 1.5, peak_air_single_l_min)
    if design_flow_l_min <= 180.0:
        main_tube = 'Φ8×5'
        frl_spec = 'AC2010-02 (G1/4 过滤减压二联件+压力表+手动残压泄放阀HSV-08)'
    elif design_flow_l_min <= 520.0:
        main_tube = 'Φ10×6.5'
        frl_spec = 'AC3010-03 (G3/8 过滤减压二联件+压力表+手动残压泄放阀HSV-10)'
    else:
        main_tube = 'Φ12×8'
        frl_spec = 'AC4010-04 (G1/2 过滤减压二联件+压力表+手动残压泄放阀HSV-15)'

    active_valve_stations = len(station_rows)
    spare_valve_stations = 1 if active_valve_stations >= 3 else 0
    manifold_total_stations = active_valve_stations + spare_valve_stations
    main_trunk_m = math.ceil(max(5.0, 2.0 * active_valve_stations) * sets_i)

    bom_rows: list[dict[str, Any]] = [
        {
            'name': '气源处理二联件组件',
            'spec': frl_spec,
            'qty': sets_i,
            'remark': '外购件',
        },
        {
            'name': '汇流板电磁阀岛总成',
            'spec': (
                f'4V210-08 DC24V×{active_valve_stations}位电磁阀 + {manifold_total_stations}位汇流底座'
                + ('（含1位盲板备用+快插+铜消声器）' if spare_valve_stations else '（含快插接头+排气消声器）')
            ),
            'qty': sets_i,
            'remark': '外购件',
        },
    ]

    for spd_model, cnt in sorted(speed_valve_counts.items()):
        order_cnt = math.ceil(cnt * sets_i * (1.0 + spare_ratio))
        bom_rows.append({
            'name': '气缸排气节流调速阀',
            'spec': f'{spd_model} 弯头快插节流阀（含 {int(round(spare_ratio * 100))}% 备品）',
            'qty': order_cnt,
            'remark': '外购件',
        })

    if total_sensors_single_machine > 0:
        sensor_order_cnt = math.ceil(total_sensors_single_machine * sets_i * (1.0 + 0.05))
        bom_rows.append({
            'name': '气缸磁性开关（含安装卡扣/抱箍）',
            'spec': 'DC24V 两线/三线常开磁开（线长2m，配各缸径固定夹具）',
            'qty': sensor_order_cnt,
            'remark': '外购件',
        })

    for fj_thd, cnt in sorted(floating_joint_counts.items()):
        bom_rows.append({
            'name': '气缸活塞杆浮动接头',
            'spec': f'F-{fj_thd} 万向防偏载浮动接头',
            'qty': cnt * sets_i,
            'remark': '外购件',
        })

    bom_rows.append({
        'name': '主路聚氨酯PU气管',
        'spec': f'{main_tube} 蓝色高压PU管（气源至阀岛主干路）',
        'qty': main_trunk_m,
        'remark': '外购件',
    })
    for tube_spec, m_val in sorted(branch_tube_meters.items()):
        m_order = int(math.ceil(m_val * sets_i * 1.15 / 5.0) * 5)
        bom_rows.append({
            'name': '支路聚氨酯PU气管',
            'spec': f'{tube_spec} 透明/橙色PU管（含15%布线裁剪余量，单位：米）',
            'qty': m_order,
            'remark': '外购件',
        })

    tee_qty = max(2, math.ceil(total_cylinders_single_machine * sets_i * 0.6) + 2)
    bom_rows.append({
        'name': '气动Y型三通/变径快插及堵头包',
        'spec': f'适配主路{main_tube}与支路分气快插三通 PY/PEG 辅料包',
        'qty': tee_qty,
        'remark': '外购件',
    })

    warnings: list[str] = []
    if avg_air_single_l_min > 350.0:
        warnings.append(
            f'单机平均耗气量达 {avg_air_single_l_min:.1f} L/min (ANR)，现场需确认客户车间空压机支路供气余量（约需 ≥{avg_air_single_l_min / 115.0:.1f} kW 空压机出力）。'
        )
    if any(r['kind'] in {'standard', 'compact'} and not r['floating_joint_thread'] for r in station_rows):
        warnings.append('存在未配浮动接头的单杆连接气缸，若外接直线导轨刚性连接，极易别劲拉伤密封圈，请核实同轴度或加装浮动接头！')

    return {
        'supply_pressure_mpa': p_mpa,
        'sets_qty': sets_i,
        'stations': station_rows,
        'summary': {
            'station_count': len(station_rows),
            'total_cylinders_per_machine': total_cylinders_single_machine,
            'total_sensors_per_machine': total_sensors_single_machine,
            'avg_air_l_min_anr': round(avg_air_single_l_min, 2),
            'peak_air_l_min_anr': round(peak_air_single_l_min, 1),
            'recommended_main_tube': main_tube,
            'recommended_frl': frl_spec,
            'valve_manifold_stations': manifold_total_stations,
            'spare_valve_stations': spare_valve_stations,
        },
        'warnings': warnings,
        'bom_rows': bom_rows,
        'estimation_only': True,
        'production_approved': False,
    }
