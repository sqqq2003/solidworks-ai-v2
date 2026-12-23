# -*- coding: utf-8 -*-
"""方管机架横梁 / 滚筒轴体挠度与弯曲强度校核（工程材料力学简支/悬臂解析估算，附规格升级建议）。"""

from __future__ import annotations

import math
import re
from typing import Any

STRUCTURAL_MATERIALS: dict[str, dict[str, float]] = {
    'Q235B': {'E_mpa': 206000.0, 'yield_mpa': 235.0, 'density_g_cm3': 7.85},
    'Q355B': {'E_mpa': 206000.0, 'yield_mpa': 355.0, 'density_g_cm3': 7.85},
    'SUS304': {'E_mpa': 193000.0, 'yield_mpa': 205.0, 'density_g_cm3': 7.93},
    '6061-T6': {'E_mpa': 69000.0, 'yield_mpa': 240.0, 'density_g_cm3': 2.70},
    '45#钢': {'E_mpa': 210000.0, 'yield_mpa': 355.0, 'density_g_cm3': 7.85},
}

_STANDARD_CATALOG: dict[str, tuple[str, ...]] = {
    'rect_tube': (
        '40x40x2', '40x40x3', '50x50x3', '40x60x3', '40x80x3',
        '60x60x4', '50x100x3', '50x100x4', '60x120x4',
    ),
    'round_tube': (
        '圆管 Φ38x2', '圆管 Φ48x3', '圆管 Φ50x3', '圆管 Φ60x3.5',
        '圆管 Φ76x4', '圆管 Φ89x4', '圆管 Φ108x5',
    ),
    'solid_round': (
        '实心轴 Φ12', '实心轴 Φ16', '实心轴 Φ20', '实心轴 Φ25',
        '实心轴 Φ30', '实心轴 Φ35', '实心轴 Φ40', '实心轴 Φ50',
    ),
}


