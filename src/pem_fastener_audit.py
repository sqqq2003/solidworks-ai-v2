# -*- coding: utf-8 -*-
"""钣金压铆螺母 / 压铆螺柱 / 拉铆螺母底孔孔径、最小板厚与最小孔心距边防鼓包核查器（只读扫描）。"""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file

# 标准压铆 / 拉铆紧固件底孔规范表（PEM 公制手册 & GB/T 17880 平头/小头拉铆螺母）
PEM_RIVET_SPEC_TABLE: dict[str, dict[str, Any]] = {
    'S-M3': {
        'code': 'S-M3', 'category': 'clinch_nut', 'label': '碳钢压铆螺母 S-M3', 'thread': 'M3',
        'mounting_hole_mm': 4.22, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 4.8,
        'trap_holes_mm': (2.5, 3.0, 3.2, 3.4, 5.0),
    },
    'S-M4': {
        'code': 'S-M4', 'category': 'clinch_nut', 'label': '碳钢压铆螺母 S-M4', 'thread': 'M4',
        'mounting_hole_mm': 5.41, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 6.9,
        'trap_holes_mm': (3.3, 4.0, 4.2, 4.5, 6.0),
    },
    'S-M5': {
        'code': 'S-M5', 'category': 'clinch_nut', 'label': '碳钢压铆螺母 S-M5', 'thread': 'M5',
        'mounting_hole_mm': 6.35, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 7.1,
        'trap_holes_mm': (4.2, 5.0, 5.3, 5.5, 7.0),
    },
    'S-M6': {
        'code': 'S-M6', 'category': 'clinch_nut', 'label': '碳钢压铆螺母 S-M6', 'thread': 'M6',
        'mounting_hole_mm': 8.75, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.4, 'min_edge_center_mm': 8.6,
        'trap_holes_mm': (5.0, 6.0, 6.4, 6.5, 6.6, 9.0),
    },
    'S-M8': {
        'code': 'S-M8', 'category': 'clinch_nut', 'label': '碳钢压铆螺母 S-M8', 'thread': 'M8',
        'mounting_hole_mm': 10.49, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.5, 'min_edge_center_mm': 9.7,
        'trap_holes_mm': (6.8, 8.0, 8.5, 9.0, 11.0),
    },
    'CLS-M3': {
        'code': 'CLS-M3', 'category': 'clinch_nut_ss', 'label': '不锈钢压铆螺母 CLS-M3', 'thread': 'M3',
        'mounting_hole_mm': 4.22, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 4.8,
        'trap_holes_mm': (2.5, 3.0, 3.2, 3.4, 5.0),
    },
    'CLS-M4': {
        'code': 'CLS-M4', 'category': 'clinch_nut_ss', 'label': '不锈钢压铆螺母 CLS-M4', 'thread': 'M4',
        'mounting_hole_mm': 5.41, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 6.9,
        'trap_holes_mm': (3.3, 4.0, 4.2, 4.5, 6.0),
    },
    'CLS-M5': {
        'code': 'CLS-M5', 'category': 'clinch_nut_ss', 'label': '不锈钢压铆螺母 CLS-M5', 'thread': 'M5',
        'mounting_hole_mm': 6.35, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 7.1,
        'trap_holes_mm': (4.2, 5.0, 5.3, 5.5, 7.0),
    },
    'CLS-M6': {
        'code': 'CLS-M6', 'category': 'clinch_nut_ss', 'label': '不锈钢压铆螺母 CLS-M6', 'thread': 'M6',
        'mounting_hole_mm': 8.75, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.4, 'min_edge_center_mm': 8.6,
        'trap_holes_mm': (5.0, 6.0, 6.4, 6.5, 6.6, 9.0),
    },
    'CLS-M8': {
        'code': 'CLS-M8', 'category': 'clinch_nut_ss', 'label': '不锈钢压铆螺母 CLS-M8', 'thread': 'M8',
        'mounting_hole_mm': 10.49, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.5, 'min_edge_center_mm': 9.7,
        'trap_holes_mm': (6.8, 8.0, 8.5, 9.0, 11.0),
    },
    'BSO-M3': {
        'code': 'BSO-M3', 'category': 'blind_standoff', 'label': '盲孔压铆螺柱 BSO-M3', 'thread': 'M3',
        'mounting_hole_mm': 4.22, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 6.4,
        'trap_holes_mm': (2.5, 3.0, 3.2),
    },
    'BSO-M4': {
        'code': 'BSO-M4', 'category': 'blind_standoff', 'label': '盲孔压铆螺柱 BSO-M4', 'thread': 'M4',
        'mounting_hole_mm': 6.00, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 7.9,
        'trap_holes_mm': (3.3, 4.0, 4.2, 5.41),
    },
    'BSO-M5': {
        'code': 'BSO-M5', 'category': 'blind_standoff', 'label': '盲孔压铆螺柱 BSO-M5', 'thread': 'M5',
        'mounting_hole_mm': 7.50, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.3, 'min_edge_center_mm': 9.2,
        'trap_holes_mm': (4.2, 5.0, 5.5, 6.35),
    },
    'BSO-M6': {
        'code': 'BSO-M6', 'category': 'blind_standoff', 'label': '盲孔压铆螺柱 BSO-M6', 'thread': 'M6',
        'mounting_hole_mm': 8.75, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.5, 'min_edge_center_mm': 11.2,
        'trap_holes_mm': (5.0, 6.0, 6.5, 6.6),
    },
    'FH-M3': {
        'code': 'FH-M3', 'category': 'clinch_stud', 'label': '压铆螺钉(种焊栓) FH-M3', 'thread': 'M3',
        'mounting_hole_mm': 3.00, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 4.6,
        'trap_holes_mm': (2.5, 3.4, 4.22),
    },
    'FH-M4': {
        'code': 'FH-M4', 'category': 'clinch_stud', 'label': '压铆螺钉(种焊栓) FH-M4', 'thread': 'M4',
        'mounting_hole_mm': 4.00, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 5.6,
        'trap_holes_mm': (3.3, 4.5, 5.41),
    },
    'FH-M5': {
        'code': 'FH-M5', 'category': 'clinch_stud', 'label': '压铆螺钉(种焊栓) FH-M5', 'thread': 'M5',
        'mounting_hole_mm': 5.00, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 6.6,
        'trap_holes_mm': (4.2, 5.5, 6.35),
    },
    'FH-M6': {
        'code': 'FH-M6', 'category': 'clinch_stud', 'label': '压铆螺钉(种焊栓) FH-M6', 'thread': 'M6',
        'mounting_hole_mm': 6.00, 'tol_plus_mm': 0.08, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.5, 'min_edge_center_mm': 7.9,
        'trap_holes_mm': (5.0, 6.6, 8.75),
    },
    'RIVET-M3': {
        'code': 'RIVET-M3', 'category': 'rivet_nut', 'label': '平头/小头拉铆螺母 M3', 'thread': 'M3',
        'mounting_hole_mm': 5.00, 'tol_plus_mm': 0.10, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.5, 'min_edge_center_mm': 6.5,
        'trap_holes_mm': (2.5, 3.0, 3.2, 4.22),
    },
    'RIVET-M4': {
        'code': 'RIVET-M4', 'category': 'rivet_nut', 'label': '平头/小头拉铆螺母 M4', 'thread': 'M4',
        'mounting_hole_mm': 6.00, 'tol_plus_mm': 0.10, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.5, 'min_edge_center_mm': 7.5,
        'trap_holes_mm': (3.3, 4.0, 4.2, 5.41),
    },
    'RIVET-M5': {
        'code': 'RIVET-M5', 'category': 'rivet_nut', 'label': '平头/小头拉铆螺母 M5', 'thread': 'M5',
        'mounting_hole_mm': 7.00, 'tol_plus_mm': 0.10, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 8.5,
        'trap_holes_mm': (4.2, 5.0, 5.5, 6.35),
    },
    'RIVET-M6': {
        'code': 'RIVET-M6', 'category': 'rivet_nut', 'label': '平头/小头拉铆螺母 M6', 'thread': 'M6',
        'mounting_hole_mm': 9.00, 'tol_plus_mm': 0.10, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 0.8, 'min_edge_center_mm': 10.5,
        'trap_holes_mm': (5.0, 6.0, 6.5, 6.6, 8.75),
    },
    'RIVET-M8': {
        'code': 'RIVET-M8', 'category': 'rivet_nut', 'label': '平头/小头拉铆螺母 M8', 'thread': 'M8',
        'mounting_hole_mm': 11.00, 'tol_plus_mm': 0.10, 'tol_minus_mm': 0.00,
        'min_sheet_mm': 1.0, 'min_edge_center_mm': 13.0,
        'trap_holes_mm': (6.8, 8.0, 8.5, 9.0, 10.49),
    },
}

