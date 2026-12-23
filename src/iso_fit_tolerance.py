# -*- coding: utf-8 -*-
"""GB/T 1800.2 / ISO 286 极限与配合公差查表与工况推荐（支持 Φ1~500 mm 轴/孔上下偏差与图面标注生成）。"""

from __future__ import annotations

import math
import re
from typing import Any

# (D_low_exclusive, D_high_inclusive] in mm; NOTE: 1mm exact included via lower check 1 <= d <= 3
_BRACKETS: tuple[tuple[float, float], ...] = (
    (1.0, 3.0), (3.0, 6.0), (6.0, 10.0), (10.0, 18.0), (18.0, 30.0),
    (30.0, 50.0), (50.0, 80.0), (80.0, 120.0), (120.0, 180.0),
    (180.0, 250.0), (250.0, 315.0), (315.0, 400.0), (400.0, 500.0),
)

_IT_UM: dict[int, tuple[int, ...]] = {
    5:  (4,  5,  6,  8,  9,  11, 13, 15, 18, 20, 23, 25, 27),
    6:  (6,  8,  9,  11, 13, 16, 19, 22, 25, 29, 32, 36, 40),
    7:  (10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63),
    8:  (14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97),
    9:  (25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155),
    10: (40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250),
    11: (60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400),
}

# Shaft fundamental upper deviation es (<= 0, um) for d..h
_SHAFT_ES_UM: dict[str, tuple[int, ...]] = {
    'd': (-20, -30, -40, -50, -65, -80, -100, -120, -145, -170, -190, -210, -230),
    'e': (-14, -20, -25, -32, -40, -50, -60,  -72,  -85, -100, -110, -125, -135),
    'f': (-6,  -10, -13, -16, -20, -25, -30,  -36,  -43,  -50,  -56,  -62,  -68),
    'g': (-2,  -4,  -5,  -6,  -7,  -9,  -10,  -12,  -14,  -15,  -17,  -18,  -20),
    'h': (0,    0,   0,   0,   0,   0,   0,    0,    0,    0,    0,    0,    0),
}

# Shaft fundamental lower deviation ei (>= 0 except j6, um) for j6, k(<=IT7), m, n, p
_SHAFT_EI_UM: dict[str, tuple[int, ...]] = {
    'j6': (-2, -2, -2, -3, -4, -5, -7, -9, -11, -13, -16, -18, -20),
    'k':  (0,   1,  1,  1,  2,  2,  2,  3,   3,   4,   4,   4,   5),
    'm':  (2,   4,  6,  7,  8,  9, 11, 13,  15,  17,  20,  21,  23),
    'n':  (4,   8, 10, 12, 15, 17, 20, 23,  27,  31,  34,  37,  40),
    'p':  (6,  12, 15, 18, 22, 26, 32, 37,  43,  50,  56,  62,  68),
}

# Sub-step table for shaft r (um) because >50mm splits into finer ISO 286-2 brackets
_SHAFT_R_EI_SUB: tuple[tuple[float, int], ...] = (
    (3.0, 10), (6.0, 15), (10.0, 19), (18.0, 23), (30.0, 28), (50.0, 34),
    (65.0, 41), (80.0, 43), (100.0, 51), (120.0, 54), (140.0, 63),
    (160.0, 65), (180.0, 68), (200.0, 77), (225.0, 80), (250.0, 84),
    (280.0, 94), (315.0, 98), (355.0, 108), (400.0, 114), (450.0, 126), (500.0, 132),
)

# Hole J ES (um) by bracket for grades 6, 7, 8
_HOLE_J_ES_UM: dict[int, tuple[int, ...]] = {
    6: (2, 5, 5, 6, 8, 10, 13, 16, 18, 22, 25, 29, 33),
    7: (4, 6, 8, 10, 12, 14, 18, 22, 26, 30, 36, 39, 43),
    8: (6, 10, 12, 15, 20, 24, 28, 34, 41, 47, 55, 60, 66),
}