def compute_section_mechanics(section_spec: str) -> dict[str, Any]:
    """解析方管/矩形管/圆管/实心圆轴/扁钢/角钢截面，返回 Ix(mm⁴)、Wx(mm³) 与截面积(mm²)。"""
    txt = str(section_spec or '').strip()
    if not txt:
        raise ValueError('型材/轴截面规格不能为空')

    # 1. 圆管 (ΦD×t / φD*t / 圆管 D×t)
    m_pipe = re.search(
        r'(?:[ΦφØø]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?))'
        r'|(?:圆管\s*[ΦφØø]?\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?))',
        txt,
    )
    if m_pipe:
        d_out = float(m_pipe.group(1) or m_pipe.group(3))
        t = float(m_pipe.group(2) or m_pipe.group(4))
        if d_out <= 0 or t <= 0 or 2.0 * t >= d_out:
            raise ValueError(f'圆管规格尺寸无效：{section_spec}')
        d_in = d_out - 2.0 * t
        area = math.pi * 0.25 * (d_out ** 2 - d_in ** 2)
        ix = math.pi * (d_out ** 4 - d_in ** 4) / 64.0
        wx = 2.0 * ix / d_out
        return {
            'family': 'round_tube',
            'label': f'圆管 Φ{d_out:g}×{t:g}',
            'width_mm': d_out,
            'height_mm': d_out,
            'wall_mm': t,
            'area_mm2': round(area, 4),
            'Ix_mm4': round(ix, 2),
            'Wx_mm3': round(wx, 2),
        }

    # 2. 角钢 (角钢 L50x50x5 / 角铁 40*40*4 / ∠50x5)
    if any(k in txt for k in ('角钢', '角铁', '∠')) or re.search(r'\bL\s*\d+\s*[xX×\*]', txt):
        m_a3 = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        m_a2 = re.search(r'(?:角钢|角铁|∠|\bL)\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        if m_a3:
            b1, b2, t = float(m_a3.group(1)), float(m_a3.group(2)), float(m_a3.group(3))
        elif m_a2:
            b1 = b2 = float(m_a2.group(1))
            t = float(m_a2.group(2))
        else:
            raise ValueError(f'无法解析角钢规格：{section_spec}')
        if t <= 0 or t >= min(b1, b2):
            raise ValueError(f'角钢壁厚无效：{section_spec}')
        # Split into vertical leg (t x b2) and horizontal overhang ((b1 - t) x t)
        a1 = t * b2
        y1 = b2 * 0.5
        i1 = (t * (b2 ** 3)) / 12.0
        a2 = (b1 - t) * t
        y2 = t * 0.5
        i2 = ((b1 - t) * (t ** 3)) / 12.0
        area = a1 + a2
        yc = (a1 * y1 + a2 * y2) / area
        ix = i1 + a1 * ((y1 - yc) ** 2) + i2 + a2 * ((y2 - yc) ** 2)
        y_max = max(yc, b2 - yc)
        wx = ix / y_max
        return {
            'family': 'angle_steel',
            'label': f'角钢 L{b1:g}×{b2:g}×{t:g}',
            'width_mm': b1,
            'height_mm': b2,
            'wall_mm': t,
            'area_mm2': round(area, 4),
            'Ix_mm4': round(ix, 2),
            'Wx_mm3': round(wx, 2),
        }

    # 3. 方管 / 矩形管 (B x H x t)
    m_rect = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
    if m_rect:
        d1, d2, t = float(m_rect.group(1)), float(m_rect.group(2)), float(m_rect.group(3))
        if t <= 0 or 2.0 * t >= min(d1, d2):
            raise ValueError(f'方管/矩形管壁厚无效：{section_spec}')
        if '平放' in txt:
            b_mm, h_mm = max(d1, d2), min(d1, d2)
        else:
            # 默认立放承弯（较大边作受弯截面高度 H）
            b_mm, h_mm = min(d1, d2), max(d1, d2)
        area = b_mm * h_mm - (b_mm - 2.0 * t) * (h_mm - 2.0 * t)
        ix = (b_mm * (h_mm ** 3) - (b_mm - 2.0 * t) * ((h_mm - 2.0 * t) ** 3)) / 12.0
        wx = 2.0 * ix / h_mm
        kind_lbl = '方管' if math.isclose(b_mm, h_mm, abs_tol=1e-3) else '矩形管'
        return {
            'family': 'rect_tube',
            'label': f'{kind_lbl} {b_mm:g}×{h_mm:g}×{t:g}',
            'width_mm': b_mm,
            'height_mm': h_mm,
            'wall_mm': t,
            'area_mm2': round(area, 4),
            'Ix_mm4': round(ix, 2),
            'Wx_mm3': round(wx, 2),
        }

    # 4. 扁钢 (扁钢 40x6)
    if any(k in txt for k in ('扁钢', '扁铁')):
        m_flat = re.search(r'(\d+(?:\.\d+)?)\s*[xX×\*]\s*(\d+(?:\.\d+)?)', txt)
        if m_flat:
            d1, d2 = float(m_flat.group(1)), float(m_flat.group(2))
            if d1 <= 0 or d2 <= 0:
                raise ValueError(f'扁钢规格无效：{section_spec}')
            b_mm, h_mm = (max(d1, d2), min(d1, d2)) if '平放' in txt else (min(d1, d2), max(d1, d2))
            area = b_mm * h_mm
            ix = (b_mm * (h_mm ** 3)) / 12.0
            wx = 2.0 * ix / h_mm
            return {
                'family': 'flat_bar',
                'label': f'扁钢 {b_mm:g}×{h_mm:g}',
                'width_mm': b_mm,
                'height_mm': h_mm,
                'wall_mm': b_mm,
                'area_mm2': round(area, 4),
                'Ix_mm4': round(ix, 2),
                'Wx_mm3': round(wx, 2),
            }

    # 5. 实心圆轴 (实心轴 Φ25 / 光轴 Φ30 / 圆钢 Φ20)
    m_solid = re.search(
        r'(?:实心轴|光轴|圆钢|滚筒轴|轴)?\s*[ΦφØø]\s*(\d+(?:\.\d+)?)\b'
        r'|(?:(?:实心轴|光轴|圆钢)\s*(\d+(?:\.\d+)?))',
        txt,
    )
    if m_solid:
        d = float(m_solid.group(1) or m_solid.group(2))
        if d <= 0:
            raise ValueError(f'圆轴直径无效：{section_spec}')
        area = math.pi * 0.25 * (d ** 2)
        ix = math.pi * (d ** 4) / 64.0
        wx = math.pi * (d ** 3) / 32.0
        return {
            'family': 'solid_round',
            'label': f'实心轴 Φ{d:g}',
            'width_mm': d,
            'height_mm': d,
            'wall_mm': d * 0.5,
            'area_mm2': round(area, 4),
            'Ix_mm4': round(ix, 2),
            'Wx_mm3': round(wx, 2),
        }

    raise ValueError(f'未能识别截面规格：{section_spec}（示例：40x40x3、40x80x3、圆管 Φ60x3.5、实心轴 Φ25）')


def _single_beam_eval(
    mech: dict[str, Any],
    span_mm: float,
    load_kg: float,
    load_case: str,
    mat_spec: dict[str, float],
    beam_count: int,
    include_self_weight: bool,
    allow_ratio: float,
    min_safety_factor: float,
) -> dict[str, Any]:
    e_mpa = mat_spec['E_mpa']
    yield_mpa = mat_spec['yield_mpa']
    dens = mat_spec['density_g_cm3']

    f_ext = (load_kg * 9.80665) / beam_count
    self_mass_kg = mech['area_mm2'] * (span_mm / 1000.0) * dens / 1000.0
    f_self = (self_mass_kg * 9.80665) if include_self_weight else 0.0

    l_mm = span_mm
    ix = mech['Ix_mm4']
    wx = mech['Wx_mm3']

    if load_case == 'simply_supported_uniform':
        q_tot = (f_ext + f_self) / l_mm
        delta = 5.0 * q_tot * (l_mm ** 4) / (384.0 * e_mpa * ix)
        m_max = (f_ext + f_self) * l_mm / 8.0
    elif load_case == 'simply_supported_center':
        q_self = f_self / l_mm
        delta = (f_ext * (l_mm ** 3) / (48.0 * e_mpa * ix)) + (5.0 * q_self * (l_mm ** 4) / (384.0 * e_mpa * ix))
        m_max = (f_ext * l_mm / 4.0) + (f_self * l_mm / 8.0)
    elif load_case == 'cantilever_tip':
        q_self = f_self / l_mm
        delta = (f_ext * (l_mm ** 3) / (3.0 * e_mpa * ix)) + (q_self * (l_mm ** 4) / (8.0 * e_mpa * ix))
        m_max = (f_ext * l_mm) + (f_self * l_mm / 2.0)
    else:
        raise ValueError(f'不支持的受力工况：{load_case}')

    allow_delta = l_mm / allow_ratio
    max_stress = m_max / wx if wx > 0 else float('inf')
    safety_factor = (yield_mpa / max_stress) if max_stress > 1e-9 else 999.0
    sf_capped = min(safety_factor, 999.0)

    if delta > allow_delta or safety_factor < min_safety_factor:
        status = 'fail'
    elif delta > 0.8 * allow_delta or safety_factor < min_safety_factor * 1.25:
        status = 'warn'
    else:
        status = 'ok'

    return {
        'self_mass_kg': round(self_mass_kg, 2),
        'per_beam_load_n': round(f_ext, 2),
        'max_deflection_mm': round(delta, 4),
        'allowable_deflection_mm': round(allow_delta, 4),
        'deflection_ratio_l_over_n': round(l_mm / delta, 1) if delta > 1e-9 else 999999.0,
        'max_bending_moment_nm': round(m_max / 1000.0, 2),
        'max_bending_stress_mpa': round(max_stress, 2),
        'safety_factor': round(sf_capped, 2),
        'status': status,
    }


def evaluate_beam_deflection(
    section_spec: str,
    span_mm: float,
    load_kg: float,
    *,
    load_case: str = 'simply_supported_uniform',
    material: str = 'Q235B',
    beam_count: int = 1,
    include_self_weight: bool = True,
    allowable_ratio: float | None = None,
    min_safety_factor: float = 2.0,
) -> dict[str, Any]:
    """校核方管横梁/滚筒轴挠度与弯曲强度，不达标时自动推荐同族更优标准规格。"""
    span = float(span_mm)
    load = float(load_kg)
    cnt = int(beam_count)
    min_sf = float(min_safety_factor)
    if not (math.isfinite(span) and span > 0):
        raise ValueError('跨距 span_mm 必须 > 0 mm')
    if not (math.isfinite(load) and load >= 0):
        raise ValueError('载荷 load_kg 不能为负')
    if cnt < 1:
        raise ValueError('共同承重梁/滚筒数量 beam_count 必须 >= 1')

    mat_key = str(material or 'Q235B').strip()
    if mat_key not in STRUCTURAL_MATERIALS:
        raise ValueError(f'未知材料：{material}，可选：{", ".join(STRUCTURAL_MATERIALS)}')
    mat_spec = STRUCTURAL_MATERIALS[mat_key]

    allow_ratio = float(allowable_ratio) if allowable_ratio is not None else (250.0 if load_case == 'cantilever_tip' else 500.0)
    if allow_ratio <= 0:
        raise ValueError('允许挠度比 L/n 分母必须 > 0')

    mech = compute_section_mechanics(section_spec)
    calc = _single_beam_eval(mech, span, load, load_case, mat_spec, cnt, include_self_weight, allow_ratio, min_sf)

    recommended_upgrade: dict[str, Any] | None = None
    if calc['status'] != 'ok':
        fam = mech['family']
        catalog = _STANDARD_CATALOG.get(fam, ())
        best: tuple[float, dict[str, Any]] | None = None
        for cand_spec in catalog:
            cand_mech = compute_section_mechanics(cand_spec)
            if cand_mech['area_mm2'] <= mech['area_mm2'] and cand_mech['Ix_mm4'] <= mech['Ix_mm4']:
                continue
            cand_eval = _single_beam_eval(cand_mech, span, load, load_case, mat_spec, cnt, include_self_weight, allow_ratio, min_sf)
            if cand_eval['status'] == 'ok':
                key_mass = cand_mech['area_mm2']
                if best is None or key_mass < best[0]:
                    best = (key_mass, {
                        'section': cand_mech['label'],
                        'max_deflection_mm': cand_eval['max_deflection_mm'],
                        'safety_factor': cand_eval['safety_factor'],
                        'self_mass_kg': cand_eval['self_mass_kg'],
                    })
        if best is not None:
            recommended_upgrade = best[1]

    case_labels = {
        'simply_supported_uniform': '简支梁均布载荷 (L/500)',
        'simply_supported_center': '简支梁跨中集中载荷 (L/500)',
        'cantilever_tip': '悬臂梁端部集中载荷 (L/250)',
    }

    return {
        'schema_version': 1,
        'kind': 'structural_beam_deflection',
        'section': mech,
        'material': mat_key,
        'material_props': dict(mat_spec),
        'load_case': load_case,
        'load_case_label': case_labels.get(load_case, load_case),
        'span_mm': round(span, 2),
        'total_load_kg': round(load, 2),
        'beam_count': cnt,
        'allowable_ratio': allow_ratio,
        'min_safety_factor': min_sf,
        **calc,
        'recommended_upgrade': recommended_upgrade,
        'estimation_only': True,
        'production_approved': False,
    }