_QTY_RE = re.compile(r'(\d+)\s*[×xX*-]\s*(?=[A-Za-z\u4e00-\u9fff])|(\d+)\s*处')
_PEM_CODE_RE = re.compile(
    r'\b(CLS|BSOS|BSO|SOO|SO|FHS|FH|S)\s*[-_]?\s*M(3|4|5|6|8)(?:\s*[-_]\s*([0-9.]+))?\b',
    re.IGNORECASE,
)
_CN_CALLOUT_RE = re.compile(
    r'(拉铆(?:螺母)?|铆螺母|压铆螺柱|盲孔螺柱|压铆螺钉|种焊螺钉|压铆(?:螺母)?)\s*[-_:：]?\s*M(3|4|5|6|8)(?:\s*[×xX*-]\s*([0-9.]+))?',
    re.IGNORECASE,
)


def lookup_pem_spec(code_or_text: str) -> dict[str, Any]:
    """查询单个压铆/拉铆规格的底孔直径、公差、最小板厚与最小孔心距边距离。"""
    parsed = parse_pem_callout(code_or_text)
    if parsed is None:
        key = str(code_or_text or '').strip().upper()
        if key in PEM_RIVET_SPEC_TABLE:
            return dict(PEM_RIVET_SPEC_TABLE[key])
        raise ValueError(f"无法识别压铆/拉铆型号：{code_or_text!r}，示例：'S-M6'、'CLS-M4'、'BSO-M4-10'、'RIVET-M6'、'压铆M6'、'拉铆M5'")
    return dict(PEM_RIVET_SPEC_TABLE[parsed['spec_code']])


