# -*- coding: utf-8 -*-
"""链条 / 同步带 / 输送环形平皮带周长、节数反推中心距与张紧长圆孔计算器。"""

from __future__ import annotations

import math
from typing import Any

# GB/T 1243 / ISO 606 常用滚子链节距表 (mm)
ROLLER_CHAIN_SPECS: dict[str, dict[str, Any]] = {
    '06B': {'pitch_mm': 9.525, 'roller_d_mm': 6.35, 'inner_w_mm': 5.72, 'series': 'B系英制衍生'},
    '08A': {'pitch_mm': 12.700, 'roller_d_mm': 7.95, 'inner_w_mm': 7.85, 'series': 'A系(ANSI 40)'},
    '08B': {'pitch_mm': 12.700, 'roller_d_mm': 8.51, 'inner_w_mm': 7.75, 'series': 'B系常用输送'},
    '10A': {'pitch_mm': 15.875, 'roller_d_mm': 10.16, 'inner_w_mm': 9.40, 'series': 'A系(ANSI 50)'},
    '12A': {'pitch_mm': 19.050, 'roller_d_mm': 11.91, 'inner_w_mm': 12.57, 'series': 'A系(ANSI 60)'},
    '16A': {'pitch_mm': 25.400, 'roller_d_mm': 15.88, 'inner_w_mm': 15.75, 'series': 'A系重载(ANSI 80)'},
}

# 常用环形同步带标准节线长目录 (mm)
TIMING_BELT_SPECS: dict[str, dict[str, Any]] = {
    'HTD-3M': {
        'pitch_mm': 3.0,
        'standard_widths_mm': [9, 10, 15, 20],
        'stock_lengths_mm': [240, 270, 300, 330, 360, 390, 420, 450, 480, 510, 540, 570, 600, 630, 660, 720, 750, 810, 900, 1050, 1200],
    },
    'HTD-5M': {
        'pitch_mm': 5.0,
        'standard_widths_mm': [15, 20, 25, 30],
        'stock_lengths_mm': [350, 400, 450, 500, 550, 600, 650, 700, 750, 800, 850, 900, 950, 1000, 1050, 1100, 1200, 1300, 1400, 1500, 1600, 1800, 2000],
    },
    'HTD-8M': {
        'pitch_mm': 8.0,
        'standard_widths_mm': [20, 25, 30, 40, 50],
        'stock_lengths_mm': [480, 560, 640, 720, 800, 880, 960, 1040, 1120, 1200, 1280, 1360, 1440, 1600, 1760, 2000, 2400],
    },
    'T5': {
        'pitch_mm': 5.0,
        'standard_widths_mm': [10, 16, 20, 25],
        'stock_lengths_mm': [300, 350, 400, 450, 500, 550, 600, 650, 700, 750, 800, 850, 900, 1000, 1100, 1200, 1350, 1500],
    },
    'T10': {
        'pitch_mm': 10.0,
        'standard_widths_mm': [16, 20, 25, 32, 50],
        'stock_lengths_mm': [500, 560, 600, 660, 700, 780, 840, 900, 980, 1080, 1200, 1300, 1400, 1500, 1600, 1800, 2000],
    },
}


def _solve_center_distance_from_links(pitch_mm: float, z1: int, z2: int, links: float) -> float | None:
    """由节数 Lp、齿数 Z1/Z2 与节距 p 反解精确理论中心距 C (mm)。"""
    m_term = float(links) - 0.5 * (z1 + z2)
    if m_term <= 0:
        return None
    disc = m_term * m_term - (2.0 * ((z2 - z1) ** 2)) / (math.pi * math.pi)
    if disc < 0:
        return None
    x = 0.25 * (m_term + math.sqrt(disc))
    if x <= 0:
        return None
    return pitch_mm * x


