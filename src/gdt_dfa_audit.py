# -*- coding: utf-8 -*-
"""工程图 GD&T 形位公差一致性审查 & DFA 螺栓套筒/内六角扳手可装配空间防撞核查器。"""

from __future__ import annotations

import math
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file

# GB/T 70.1 内六角圆柱头螺钉 / GB/T 5783 外六角螺栓 常用安装套筒与扳手空间参数 (mm)
FASTENER_WRENCH_TABLE: dict[str, dict[str, float]] = {
    'M3':  {'nom_d': 3.0,  'shcs_head_d': 5.5,  'shcs_head_h': 3.0,  'hex_head_s': 5.5,  'socket_od': 9.5,  'washer_od': 7.0,  'hex_key_arm': 20.0},
    'M4':  {'nom_d': 4.0,  'shcs_head_d': 7.0,  'shcs_head_h': 4.0,  'hex_head_s': 7.0,  'socket_od': 11.5, 'washer_od': 9.0,  'hex_key_arm': 25.0},
    'M5':  {'nom_d': 5.0,  'shcs_head_d': 8.5,  'shcs_head_h': 5.0,  'hex_head_s': 8.0,  'socket_od': 13.0, 'washer_od': 10.0, 'hex_key_arm': 28.0},
    'M6':  {'nom_d': 6.0,  'shcs_head_d': 10.0, 'shcs_head_h': 6.0,  'hex_head_s': 10.0, 'socket_od': 16.0, 'washer_od': 12.0, 'hex_key_arm': 32.0},
    'M8':  {'nom_d': 8.0,  'shcs_head_d': 13.0, 'shcs_head_h': 8.0,  'hex_head_s': 13.0, 'socket_od': 20.0, 'washer_od': 16.0, 'hex_key_arm': 36.0},
    'M10': {'nom_d': 10.0, 'shcs_head_d': 16.0, 'shcs_head_h': 10.0, 'hex_head_s': 16.0, 'socket_od': 24.0, 'washer_od': 20.0, 'hex_key_arm': 40.0},
    'M12': {'nom_d': 12.0, 'shcs_head_d': 18.0, 'shcs_head_h': 12.0, 'hex_head_s': 18.0, 'socket_od': 27.5, 'washer_od': 24.0, 'hex_key_arm': 45.0},
    'M16': {'nom_d': 16.0, 'shcs_head_d': 24.0, 'shcs_head_h': 16.0, 'hex_head_s': 24.0, 'socket_od': 34.0, 'washer_od': 30.0, 'hex_key_arm': 56.0},
    'M20': {'nom_d': 20.0, 'shcs_head_d': 30.0, 'shcs_head_h': 20.0, 'hex_head_s': 30.0, 'socket_od': 42.0, 'washer_od': 37.0, 'hex_key_arm': 70.0},
}

_GDT_NEEDS_DATUM = {'⊥', '∥', '∠', '⌖', '◎', '↗', '⌰', 'perpendicularity', 'parallelism', 'angularity', 'position', 'concentricity', 'runout', '垂直度', '平行度', '位置度', '同轴度', '圆跳动', '全跳动'}
_GDT_FRAME_RE = re.compile(r'([⊥∥∠⌖◎↗⌰○⌭⏤□])\s*Φ?\s*(\d+(?:\.\d+)?)\s*([A-Z])?', re.IGNORECASE)
_DATUM_BOX_RE = re.compile(r'(?:基准\s*|DATUM\s*|^\[?)([A-Z])(?:\]?$|\s)', re.IGNORECASE)
_RA_VAL_RE = re.compile(r'Ra\s*(\d+(?:\.\d+)?)', re.IGNORECASE)
_PRECISION_FIT_RE = re.compile(r'\b([Hkmgjs]{1,2}[567])\b')
_SYM_TOL_RE = re.compile(r'[±]\s*(\d+(?:\.\d+)?)')
_ASYM_TOL_RE = re.compile(r'([+-]\d+(?:\.\d+)?)\s*/\s*([+-]?\d+(?:\.\d+)?)')