def parse_pem_callout(text: str) -> dict[str, Any] | None:
    """从 DXF 注释或人工输入文本中解析压铆/拉铆规格代号、长度尾缀与标注数量。"""
    raw = str(text or '').strip()
    if not raw:
        return None
    clean = re.sub(r'\\[A-Za-z][^;]*;', ' ', raw).replace('\\P', ' ')
    upper = clean.upper()
    if upper in PEM_RIVET_SPEC_TABLE:
        return {'spec_code': upper, 'length_suffix': '', 'declared_qty': None, 'raw_text': raw}

    qty_val: int | None = None
    qm = _QTY_RE.search(clean)
    if qm:
        qty_val = int(qm.group(1) or qm.group(2))

    m_code = _PEM_CODE_RE.search(clean)
    if m_code:
        prefix = m_code.group(1).upper()
        thd = m_code.group(2)
        suffix = m_code.group(3) or ''
        if prefix in {'BSOS', 'SO', 'SOO'}:
            norm_prefix = 'BSO'
        elif prefix == 'FHS':
            norm_prefix = 'FH'
        else:
            norm_prefix = prefix
        spec_code = f'{norm_prefix}-M{thd}'
        if spec_code in PEM_RIVET_SPEC_TABLE:
            return {
                'spec_code': spec_code,
                'length_suffix': suffix,
                'declared_qty': qty_val,
                'raw_text': raw,
            }

    m_cn = _CN_CALLOUT_RE.search(clean)
    if m_cn:
        kind_txt = m_cn.group(1)
        thd = m_cn.group(2)
        suffix = m_cn.group(3) or ''
        if '拉铆' in kind_txt or kind_txt == '铆螺母':
            spec_code = f'RIVET-M{thd}'
        elif '螺柱' in kind_txt:
            spec_code = f'BSO-M{thd}'
        elif '螺钉' in kind_txt:
            spec_code = f'FH-M{thd}'
        else:
            spec_code = f'S-M{thd}'
        if spec_code in PEM_RIVET_SPEC_TABLE:
            return {
                'spec_code': spec_code,
                'length_suffix': suffix,
                'declared_qty': qty_val,
                'raw_text': raw,
            }
    return None