def calculate_roller_chain_drive(
    chain_no: str = '08B',
    z1: int = 15,
    z2: int = 15,
    target_center_mm: float = 350.0,
    *,
    rows: int = 1,
    qty: int = 1,
    prefer_ceil_even: bool = False,
) -> dict[str, Any]:
    """计算滚子链偶数链节数、反推精确中心距、电机座/张紧座长圆孔行程与防漏买 BOM。"""
    key = str(chain_no or '08B').strip().upper()
    if key not in ROLLER_CHAIN_SPECS:
        raise ValueError(f"不支持的链号 {chain_no!r}，可选：{', '.join(ROLLER_CHAIN_SPECS)}")
    z1_i = int(z1)
    z2_i = int(z2)
    rows_i = max(1, min(3, int(rows)))
    qty_i = max(1, int(qty))
    c_target = float(target_center_mm)
    if z1_i < 7 or z2_i < 7:
        raise ValueError('链轮齿数不能小于 7 齿（建议输送常用 ≥13 齿）')
    if not math.isfinite(c_target) or c_target <= 0:
        raise ValueError('目标中心距必须大于 0 mm')

    spec = ROLLER_CHAIN_SPECS[key]
    p = float(spec['pitch_mm'])
    d1 = p / math.sin(math.pi / z1_i)
    d2 = p / math.sin(math.pi / z2_i)
    min_center = 0.52 * (d1 + d2) + p
    if c_target < min_center:
        raise ValueError(f'目标中心距 {c_target:g} mm 过小，两链轮分度圆将发生干涉（至少需 ≥ {min_center:.1f} mm）')

    lp_raw = (2.0 * c_target / p) + 0.5 * (z1_i + z2_i) + (((z2_i - z1_i) ** 2) * p) / (4.0 * math.pi * math.pi * c_target)
    even_floor = max(2 * int(math.floor(lp_raw / 2.0)), 2 * ((max(z1_i, z2_i) // 2) + 2))
    even_ceil = max(even_floor, 2 * int(math.ceil(lp_raw / 2.0)))

    candidates: list[tuple[int, float]] = []
    for cand in sorted({even_floor, even_ceil, even_ceil + 2}):
        c_val = _solve_center_distance_from_links(p, z1_i, z2_i, cand)
        if c_val is not None and c_val >= min_center * 0.96:
            candidates.append((cand, c_val))
    if not candidates:
        raise ValueError('无法在当前齿数与中心距下求得有效偶数链节，请增大中心距')

    if prefer_ceil_even:
        higher = [it for it in candidates if it[0] >= lp_raw - 1e-9]
        even_links, c_exact = higher[0] if higher else candidates[-1]
    else:
        even_links, c_exact = min(candidates, key=lambda it: (abs(it[1] - c_target), -it[0]))

    delta_c = c_exact - c_target
    wrap_deg_small = 180.0 - 2.0 * math.degrees(math.asin(min(0.999, abs(d2 - d1) / (2.0 * c_exact))))
    warnings: list[str] = []
    if min(z1_i, z2_i) < 13:
        warnings.append(f'小链轮齿数 {min(z1_i, z2_i)}T 偏少，多边形效应明显，建议输送线优先选用 15T/17T 奇数齿。')
    if wrap_deg_small < 120.0:
        warnings.append(f'小链轮包角仅 {wrap_deg_small:.1f}° (<120°)，建议增加压链轮/张紧轮或增大中心距。')
    if c_exact > 80.0 * p:
        warnings.append(f'中心距达 {c_exact / p:.1f} 倍节距 (>80p)，下垂度较大，必须增设超高分子聚乙烯托链条导轨。')
    if c_exact < 30.0 * p:
        warnings.append(f'中心距为 {c_exact / p:.1f} 倍节距 (<30p)，属于紧凑短中心距（推荐范围 30p~50p）。')

    slot_minus = round(max(5.0, 0.45 * p), 1)
    slot_plus = round(max(12.0, 1.1 * p + abs(delta_c)), 1)
    row_tag = f'-{rows_i}'
    chain_code = f'{key}{row_tag}'

    bom_rows: list[dict[str, Any]] = [
        {
            'name': '精密滚子链条',
            'spec': f'{chain_code}×{even_links}节 (长{even_links * p:.1f}mm，含全目连接链节)',
            'qty': qty_i,
            'remark': '外购件',
        },
    ]
    if z1_i == z2_i:
        bom_rows.append({
            'name': f'{chain_code} 成品链轮',
            'spec': f'{chain_code}-{z1_i}T (分度圆Φ{d1:.2f}mm，齿面高频淬火)',
            'qty': 2 * qty_i,
            'remark': '外购件',
        })
    else:
        bom_rows.append({
            'name': f'{chain_code} 主动链轮',
            'spec': f'{chain_code}-{z1_i}T (分度圆Φ{d1:.2f}mm，齿面高频淬火)',
            'qty': qty_i,
            'remark': '外购件',
        })
        bom_rows.append({
            'name': f'{chain_code} 从动链轮',
            'spec': f'{chain_code}-{z2_i}T (分度圆Φ{d2:.2f}mm，齿面高频淬火)',
            'qty': qty_i,
            'remark': '外购件',
        })

    return {
        'mode': 'roller_chain',
        'chain_no': key,
        'rows': rows_i,
        'pitch_mm': p,
        'z1': z1_i,
        'z2': z2_i,
        'speed_ratio': round(z2_i / z1_i, 4),
        'sprocket_d1_mm': round(d1, 2),
        'sprocket_d2_mm': round(d2, 2),
        'target_center_mm': round(c_target, 2),
        'theoretical_links': round(lp_raw, 3),
        'even_links': int(even_links),
        'uses_offset_link': False,
        'chain_length_mm': round(even_links * p, 2),
        'exact_center_mm': round(c_exact, 2),
        'center_delta_mm': round(delta_c, 2),
        'small_sprocket_wrap_deg': round(wrap_deg_small, 1),
        'recommended_slot_range_mm': [-slot_minus, slot_plus],
        'slot_callout': f'安装孔开腰型槽：以 C={c_exact:.1f}mm 为基准，向内留 -{slot_minus:g}mm 挂链余量，向外留 +{slot_plus:g}mm 张紧行程',
        'warnings': warnings,
        'bom_rows': bom_rows,
        'estimation_only': True,
        'production_approved': False,
    }


def calculate_timing_belt_drive(
    profile: str = 'HTD-5M',
    z1: int = 20,
    z2: int = 40,
    target_center_mm: float = 250.0,
    *,
    belt_width_mm: float = 15.0,
    qty: int = 1,
) -> dict[str, Any]:
    """匹配标准环形同步带规格长度、反推精确中心距、啮合齿数与张紧槽行程。"""
    prof = str(profile or 'HTD-5M').strip().upper().replace(' ', '-')
    if prof in {'3M', '5M', '8M'}:
        prof = f'HTD-{prof}'
    if prof not in TIMING_BELT_SPECS:
        raise ValueError(f"不支持的同步带齿形 {profile!r}，可选：{', '.join(TIMING_BELT_SPECS)}")
    z1_i = int(z1)
    z2_i = int(z2)
    w_mm = float(belt_width_mm)
    c_target = float(target_center_mm)
    qty_i = max(1, int(qty))
    if z1_i < 12 or z2_i < 12:
        raise ValueError('同步带轮齿数建议不小于 12 齿')
    if c_target <= 0 or w_mm <= 0:
        raise ValueError('目标中心距与带宽必须大于 0 mm')

    spec = TIMING_BELT_SPECS[prof]
    p = float(spec['pitch_mm'])
    d1 = z1_i * p / math.pi
    d2 = z2_i * p / math.pi
    min_center = 0.55 * (d1 + d2) + 8.0
    if c_target < min_center:
        raise ValueError(f'目标中心距 {c_target:g} mm 过小，带轮外径干涉（至少需 ≥ {min_center:.1f} mm）')

    lp_target_mm = 2.0 * c_target + 0.5 * math.pi * (d1 + d2) + ((d2 - d1) ** 2) / (4.0 * c_target)
    valid_stock: list[tuple[int, float]] = []
    for stock_len in spec['stock_lengths_mm']:
        teeth = int(round(stock_len / p))
        c_val = _solve_center_distance_from_links(p, z1_i, z2_i, teeth)
        if c_val is not None and c_val >= min_center * 0.95:
            valid_stock.append((int(stock_len), c_val))
    if not valid_stock:
        raise ValueError(f'在 {prof} 标准带长库中未找到适配中心距 {c_target:g} mm 的规格，请调整中心距或改用开口带')

    best_len_mm, c_exact = min(valid_stock, key=lambda it: abs(it[1] - c_target))
    belt_teeth = int(round(best_len_mm / p))
    delta_c = c_exact - c_target
    wrap_rad = math.pi - 2.0 * math.asin(min(0.999, abs(d2 - d1) / (2.0 * c_exact)))
    teeth_in_mesh = math.floor((min(z1_i, z2_i) * wrap_rad) / (2.0 * math.pi) + 1e-6)

    warnings: list[str] = []
    if teeth_in_mesh < 6:
        warnings.append(f'小带轮同时啮合齿数仅 {teeth_in_mesh} 齿 (<6齿)，易跳齿，需加背压张紧轮或增大带轮齿数。')
    if abs(delta_c) > 25.0:
        warnings.append(f'最近标准带长 {best_len_mm}mm 对应精确中心距 {c_exact:.1f}mm，与目标相差 {delta_c:+.1f}mm，请直接按精确中心距建模或增加张紧轮。')

    slot_minus = 6.0
    slot_plus = round(max(10.0, abs(delta_c) + 8.0), 1)
    code_prefix = prof.replace('-', ' ')
    belt_code = f'{code_prefix}-{best_len_mm}-{w_mm:g}'

    bom_rows: list[dict[str, Any]] = [
        {
            'name': '环形橡胶/PU同步带',
            'spec': f'{belt_code} ({belt_teeth}齿，节线长{best_len_mm}mm，宽{w_mm:g}mm)',
            'qty': qty_i,
            'remark': '外购件',
        },
    ]
    if z1_i == z2_i:
        bom_rows.append({
            'name': f'{code_prefix} 同步带轮',
            'spec': f'AF/BF型 {z1_i}T-带宽{w_mm:g} (节圆Φ{d1:.2f}mm，双挡边)',
            'qty': 2 * qty_i,
            'remark': '外购件',
        })
    else:
        bom_rows.append({
            'name': f'{code_prefix} 主动同步带轮',
            'spec': f'BF型 {z1_i}T-带宽{w_mm:g} (节圆Φ{d1:.2f}mm，双挡边)',
            'qty': qty_i,
            'remark': '外购件',
        })
        bom_rows.append({
            'name': f'{code_prefix} 从动同步带轮',
            'spec': f'BF型 {z2_i}T-带宽{w_mm:g} (节圆Φ{d2:.2f}mm，双挡边)',
            'qty': qty_i,
            'remark': '外购件',
        })

    return {
        'mode': 'timing_belt',
        'profile': prof,
        'pitch_mm': p,
        'z1': z1_i,
        'z2': z2_i,
        'speed_ratio': round(z2_i / z1_i, 4),
        'pulley_d1_mm': round(d1, 2),
        'pulley_d2_mm': round(d2, 2),
        'belt_width_mm': w_mm,
        'target_center_mm': round(c_target, 2),
        'theoretical_pitch_length_mm': round(lp_target_mm, 1),
        'selected_pitch_length_mm': best_len_mm,
        'belt_teeth': belt_teeth,
        'belt_code': belt_code,
        'exact_center_mm': round(c_exact, 2),
        'center_delta_mm': round(delta_c, 2),
        'teeth_in_mesh': int(teeth_in_mesh),
        'recommended_slot_range_mm': [-slot_minus, slot_plus],
        'slot_callout': f'建议电机座按 C={c_exact:.1f}mm 布置，长圆槽预留 -{slot_minus:g}mm（套带松开）/ +{slot_plus:g}mm（张紧调节）',
        'warnings': warnings,
        'bom_rows': bom_rows,
        'estimation_only': True,
        'production_approved': False,
    }


def _flat_belt_inner_circumference(r1: float, r2: float, center_mm: float) -> float:
    dr = abs(r1 - r2)
    if center_mm <= dr:
        raise ValueError('主动/改向滚筒中心距必须大于半径差')
    alpha = math.asin(dr / center_mm)
    return 2.0 * math.sqrt(center_mm * center_mm - dr * dr) + math.pi * (r1 + r2) + 2.0 * dr * alpha


def calculate_flat_conveyor_belt(
    d_drive_mm: float = 113.0,
    d_tail_mm: float = 89.0,
    center_distance_mm: float = 2000.0,
    belt_width_mm: float = 600.0,
    *,
    thickness_mm: float = 2.0,
    takeup_stroke_mm: float = 40.0,
    material: str = '绿色PVC',
    snub_extra_length_mm: float = 0.0,
    qty: int = 1,
) -> dict[str, Any]:
    """计算平面输送机环形 PVC/PU 皮带采购内周长、节线周长与丝杆张紧行程校核。"""
    d1 = float(d_drive_mm)
    d2 = float(d_tail_mm)
    c_nom = float(center_distance_mm)
    width = float(belt_width_mm)
    thk = float(thickness_mm)
    stroke = float(takeup_stroke_mm)
    extra = max(0.0, float(snub_extra_length_mm))
    qty_i = max(1, int(qty))
    if d1 <= 20 or d2 <= 20 or c_nom <= 0.6 * (d1 + d2) or width <= 20 or thk <= 0 or stroke < 0:
        raise ValueError('滚筒直径、机架中心距、皮带宽度及板厚参数不合法')

    r1 = 0.5 * d1
    r2 = 0.5 * d2
    nominal_inner = _flat_belt_inner_circumference(r1, r2, c_nom) + extra
    # 安装基准位设在张紧行程前 25% 处：既留出退回套带空间，又保留 75% 正向拉紧行程
    install_offset = min(0.25 * stroke, 15.0)
    c_install = max(0.55 * (d1 + d2) + 10.0, c_nom - install_offset)
    order_inner_raw = _flat_belt_inner_circumference(r1, r2, c_install) + extra
    # 工业热硫化环形皮带常规圆整到 5mm
    order_inner_mm = int(round(order_inner_raw / 5.0) * 5)
    order_pitch_mm = round(order_inner_mm + math.pi * thk, 1)

    # PVC/PU 聚酯帆布带预张紧伸长率约 0.4%~0.8%，后期老化伸长约 1.0%~1.2%，需单边行程 >= 0.006 * 周长
    required_min_stroke = round(max(25.0, 0.006 * order_inner_mm + install_offset), 1)
    effective_tension_travel = max(0.0, stroke - install_offset)

    warnings: list[str] = []
    if stroke < required_min_stroke:
        warnings.append(
            f'当前张紧滑块单边行程 {stroke:g} mm 偏短，皮带长 {order_inner_mm} mm 预紧与后期伸长建议行程 ≥ {required_min_stroke:g} mm（或加底部下压张紧辊）。'
        )
    if min(d1, d2) < 25.0 * thk:
        warnings.append(
            f'最小滚筒直径 Φ{min(d1, d2):g} mm 偏小（带厚 {thk:g} mm 建议最小滚筒 ≥ Φ{25.0 * thk:g} mm），易引起热接驳口分层。'
        )

    mat_clean = str(material or '绿色PVC').strip() or '绿色PVC'
    spec_str = f'宽B{width:g}×内周长L{order_inner_mm}×厚{thk:g}mm ({mat_clean}无端热硫化环形带)'
    bom_rows = [
        {
            'name': f'{mat_clean}环形输送皮带',
            'spec': spec_str,
            'qty': qty_i,
            'remark': '外购件',
        }
    ]

    return {
        'mode': 'flat_belt',
        'd_drive_mm': d1,
        'd_tail_mm': d2,
        'nominal_center_mm': c_nom,
        'install_center_mm': round(c_install, 1),
        'belt_width_mm': width,
        'thickness_mm': thk,
        'material': mat_clean,
        'nominal_inner_length_mm': round(nominal_inner, 1),
        'order_inner_length_mm': order_inner_mm,
        'order_pitch_length_mm': order_pitch_mm,
        'takeup_stroke_mm': stroke,
        'effective_tension_travel_mm': round(effective_tension_travel, 1),
        'recommended_min_stroke_mm': required_min_stroke,
        'stroke_sufficient': stroke >= required_min_stroke,
        'ordering_callout': spec_str,
        'warnings': warnings,
        'bom_rows': bom_rows,
        'estimation_only': True,
        'production_approved': False,
    }


def calculate_belt_chain_drive(mode: str = 'roller_chain', **kwargs: Any) -> dict[str, Any]:
    """统一入口：支持 roller_chain / timing_belt / flat_belt 三种传动周长与节数校核。"""
    m = str(mode or 'roller_chain').strip().lower()
    if m in {'roller_chain', 'chain'}:
        return calculate_roller_chain_drive(
            chain_no=str(kwargs.get('chain_no', '08B')),
            z1=int(kwargs.get('z1', 15)),
            z2=int(kwargs.get('z2', 15)),
            target_center_mm=float(kwargs.get('target_center_mm', 350.0)),
            rows=int(kwargs.get('rows', 1)),
            qty=int(kwargs.get('qty', 1)),
            prefer_ceil_even=bool(kwargs.get('prefer_ceil_even', False)),
        )
    if m in {'timing_belt', 'synchronous_belt', 'htd'}:
        return calculate_timing_belt_drive(
            profile=str(kwargs.get('profile', 'HTD-5M')),
            z1=int(kwargs.get('z1', 20)),
            z2=int(kwargs.get('z2', 40)),
            target_center_mm=float(kwargs.get('target_center_mm', 250.0)),
            belt_width_mm=float(kwargs.get('belt_width_mm', 15.0)),
            qty=int(kwargs.get('qty', 1)),
        )
    if m in {'flat_belt', 'conveyor_belt', 'pvc_belt'}:
        return calculate_flat_conveyor_belt(
            d_drive_mm=float(kwargs.get('d_drive_mm', 113.0)),
            d_tail_mm=float(kwargs.get('d_tail_mm', 89.0)),
            center_distance_mm=float(kwargs.get('center_distance_mm', 2000.0)),
            belt_width_mm=float(kwargs.get('belt_width_mm', 600.0)),
            thickness_mm=float(kwargs.get('thickness_mm', 2.0)),
            takeup_stroke_mm=float(kwargs.get('takeup_stroke_mm', 40.0)),
            material=str(kwargs.get('material', '绿色PVC')),
            snub_extra_length_mm=float(kwargs.get('snub_extra_length_mm', 0.0)),
            qty=int(kwargs.get('qty', 1)),
        )
    raise ValueError(f'未知传动计算模式：{mode!r}（支持 roller_chain / timing_belt / flat_belt）')