def audit_drawing_gdt_consistency(
    dxf_path_or_payload: str | Path | dict[str, Any],
) -> dict[str, Any]:
    """核查机加工程图 GD&T 形位公差：基准引用完整性、形位公差与尺寸公差矛盾、精密配合面与表面粗糙度匹配。"""
    gdt_frames: list[dict[str, Any]] = []
    defined_datums: set[str] = set()
    dim_bands: list[tuple[str, float]] = []
    precision_fits: list[str] = []
    ra_values: list[float] = []
    source_dxf: str | None = None
    sha_after: str | None = None

    if isinstance(dxf_path_or_payload, (str, Path)):
        src = Path(dxf_path_or_payload).expanduser().resolve(strict=True)
        sha_before = digest_file(src)
        source_dxf = str(src)
        import ezdxf

        doc = ezdxf.readfile(str(src))
        texts: list[str] = []
        for ent in doc.modelspace():
            et = ent.dxftype()
            if et == 'TEXT':
                texts.append(str(ent.dxf.text or '').strip())
            elif et == 'MTEXT':
                texts.append(str(ent.text or '').strip())
            elif et == 'DIMENSION':
                texts.append(str(getattr(ent.dxf, 'text', '') or '').strip())
        for raw in texts:
            clean = re.sub(r'\\[A-Za-z][^;]*;', ' ', raw).replace('%%p', '±').replace('%%P', '±').strip()
            for m in _GDT_FRAME_RE.finditer(clean):
                gdt_frames.append({
                    'symbol': m.group(1),
                    'tolerance_mm': float(m.group(2)),
                    'datum': m.group(3).upper() if m.group(3) else '',
                    'raw': clean,
                })
            m_dat = _DATUM_BOX_RE.match(clean)
            if m_dat:
                defined_datums.add(m_dat.group(1).upper())
            for m_ra in _RA_VAL_RE.finditer(clean):
                ra_values.append(float(m_ra.group(1)))
            for m_fit in _PRECISION_FIT_RE.finditer(clean):
                precision_fits.append(m_fit.group(1))
            m_sym = _SYM_TOL_RE.search(clean)
            m_asym = _ASYM_TOL_RE.search(clean)
            if m_sym:
                dim_bands.append((clean, 2.0 * abs(float(m_sym.group(1)))))
            elif m_asym:
                v1, v2 = float(m_asym.group(1)), float(m_asym.group(2))
                dim_bands.append((clean, abs(v1 - v2)))

        sha_after = digest_file(src)
        if sha_after != sha_before:
            raise RuntimeError('GD&T 审查期间检测到源 DXF 哈希变化')
    elif isinstance(dxf_path_or_payload, dict):
        for d in dxf_path_or_payload.get('datums') or ():
            s = str(d).strip().upper()
            if s:
                defined_datums.add(s)
        for gf in dxf_path_or_payload.get('gdt_frames') or ():
            if isinstance(gf, dict):
                gdt_frames.append({
                    'symbol': str(gf.get('symbol') or ''),
                    'tolerance_mm': float(gf.get('tolerance_mm', 0.0)),
                    'datum': str(gf.get('datum') or '').strip().upper(),
                    'related_dim_band_mm': gf.get('related_dim_band_mm'),
                    'raw': str(gf.get('raw') or gf.get('symbol') or ''),
                })
        for dm in dxf_path_or_payload.get('dimensions') or ():
            if isinstance(dm, dict):
                if dm.get('tol_band_mm') is not None:
                    dim_bands.append((str(dm.get('name') or '尺寸'), float(dm['tol_band_mm'])))
                if dm.get('fit_zone'):
                    precision_fits.append(str(dm['fit_zone']))
        for r in dxf_path_or_payload.get('roughness') or ():
            if isinstance(r, (int, float)):
                ra_values.append(float(r))
            elif isinstance(r, str):
                m_ra = _RA_VAL_RE.search(r)
                if m_ra:
                    ra_values.append(float(m_ra.group(1)))
    else:
        raise ValueError('audit_drawing_gdt_consistency 需要 DXF 路径或结构化公差字典')

    findings: list[dict[str, Any]] = []
    # 1. 定向/定位/跳动公差缺少或引用了未定义基准
    for gf in gdt_frames:
        sym = str(gf.get('symbol') or '').strip()
        datum = str(gf.get('datum') or '').strip().upper()
        if sym.lower() in _GDT_NEEDS_DATUM or sym in _GDT_NEEDS_DATUM:
            if not datum:
                findings.append({
                    'severity': 'error',
                    'code': 'missing_datum_reference',
                    'message': f"形位公差 {sym} {gf['tolerance_mm']:g} 未标注基准代号（如基准 A），车间与三坐标无法装夹找正测量！",
                })
            elif datum not in defined_datums:
                findings.append({
                    'severity': 'error',
                    'code': 'undefined_datum_letter',
                    'datum': datum,
                    'message': f"形位公差 {sym} {gf['tolerance_mm']:g} 引用了基准「{datum}」，但图面未找到基准 {datum} 定义框！",
                })

        # 2. 形位公差宽于关联尺寸公差（或显著宽于全图最紧常规线性公差）
        rel_band = gf.get('related_dim_band_mm')
        if rel_band is None and dim_bands and sym in {'∥', '⊥', 'parallelism', 'perpendicularity', '平行度', '垂直度'}:
            rel_band = min(b for _, b in dim_bands)
        if rel_band is not None and float(gf['tolerance_mm']) > float(rel_band) + 1e-6:
            findings.append({
                'severity': 'warning',
                'code': 'gdt_looser_than_size_tol',
                'message': (
                    f"形位公差 {sym} {gf['tolerance_mm']:g} mm 大于关联尺寸公差带 {float(rel_band):g} mm，"
                    '按包容原则形位误差通常需更严格（建议调整为尺寸公差的 1/3~1/2）。'
                ),
            })

    # 3. IT6/IT7 精密配合（如 H7/g6/k6）配粗糙面 Ra>=3.2
    if precision_fits and ra_values:
        coarsest = max(ra_values)
        if coarsest >= 3.2:
            findings.append({
                'severity': 'warning',
                'code': 'roughness_mismatch_fit',
                'message': f"图纸存在精密配合 {','.join(sorted(set(precision_fits)))}，但同图出现较粗表面粗糙度 Ra{coarsest:g}，轴承位/销孔配合面须加注 Ra0.8 或 Ra1.6！",
            })

    error_count = sum(1 for f in findings if f['severity'] == 'error')
    warning_count = sum(1 for f in findings if f['severity'] == 'warning')
    return {
        'schema_version': 1,
        'kind': 'gdt_consistency_audit',
        'source_dxf': source_dxf,
        'gdt_frame_count': len(gdt_frames),
        'defined_datums': sorted(defined_datums),
        'findings': findings,
        'error_count': error_count,
        'warning_count': warning_count,
        'passed': error_count == 0,
        'source_sha256': sha_after,
        'source_unchanged': True,
        'production_approved': False,
    }