def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx = x2 - x1
    dy = y2 - y1
    seg_len2 = dx * dx + dy * dy
    if seg_len2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / seg_len2))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def _extract_dxf_geometry(dxf_path: Path) -> tuple[list[dict[str, Any]], list[tuple[float, float, float, float]], list[dict[str, Any]]]:
    import ezdxf

    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()

    circles: list[dict[str, Any]] = []
    segments: list[tuple[float, float, float, float]] = []
    texts: list[dict[str, Any]] = []

    for ent in msp:
        etype = ent.dxftype()
        layer = str(getattr(ent.dxf, 'layer', '0') or '0')
        if etype == 'CIRCLE':
            c = ent.dxf.center
            r = float(ent.dxf.radius)
            if r > 0.2:
                circles.append({
                    'cx': float(c.x),
                    'cy': float(c.y),
                    'diameter_mm': round(2.0 * r, 3),
                    'layer': layer,
                })
        elif etype == 'LINE':
            s = ent.dxf.start
            e = ent.dxf.end
            segments.append((float(s.x), float(s.y), float(e.x), float(e.y)))
        elif etype == 'LWPOLYLINE':
            pts = [(float(p[0]), float(p[1])) for p in ent.get_points('xy')]
            for i in range(len(pts) - 1):
                segments.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
            if ent.closed and len(pts) >= 3:
                segments.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]))
        elif etype == 'POLYLINE':
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in ent.vertices]
            for i in range(len(pts) - 1):
                segments.append((pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1]))
            if ent.is_closed and len(pts) >= 3:
                segments.append((pts[-1][0], pts[-1][1], pts[0][0], pts[0][1]))
        elif etype == 'TEXT':
            ins = ent.dxf.insert
            texts.append({'text': str(ent.dxf.text or ''), 'x': float(ins.x), 'y': float(ins.y), 'layer': layer})
        elif etype == 'MTEXT':
            ins = ent.dxf.insert
            texts.append({'text': str(ent.text or ''), 'x': float(ins.x), 'y': float(ins.y), 'layer': layer})

    for cir in circles:
        if segments:
            d_min = min(
                _point_to_segment_dist(cir['cx'], cir['cy'], x1, y1, x2, y2)
                for x1, y1, x2, y2 in segments
            )
            cir['min_edge_center_mm'] = round(d_min, 2)
        else:
            cir['min_edge_center_mm'] = None
    return circles, segments, texts


def _hole_matches_spec(diameter_mm: float, spec: dict[str, Any]) -> bool:
    nom = float(spec['mounting_hole_mm'])
    tol_p = float(spec['tol_plus_mm'])
    # 允许激光切割补偿微调 [-0.06, +tol_plus + 0.08]
    return (nom - 0.06) <= diameter_mm <= (nom + tol_p + 0.08)


def _is_trap_hole(diameter_mm: float, spec: dict[str, Any]) -> bool:
    return any(abs(diameter_mm - float(trap_d)) <= 0.16 for trap_d in spec.get('trap_holes_mm', ()))


