# -*- coding: utf-8 -*-
"""工程图关键尺寸自动气泡编号 (Ballooning) 与 FAI 首件检验表生成（严格只读源 DXF）。"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file

_SYM_TOL_RE = re.compile(r'[±]\s*(\d+(?:\.\d+)?)')
_ASYM_TOL_RE = re.compile(r'([+-]\d+(?:\.\d+)?)\s*/\s*([+-]?\d+(?:\.\d+)?)')
_ISO_ZONE_RE = re.compile(r'\b([A-Za-z]{1,2}\d{1,2})\b')
_THREAD_RE = re.compile(r'\bM\s*(\d{1,2})(?:\s*[×xX*]\s*(\d+(?:\.\d+)?))?\b', re.IGNORECASE)
_RA_RE = re.compile(r'\bRa\s*(\d+(?:\.\d+)?)\b', re.IGNORECASE)
_NUM_RE = re.compile(r'(?:Φ|%%C|R|C)?\s*(\d+(?:\.\d+)?)')
_GDT_SYMBOLS = ('⊥', '∥', '∠', '⌖', '◎', '↗', '⌰', '⌭', '⌒', '⌓', '⏤')


def parse_tolerance_callout(text: str, *, nominal: float | None = None) -> dict[str, Any]:
    """解析工程图尺寸文本中的名义值、对称/非对称公差、ISO 286 配合公差带、螺纹与粗糙度。"""
    raw = str(text or '').strip()
    clean = re.sub(r'\\[A-Za-z][^;]*;', ' ', raw).replace('%%c', 'Φ').replace('%%C', 'Φ').replace('%%p', '±').replace('%%P', '±')
    clean = re.sub(r'\s+', ' ', clean).strip()

    nom_val = float(nominal) if nominal is not None and math.isfinite(float(nominal)) else None
    if nom_val is None:
        m_num = _NUM_RE.search(clean)
        if m_num:
            try:
                nom_val = float(m_num.group(1))
            except ValueError:
                nom_val = None

    upper_tol: float | None = None
    lower_tol: float | None = None
    tol_source = 'general'
    feature_type = 'dimension'

    if _RA_RE.search(clean):
        m_ra = _RA_RE.search(clean)
        feature_type = 'roughness'
        upper_tol = float(m_ra.group(1)) if m_ra else None
        lower_tol = 0.0
        tol_source = 'surface_finish'
    elif _THREAD_RE.search(clean) and ('m' in clean.lower()) and ('mm' not in clean.lower()):
        feature_type = 'thread'
        tol_source = 'thread_gauge'
    elif any(sym in clean for sym in _GDT_SYMBOLS):
        feature_type = 'gdt'
        tol_source = 'geometric_tolerance'

    m_sym = _SYM_TOL_RE.search(clean)
    m_asym = _ASYM_TOL_RE.search(clean)
    if m_sym and feature_type != 'roughness':
        v = abs(float(m_sym.group(1)))
        upper_tol = v
        lower_tol = -v
        tol_source = 'explicit_symmetric'
    elif m_asym and feature_type != 'roughness':
        v1 = float(m_asym.group(1))
        v2 = float(m_asym.group(2))
        upper_tol = max(v1, v2)
        lower_tol = min(v1, v2)
        tol_source = 'explicit_asymmetric'
    elif nom_val is not None and nom_val > 0 and feature_type == 'dimension':
        m_iso = _ISO_ZONE_RE.search(clean)
        if m_iso:
            zone = m_iso.group(1)
            try:
                from iso_fit_tolerance import lookup_zone_deviations

                dev = lookup_zone_deviations(nom_val, zone)
                upper_tol = float(dev['upper_mm'])
                lower_tol = float(dev['lower_mm'])
                tol_source = f'ISO_{zone}'
            except Exception:
                pass

    # 若未写显式公差，对普通机械线性尺寸按 GB/T 1804-m 中等级给参考极限，标注未注公差参考
    if upper_tol is None and lower_tol is None and nom_val is not None and feature_type == 'dimension':
        if nom_val <= 6:
            d = 0.10
        elif nom_val <= 30:
            d = 0.20
        elif nom_val <= 120:
            d = 0.30
        elif nom_val <= 400:
            d = 0.50
        elif nom_val <= 1000:
            d = 0.80
        else:
            d = 1.20
        upper_tol = d
        lower_tol = -d
        tol_source = 'GBT1804-m'

    min_lim = round(nom_val + lower_tol, 4) if (nom_val is not None and lower_tol is not None) else None
    max_lim = round(nom_val + upper_tol, 4) if (nom_val is not None and upper_tol is not None) else None
    tol_band = round(upper_tol - lower_tol, 4) if (upper_tol is not None and lower_tol is not None) else None

    return {
        'callout_text': clean,
        'feature_type': feature_type,
        'nominal_mm': round(nom_val, 4) if nom_val is not None else None,
        'upper_tol_mm': round(upper_tol, 4) if upper_tol is not None else None,
        'lower_tol_mm': round(lower_tol, 4) if lower_tol is not None else None,
        'min_limit_mm': min_lim,
        'max_limit_mm': max_lim,
        'tol_band_mm': tol_band,
        'tolerance_source': tol_source,
    }


def suggest_inspection_gauge(
    feature_type: str,
    nominal_mm: float | None,
    tol_band_mm: float | None,
) -> str:
    """按特征类型、尺寸范围与公差带宽推荐外协来料首件检具。"""
    if feature_type == 'thread':
        return '螺纹塞规 / 通止环规'
    if feature_type == 'roughness':
        return '表面粗糙度仪 / 对比样块'
    if feature_type == 'gdt':
        return '大理石平台 + 百分表 / 三坐标(CMM)'
    band = tol_band_mm if tol_band_mm is not None else 0.5
    if band <= 0.025:
        return '三坐标(CMM) / 气动量仪'
    if band <= 0.08:
        return '外径千分尺 / 内径百分表'
    if nominal_mm is not None and nominal_mm > 500 and band >= 0.6:
        return '校准钢卷尺 / 长卡尺'
    if band <= 0.6:
        return '数显卡尺 (0.01mm)'
    return '通用游标卡尺 / 钢卷尺'


def _render_balloon_overlay_png(
    msp: Any,
    balloons: list[dict[str, Any]],
    png_path: Path,
) -> None:
    from PIL import Image, ImageDraw

    xs: list[float] = []
    ys: list[float] = []
    segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
    circles: list[tuple[float, float, float]] = []

    for ent in msp:
        et = ent.dxftype()
        if et == 'LINE':
            s, e = ent.dxf.start, ent.dxf.end
            segs.append(((float(s.x), float(s.y)), (float(e.x), float(e.y))))
            xs.extend((float(s.x), float(e.x)))
            ys.extend((float(s.y), float(e.y)))
        elif et == 'LWPOLYLINE':
            pts = [(float(p[0]), float(p[1])) for p in ent.get_points('xy')]
            for i in range(len(pts) - 1):
                segs.append((pts[i], pts[i + 1]))
            if ent.closed and len(pts) >= 3:
                segs.append((pts[-1], pts[0]))
            for px, py in pts:
                xs.append(px)
                ys.append(py)
        elif et == 'CIRCLE':
            c = ent.dxf.center
            r = float(ent.dxf.radius)
            circles.append((float(c.x), float(c.y), r))
            xs.extend((float(c.x) - r, float(c.x) + r))
            ys.extend((float(c.y) - r, float(c.y) + r))

    for b in balloons:
        if b.get('x') is not None and b.get('y') is not None:
            xs.append(float(b['x']))
            ys.append(float(b['y']))

    if not xs or not ys:
        xs, ys = [0.0, 100.0], [0.0, 100.0]

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    span_x = max(10.0, max_x - min_x)
    span_y = max(10.0, max_y - min_y)

    w_px, h_px = 1400, 960
    pad = 70
    scale = min((w_px - 2 * pad) / span_x, (h_px - 2 * pad) / span_y)

    def _to_px(x: float, y: float) -> tuple[float, float]:
        px = pad + (x - min_x) * scale
        py = h_px - pad - (y - min_y) * scale
        return px, py

    img = Image.new('RGB', (w_px, h_px), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    for p1, p2 in segs:
        draw.line([_to_px(*p1), _to_px(*p2)], fill=(35, 45, 60), width=2)
    for cx, cy, cr in circles:
        x0, y1 = _to_px(cx - cr, cy - cr)
        x1, y0 = _to_px(cx + cr, cy + cr)
        draw.ellipse([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], outline=(35, 45, 60), width=2)

    for b in balloons:
        bx, by = _to_px(float(b.get('x', min_x)), float(b.get('y', max_y)))
        r_px = 14
        draw.ellipse([bx - r_px, by - r_px, bx + r_px, by + r_px], fill=(220, 38, 38), outline=(153, 27, 27), width=2)
        lbl = str(b['balloon_no'])
        draw.text((bx - (4 if len(lbl) == 1 else 7), by - 6), lbl, fill=(255, 255, 255))

    img.save(str(png_path))


def _export_fai_table(
    rows: list[dict[str, Any]],
    out_dir: Path,
    stem: str,
    *,
    part_name: str,
    dwg_no: str,
) -> tuple[Path, str]:
    headers = [
        '气泡序号', '特征类别', '图纸标注文本', '名义值(mm)',
        '上公差(mm)', '下公差(mm)', '最小极限(mm)', '最大极限(mm)',
        '公差来源', '推荐检验量具', '首件实测值(填)', '判定(自动)',
    ]
    xlsx_path = out_dir / f'{stem}_FAI首件检验表.xlsx'
    try:
        import openpyxl
        from openpyxl.styles import Alignment, Font, PatternFill

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'FAI首件检验单'
        ws.append([f'首件检验单 (FAI) — 零件：{part_name or stem} · 图号：{dwg_no or "-"} · 注：production_approved = False'])
        ws.append(headers)

        hdr_fill = PatternFill('solid', fgColor='1E3A8A')
        hdr_font = Font(bold=True, color='FFFFFF')
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=2, column=col_idx)
            c.fill = hdr_fill
            c.font = hdr_font
            c.alignment = Alignment(horizontal='center')

        for r_idx, item in enumerate(rows, start=3):
            ok_formula = (
                f'=IF(K{r_idx}="","",IF(AND(K{r_idx}>=G{r_idx},K{r_idx}<=H{r_idx}),"OK","NG"))'
                if item.get('min_limit_mm') is not None and item.get('max_limit_mm') is not None
                else ''
            )
            ws.append([
                item['balloon_no'],
                item['feature_type'],
                item['callout_text'],
                item.get('nominal_mm'),
                item.get('upper_tol_mm'),
                item.get('lower_tol_mm'),
                item.get('min_limit_mm'),
                item.get('max_limit_mm'),
                item.get('tolerance_source'),
                item.get('suggested_gauge'),
                '',
                ok_formula,
            ])

        ws.freeze_panes = 'A3'
        for col_letter, width in (('A', 10), ('B', 12), ('C', 28), ('D', 12), ('E', 12), ('F', 12), ('G', 13), ('H', 13), ('I', 14), ('J', 24), ('K', 15), ('L', 12)):
            ws.column_dimensions[col_letter].width = width
        wb.save(str(xlsx_path))
        return xlsx_path, 'xlsx'
    except Exception:
        csv_path = out_dir / f'{stem}_FAI首件检验表.csv'
        with csv_path.open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(headers)
            for item in rows:
                writer.writerow([
                    item['balloon_no'],
                    item['feature_type'],
                    item['callout_text'],
                    item.get('nominal_mm', ''),
                    item.get('upper_tol_mm', ''),
                    item.get('lower_tol_mm', ''),
                    item.get('min_limit_mm', ''),
                    item.get('max_limit_mm', ''),
                    item.get('tolerance_source', ''),
                    item.get('suggested_gauge', ''),
                    '',
                    '',
                ])
        return csv_path, 'csv_fallback'


def generate_drawing_fai_package(
    dxf_path: str | Path,
    out_dir: str | Path,
    *,
    part_name: str = '',
    dwg_no: str = '',
    render_balloon_png: bool = True,
    export_excel: bool = True,
) -> dict[str, Any]:
    """只读提取工程图 DXF 中的标注尺寸与文字公差，自动打红圈气泡号并导出 FAI 首件检验表与气泡图纸（源 DXF 零改动）。"""
    import ezdxf

    src = Path(dxf_path).expanduser().resolve(strict=True)
    sha_before = digest_file(src)
    dst = Path(out_dir).expanduser().resolve()
    if dst == src.parent:
        raise ValueError('FAI 检验包输出目录不能与源 DXF 同一目录，必须输出至独立新目录')
    if dst.exists() and any(dst.iterdir()):
        raise ValueError(f'FAI 输出目录非空，为防覆盖旧版检验单请指定全新目录：{dst}')
    dst.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.readfile(str(src))
    msp = doc.modelspace()

    extracted: list[dict[str, Any]] = []
    for ent in msp:
        et = ent.dxftype()
        if et == 'DIMENSION':
            raw_txt = str(getattr(ent.dxf, 'text', '') or '').strip()
            meas = None
            try:
                meas = float(ent.get_measurement())
            except Exception:
                meas = None
            # 若用户图面文本为 "<>" 或空，使用实测名义尺寸
            disp_txt = raw_txt.replace('<>', f'{meas:g}') if (raw_txt and meas is not None) else (raw_txt or (f'{meas:g}' if meas is not None else ''))
            if not disp_txt:
                continue
            pt = getattr(ent.dxf, 'text_midpoint', None) or getattr(ent.dxf, 'defpoint', None)
            x = float(pt.x) if pt is not None else 0.0
            y = float(pt.y) if pt is not None else 0.0
            parsed = parse_tolerance_callout(disp_txt, nominal=meas)
            extracted.append({**parsed, 'x': round(x, 2), 'y': round(y, 2), 'source_entity': 'DIMENSION'})
        elif et in {'TEXT', 'MTEXT'}:
            txt = str(ent.dxf.text if et == 'TEXT' else ent.text or '').strip()
            if not txt:
                continue
            # 过滤纯标题栏文字，只保留含公差、螺纹、Φ、粗糙度、形位公差的检验标注
            has_tol_sig = any(tok in txt for tok in ('±', 'Φ', '%%C', '%%c', '%%p', '/', 'Ra', 'RA', *_GDT_SYMBOLS)) or bool(_THREAD_RE.search(txt)) or bool(_ISO_ZONE_RE.search(txt))
            if not has_tol_sig:
                continue
            ins = getattr(ent.dxf, 'insert', None)
            x = float(ins.x) if ins is not None else 0.0
            y = float(ins.y) if ins is not None else 0.0
            parsed = parse_tolerance_callout(txt)
            extracted.append({**parsed, 'x': round(x, 2), 'y': round(y, 2), 'source_entity': et})

    # 按自上而下、从左到右排列气泡编号
    extracted.sort(key=lambda r: (-round(r['y'] / 10.0), r['x']))
    items: list[dict[str, Any]] = []
    for idx, row in enumerate(extracted, start=1):
        gauge = suggest_inspection_gauge(row['feature_type'], row.get('nominal_mm'), row.get('tol_band_mm'))
        items.append({
            'balloon_no': idx,
            **row,
            'suggested_gauge': gauge,
        })

    stem = re.sub(r'[<>:"/\\|?*\s]+', '_', str(part_name or src.stem)).strip('._-') or 'FAI'
    balloon_png: str | None = None
    if render_balloon_png:
        png_p = dst / f'{stem}_FAI气泡图.png'
        _render_balloon_overlay_png(msp, items, png_p)
        balloon_png = str(png_p)

    table_path: str | None = None
    table_format = ''
    if export_excel:
        tp, fmt = _export_fai_table(items, dst, stem, part_name=part_name or src.stem, dwg_no=dwg_no)
        table_path = str(tp)
        table_format = fmt

    sha_after = digest_file(src)
    if sha_after != sha_before:
        raise RuntimeError('生成 FAI 首件检验包后源 DXF 哈希发生异常改变')

    manifest = {
        'schema_version': 1,
        'kind': 'drawing_fai_balloon_package',
        'source_dxf': str(src),
        'part_name': part_name or src.stem,
        'dwg_no': dwg_no,
        'out_dir': str(dst),
        'characteristic_count': len(items),
        'items': items,
        'balloon_png_path': balloon_png,
        'fai_table_path': table_path,
        'fai_table_format': table_format,
        'source_sha256': sha_after,
        'source_unchanged': True,
        'production_approved': False,
    }
    manifest_p = dst / 'fai_manifest.json'
    manifest_p.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_p)
    return manifest