def audit_dfa_wrench_clearance(fasteners: list[dict[str, Any]]) -> dict[str, Any]:
    """审查装配紧固件（内六角/外六角螺栓）的径向套筒/侧壁防撞距与轴向装卸抽拔空间。"""
    if not isinstance(fasteners, list) or not fasteners:
        raise ValueError('请至少传入 1 条紧固件装机空间待检数据')

    items_out: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    for idx, raw in enumerate(fasteners, start=1):
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or f'紧固位#{idx}').strip()
        thd = str(raw.get('thread') or 'M8').strip().upper()
        if thd not in FASTENER_WRENCH_TABLE:
            raise ValueError(f"不支持的螺纹规格 {thd!r}，可选：{', '.join(FASTENER_WRENCH_TABLE)}")
        spec = FASTENER_WRENCH_TABLE[thd]
        btype = str(raw.get('bolt_type') or 'socket_head').strip().lower()
        bolt_len = float(raw.get('bolt_length_mm', 25.0))
        dist_wall = float(raw.get('distance_to_wall_mm', 15.0))
        axial_clr = float(raw['axial_clearance_mm']) if raw.get('axial_clearance_mm') is not None else None
        has_washer = bool(raw.get('has_washer', True))

        if btype in {'hex_bolt', 'hex', 'outer_hex'}:
            req_radial = round(0.5 * spec['socket_od'] + 2.5, 2)
            req_axial = round(bolt_len + 0.7 * spec['nom_d'] + 12.0, 1)
        else:
            # 内六角圆柱头螺钉需留内六角扳手直端插深 + 柱头高或套筒旋入空间
            req_radial = round(max(0.5 * spec['shcs_head_d'] + 3.0, 0.5 * spec['socket_od'] + 1.0), 2)
            req_axial = round(bolt_len + spec['shcs_head_h'] + max(10.0, spec['hex_key_arm'] * 0.4), 1)

        washer_min_r = round(0.5 * spec['washer_od'] + 0.5, 2)
        radial_ok = dist_wall >= req_radial
        washer_ok = (not has_washer) or (dist_wall >= washer_min_r)
        axial_ok = (axial_clr is None) or (axial_clr >= req_axial)

        if not washer_ok:
            findings.append({
                'severity': 'error',
                'code': 'washer_wall_interference',
                'name': name,
                'message': f"【垫圈撞边拦截】{name} ({thd}) 螺孔中心距侧壁/焊道仅 {dist_wall:g} mm < 平垫圈最小外半径要求 {washer_min_r:g} mm，平垫圈装不进去！",
            })
        elif not radial_ok:
            findings.append({
                'severity': 'error',
                'code': 'radial_wrench_clash',
                'name': name,
                'message': f"【扳手/套筒打架拦截】{name} ({thd} {btype}) 孔心距壁仅 {dist_wall:g} mm < 工具旋拧所需径向空间 {req_radial:g} mm，现场无法拧紧（需加高垫块/偏置孔位或改小号沉头螺钉）！",
            })

        if not axial_ok and axial_clr is not None:
            findings.append({
                'severity': 'error',
                'code': 'axial_extraction_blocked',
                'name': name,
                'message': f"【螺栓抽拔受阻】{name} ({thd}×{bolt_len:g}) 头部正上方净空仅 {axial_clr:g} mm < 穿入与扳手插拔所需 {req_axial:g} mm，结构遮挡导致螺钉穿不进去！",
            })

        items_out.append({
            'name': name,
            'thread': thd,
            'bolt_type': btype,
            'bolt_length_mm': bolt_len,
            'distance_to_wall_mm': dist_wall,
            'required_radial_mm': req_radial,
            'axial_clearance_mm': axial_clr,
            'required_axial_mm': req_axial,
            'passed': washer_ok and radial_ok and axial_ok,
        })

    error_count = sum(1 for f in findings if f['severity'] == 'error')
    return {
        'schema_version': 1,
        'kind': 'dfa_wrench_clearance_audit',
        'checked_count': len(items_out),
        'items': items_out,
        'findings': findings,
        'error_count': error_count,
        'warning_count': sum(1 for f in findings if f['severity'] == 'warning'),
        'passed': error_count == 0,
        'production_approved': False,
    }