def audit_pem_fasteners_dxf(
    dxf_path: str | Path,
    *,
    sheet_thickness_mm: float | None = None,
    expected_specs: list[str] | None = None,
    sets_qty: int = 1,
) -> dict[str, Any]:
    """只读扫描展开 DXF 上的压铆螺母/螺柱/拉铆螺母标注与圆孔，防底孔错开成攻丝底孔、防板厚过薄、防孔心距边鼓包。"""
    src = Path(dxf_path).expanduser().resolve(strict=True)
    sha_before = digest_file(src)
    sets_i = max(1, int(sets_qty))
    thk = float(sheet_thickness_mm) if sheet_thickness_mm is not None and str(sheet_thickness_mm).strip() != '' else None

    circles, _segments, texts = _extract_dxf_geometry(src)

    callout_records: list[dict[str, Any]] = []
    for t_item in texts:
        parsed = parse_pem_callout(t_item['text'])
        if parsed is not None:
            callout_records.append({**parsed, 'x': t_item['x'], 'y': t_item['y'], 'source': 'dxf_text'})

    for raw_exp in expected_specs or ():
        parsed = parse_pem_callout(str(raw_exp))
        if parsed is None:
            spec = lookup_pem_spec(str(raw_exp))
            parsed = {'spec_code': spec['code'], 'length_suffix': '', 'declared_qty': None, 'raw_text': str(raw_exp)}
        callout_records.append({**parsed, 'x': None, 'y': None, 'source': 'expected_spec'})

    findings: list[dict[str, Any]] = []
    matched_groups: list[dict[str, Any]] = []
    bom_counter: dict[tuple[str, str], int] = {}

    for rec in callout_records:
        spec = PEM_RIVET_SPEC_TABLE[rec['spec_code']]
        nom_d = float(spec['mounting_hole_mm'])

        if thk is not None and thk < float(spec['min_sheet_mm']) - 1e-6:
            findings.append({
                'severity': 'error',
                'code': 'sheet_too_thin',
                'spec_code': spec['code'],
                'message': (
                    f"{spec['label']} 要求最小板厚 ≥ {spec['min_sheet_mm']:g} mm，当前板厚 {thk:g} mm 过薄，"
                    '压铆花齿无法咬合锁紧（建议改薄板型 SMTSO/拉铆螺母或加厚板材）！'
                ),
            })

        target_circles: list[dict[str, Any]] = []
        if rec['x'] is not None and circles:
            nearest = min(circles, key=lambda c: math.hypot(c['cx'] - rec['x'], c['cy'] - rec['y']))
            # 归组同一直径的成组安装孔
            target_circles = [c for c in circles if abs(c['diameter_mm'] - nearest['diameter_mm']) <= 0.05]
        elif circles:
            exact_hits = [c for c in circles if _hole_matches_spec(c['diameter_mm'], spec)]
            if exact_hits:
                target_circles = exact_hits
            else:
                trap_hits = [c for c in circles if _is_trap_hole(c['diameter_mm'], spec)]
                if trap_hits:
                    target_circles = trap_hits

        if not target_circles:
            findings.append({
                'severity': 'warning',
                'code': 'no_matching_circle',
                'spec_code': spec['code'],
                'message': f"未在 DXF 中找到与 {spec['label']} (标准底孔 Φ{nom_d:g} +{spec['tol_plus_mm']:.2f}/0) 匹配的圆孔。",
            })
            continue

        sample_d = target_circles[0]['diameter_mm']
        if not _hole_matches_spec(sample_d, spec):
            is_trap = _is_trap_hole(sample_d, spec)
            trap_hint = (
                f'疑似误画成了 {spec["thread"]} 攻丝底孔/普通通孔或拉铆孔！'
                if is_trap
                else '孔径超出标准压铆/拉铆公差带！'
            )
            findings.append({
                'severity': 'error',
                'code': 'tap_or_clearance_trap' if is_trap else 'hole_diameter_mismatch',
                'spec_code': spec['code'],
                'actual_hole_mm': sample_d,
                'expected_hole_mm': nom_d,
                'hole_count': len(target_circles),
                'message': (
                    f"【底孔防错拦截】{spec['label']} 标准底孔应为 Φ{nom_d:g} (+{spec['tol_plus_mm']:.2f}/-0)，"
                    f"图面实测圆孔为 Φ{sample_d:g} mm（共 {len(target_circles)} 处）—— {trap_hint}"
                ),
            })

        min_edge_req = float(spec['min_edge_center_mm'])
        edge_violations = [
            c for c in target_circles
            if c.get('min_edge_center_mm') is not None and float(c['min_edge_center_mm']) < min_edge_req - 0.05
        ]
        if edge_violations:
            worst = min(float(c['min_edge_center_mm']) for c in edge_violations)
            findings.append({
                'severity': 'error',
                'code': 'edge_bulge_risk',
                'spec_code': spec['code'],
                'min_actual_edge_mm': worst,
                'required_edge_mm': min_edge_req,
                'violation_count': len(edge_violations),
                'message': (
                    f"【边距鼓包拦截】{spec['label']} 要求孔心距板边/折弯边 ≥ {min_edge_req:g} mm，"
                    f"检出 {len(edge_violations)} 处过近（最窄仅 {worst:.2f} mm），压铆挤压会导致板边鼓包开裂！"
                ),
            })

        eff_qty = int(rec['declared_qty'] or len(target_circles))
        full_code = f"{spec['code']}-{rec['length_suffix']}" if rec.get('length_suffix') else spec['code']
        bom_counter[(spec['code'], full_code)] = bom_counter.get((spec['code'], full_code), 0) + eff_qty
        matched_groups.append({
            'spec_code': spec['code'],
            'full_code': full_code,
            'label': spec['label'],
            'expected_hole_mm': nom_d,
            'actual_hole_mm': sample_d,
            'hole_count': len(target_circles),
            'effective_qty': eff_qty,
            'min_edge_actual_mm': min(
                (float(c['min_edge_center_mm']) for c in target_circles if c.get('min_edge_center_mm') is not None),
                default=None,
            ),
            'required_edge_mm': min_edge_req,
            'diameter_ok': _hole_matches_spec(sample_d, spec),
        })

    # 若未传标注也无文字，自动扫描图中是否存在典型压铆特征孔径供工程师参考
    inferred_candidates: list[dict[str, Any]] = []
    if not callout_records and circles:
        by_diam: dict[float, int] = {}
        for c in circles:
            d_key = round(c['diameter_mm'], 2)
            by_diam[d_key] = by_diam.get(d_key, 0) + 1
        for d_val, cnt in sorted(by_diam.items()):
            possible = [
                s['code']
                for s in PEM_RIVET_SPEC_TABLE.values()
                if abs(d_val - float(s['mounting_hole_mm'])) <= 0.08
            ]
            if possible:
                inferred_candidates.append({'hole_diameter_mm': d_val, 'count': cnt, 'possible_specs': possible})

    bom_rows: list[dict[str, Any]] = []
    for (base_code, full_code), unit_cnt in sorted(bom_counter.items()):
        spec = PEM_RIVET_SPEC_TABLE[base_code]
        bom_rows.append({
            'name': spec['label'].split(' ')[0],
            'spec': f"{full_code} (底孔Φ{spec['mounting_hole_mm']:g} +{spec['tol_plus_mm']:.2f}/0)",
            'qty': unit_cnt * sets_i,
            'remark': '外购件',
        })

    sha_after = digest_file(src)
    if sha_after != sha_before:
        raise RuntimeError('只读核查期间检测到源 DXF 哈希异常变化')

    error_count = sum(1 for f in findings if f['severity'] == 'error')
    warning_count = sum(1 for f in findings if f['severity'] == 'warning')

    return {
        'dxf_path': str(src),
        'sheet_thickness_mm': thk,
        'circle_count': len(circles),
        'callout_count': len(callout_records),
        'matched_groups': matched_groups,
        'inferred_candidates': inferred_candidates,
        'findings': findings,
        'error_count': error_count,
        'warning_count': warning_count,
        'passed': error_count == 0,
        'bom_rows': bom_rows,
        'source_sha256': sha_after,
        'source_unchanged': True,
        'production_approved': False,
    }