APPLICATION_FIT_PRESETS: dict[str, dict[str, str]] = {
    'bearing_inner_shaft': {
        'label': '滚动轴承内圈 × 滚筒轴 / 传动轴（紧过渡/微过盈防跑圈）',
        'hole': 'H7',
        'shaft': 'k6',
        'reason': '载荷稳中轻时首选 k6（中等过盈可改 m6），防止内圈与轴相对滑动磨伤轴颈。',
    },
    'bearing_outer_housing': {
        'label': '轴承座孔 × 轴承外圈（定心可拆装间隙/过渡）',
        'hole': 'J7',
        'shaft': 'h6',
        'reason': 'J7 兼顾同轴度与轴向游隙调节/拆装便利（高转速可选 H7）。',
    },
    'pulley_keyed_shaft': {
        'label': '同步带轮 / 链轮孔 × 电机/传动轴（平键传递扭矩）',
        'hole': 'H7',
        'shaft': 'k6',
        'reason': 'H7/k6 或 H7/js6 避免交变冲击导致键槽松动，拆装拉马可卸。',
    },
    'guide_bushing_sliding': {
        'label': '直线导柱 / 导向套 / 滚轮销轴（精密滑动间隙）',
        'hole': 'H7',
        'shaft': 'g6',
        'reason': '基孔制最常用的精密滑动间隙配合，油膜均匀且无明显晃动。',
    },
    'dowel_pin_locate': {
        'label': '定位销孔 / 高精定位装配（过渡/压入定位）',
        'hole': 'H7',
        'shaft': 'm6',
        'reason': '需轻度压入保持拆装定位不松动；更松定位可改 js6 或 n6 固定端。',
    },
    'light_clearance_roller': {
        'label': '普通旋转销轴 / 输送护栏调节杆（一般转动间隙）',
        'hole': 'H8',
        'shaft': 'f7',
        'reason': '加工经济性高，适合长跨距多点支承，防止热胀或机架焊后微变形卡滞。',
    },
}


def _bracket_index(nominal_mm: float) -> int:
    d = float(nominal_mm)
    if not math.isfinite(d) or d < 1.0 or d > 500.0:
        raise ValueError(f'公称尺寸必须在 [1, 500] mm 范围内，当前为 {nominal_mm}')
    for idx, (lo, hi) in enumerate(_BRACKETS):
        if idx == 0 and d <= hi:
            return 0
        if lo < d <= hi:
            return idx
    raise ValueError(f'公称尺寸超出范围：{nominal_mm}')


def lookup_zone_deviations(nominal_mm: float, zone: str) -> dict[str, Any]:
    """查询单孔或单轴公差带 (如 H7、g6、JS7、k6) 的上下偏差 (um / mm) 与极限尺寸。"""
    raw = str(zone or '').strip()
    m = re.fullmatch(r'([A-Za-z]{1,2})(\d{1,2})', raw)
    if not m:
        raise ValueError(f'公差带格式无效：{zone!r}（示例：H7、g6、k6、JS7）')
    letter = m.group(1)
    grade = int(m.group(2))
    if grade not in _IT_UM:
        raise ValueError(f'暂支持精度等级 IT5~IT11，当前为 IT{grade}')

    idx = _bracket_index(nominal_mm)
    d_nom = float(nominal_mm)
    it_um = _IT_UM[grade][idx]
    is_hole = letter.isupper()

    if is_hole:
        if letter == 'H':
            lower_um = 0.0
            upper_um = float(it_um)
        elif letter == 'JS':
            half = math.floor(it_um / 2.0) if (it_um % 2 != 0 and grade >= 7) else (it_um / 2.0)
            upper_um = float(half)
            lower_um = -float(half)
        elif letter in {'F', 'G'}:
            lower_um = float(-_SHAFT_ES_UM[letter.lower()][idx])
            upper_um = lower_um + it_um
        elif letter == 'J':
            if grade not in _HOLE_J_ES_UM:
                raise ValueError('孔公差带 J 暂支持 J6 / J7 / J8')
            upper_um = float(_HOLE_J_ES_UM[grade][idx])
            lower_um = upper_um - it_um
        elif letter in {'K', 'M', 'N', 'P'}:
            ei_shaft = _SHAFT_EI_UM[letter.lower()][idx]
            if grade <= 8:
                delta = 0.0 if (letter == 'K' and idx == 0) else float(it_um - _IT_UM.get(grade - 1, _IT_UM[5])[idx])
                upper_um = float(-ei_shaft) + delta
            else:
                upper_um = float(-ei_shaft)
            lower_um = upper_um - it_um
        else:
            raise ValueError(f'暂不支持孔公差带 {letter}（支持 H, G, F, JS, J, K, M, N, P）')
    else:
        if letter in _SHAFT_ES_UM:
            upper_um = float(_SHAFT_ES_UM[letter][idx])
            lower_um = upper_um - it_um
        elif letter == 'js':
            half = math.floor(it_um / 2.0) if (it_um % 2 != 0 and grade >= 7) else (it_um / 2.0)
            upper_um = float(half)
            lower_um = -float(half)
        elif letter == 'j':
            if grade != 6:
                raise ValueError('轴公差带 j 暂支持 j6（其余等级请改用 js）')
            lower_um = float(_SHAFT_EI_UM['j6'][idx])
            upper_um = lower_um + it_um
        elif letter == 'k':
            lower_um = 0.0 if grade >= 8 else float(_SHAFT_EI_UM['k'][idx])
            upper_um = lower_um + it_um
        elif letter in {'m', 'n', 'p'}:
            lower_um = float(_SHAFT_EI_UM[letter][idx])
            upper_um = lower_um + it_um
        elif letter == 'r':
            ei_r = next(val for hi, val in _SHAFT_R_EI_SUB if d_nom <= hi)
            lower_um = float(ei_r)
            upper_um = lower_um + it_um
        else:
            raise ValueError(f'暂不支持轴公差带 {letter}（支持 d, e, f, g, h, js, j6, k, m, n, p, r）')

    upper_mm = round(upper_um / 1000.0, 4)
    lower_mm = round(lower_um / 1000.0, 4)
    return {
        'nominal_mm': d_nom,
        'zone': f'{letter}{grade}',
        'is_hole': is_hole,
        'it_grade': grade,
        'it_um': it_um,
        'upper_um': upper_um,
        'lower_um': lower_um,
        'upper_mm': upper_mm,
        'lower_mm': lower_mm,
        'min_size_mm': round(d_nom + lower_mm, 4),
        'max_size_mm': round(d_nom + upper_mm, 4),
    }


def _fmt_mm_dev(val_mm: float) -> str:
    if abs(val_mm) < 1e-6:
        return '0'
    return f'{val_mm:+.3f}' if abs(val_mm * 1000.0 - round(val_mm * 1000.0)) < 1e-6 else f'{val_mm:+.4f}'


def evaluate_iso_fit(
    nominal_mm: float,
    hole_zone: str = 'H7',
    shaft_zone: str = 'g6',
) -> dict[str, Any]:
    """计算指定公称直径下孔/轴配合的极限间隙/过盈、配合性质分类及图面标注字符串。"""
    hole = lookup_zone_deviations(nominal_mm, hole_zone)
    shaft = lookup_zone_deviations(nominal_mm, shaft_zone)
    if not hole['is_hole']:
        raise ValueError(f'第一个参数需为大写孔公差带（如 H7），当前传入了 {hole_zone}')
    if shaft['is_hole']:
        raise ValueError(f'第二个参数需为小写轴公差带（如 g6），当前传入了 {shaft_zone}')

    max_clr_um = round(hole['upper_um'] - shaft['lower_um'], 3)
    min_clr_um = round(hole['lower_um'] - shaft['upper_um'], 3)

    if min_clr_um >= -1e-6:
        fit_type = 'clearance'
        fit_label = '间隙配合'
        note = f"最大间隙 {max_clr_um:+g} μm / 最小间隙 {min_clr_um:+g} μm，手推或滑动装配无过盈。"
    elif max_clr_um <= 1e-6:
        fit_type = 'interference'
        fit_label = '过盈配合'
        note = f"最小过盈 {-max_clr_um:g} μm / 最大过盈 {-min_clr_um:g} μm，需压力机压装或热装（注意防拉伤）。"
    else:
        fit_type = 'transition'
        fit_label = '过渡配合'
        note = f"可能出现最大间隙 {max_clr_um:+g} μm 或最大过盈 {-min_clr_um:g} μm，定位准确、轻敲拆装。"

    callout = (
        f"Φ{float(nominal_mm):g} {hole['zone']}({_fmt_mm_dev(hole['upper_mm'])}/{_fmt_mm_dev(hole['lower_mm'])})"
        f" / {shaft['zone']}({_fmt_mm_dev(shaft['upper_mm'])}/{_fmt_mm_dev(shaft['lower_mm'])})"
    )
    return {
        'schema_version': 1,
        'kind': 'iso_286_shaft_hole_fit',
        'nominal_mm': float(nominal_mm),
        'hole': hole,
        'shaft': shaft,
        'fit_code': f"{hole['zone']}/{shaft['zone']}",
        'fit_type': fit_type,
        'fit_label': fit_label,
        'max_clearance_um': max_clr_um,
        'min_clearance_um': min_clr_um,
        'drawing_callout': callout,
        'assembly_note': note,
        'production_approved': False,
    }


def recommend_fit_for_application(application: str, nominal_mm: float = 25.0) -> dict[str, Any]:
    """根据非标自动化典型装配工况推荐标准 ISO 286 轴孔配合及理由。"""
    key = str(application or '').strip()
    if key not in APPLICATION_FIT_PRESETS:
        raise ValueError(f'未知装配场景：{application}，可选：{", ".join(APPLICATION_FIT_PRESETS)}')
    preset = APPLICATION_FIT_PRESETS[key]
    fit = evaluate_iso_fit(nominal_mm, preset['hole'], preset['shaft'])
    fit['application'] = key
    fit['application_label'] = preset['label']
    fit['recommendation_reason'] = preset['reason']
    return fit
