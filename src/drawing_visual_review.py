# -*- coding: utf-8 -*-
"""图纸预览 PNG 与 DXF 确定性视觉自检引擎（分辨率/留白/裁剪/红线/文字重叠校验）。"""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
from typing import Any, Callable

from five_sheet_drawing import _est_text_width, _plain, validate_five_sheets_pack


def audit_preview_png(png_path: str | Path, *, require_red_bend_pixels: bool = False) -> dict[str, Any]:
    """Deterministically inspect a rendered preview PNG for resolution, content, border clipping & red bend lines."""
    from PIL import Image, ImageChops

    p = Path(png_path).expanduser().resolve(strict=True)
    with Image.open(p) as raw_img:
        rgb = raw_img.convert('RGB')

    width, height = rgb.size
    issues: list[str] = []
    if max(width, height) < 600 or min(width, height) < 150 or (width * height) < 200000:
        issues.append('resolution_too_small')

    nearest = getattr(Image, 'Resampling', Image).NEAREST
    sample = rgb.resize((min(32, width), min(32, height)), nearest)
    pixels = sample.get_flattened_data() if hasattr(sample, 'get_flattened_data') else sample.getdata()
    bg_rgb = Counter(pixels).most_common(1)[0][0]
    bg_img = Image.new('RGB', rgb.size, bg_rgb)
    diff = ImageChops.difference(rgb, bg_img)
    dr, dg, db = diff.split()
    fg_mask = ImageChops.lighter(ImageChops.lighter(dr, dg), db).point(lambda v: 255 if v > 24 else 0, mode='L')

    total_px = max(1, width * height)
    fg_pixels = int(fg_mask.histogram()[255])
    fg_ratio = fg_pixels / total_px
    if fg_ratio < 0.003:
        issues.append('blank_or_nearly_empty')

    # Outermost 2px border perimeter foreground ratio
    t = min(2, max(1, height // 4))
    s = min(2, max(1, width // 4))
    top_px = int(fg_mask.crop((0, 0, width, t)).histogram()[255])
    bot_px = int(fg_mask.crop((0, height - t, width, height)).histogram()[255])
    left_px = int(fg_mask.crop((0, t, s, max(t, height - t))).histogram()[255])
    right_px = int(fg_mask.crop((width - s, t, width, max(t, height - t))).histogram()[255])
    edge_total = max(1, (2 * t * width) + (2 * s * max(0, height - 2 * t)))
    edge_fg_ratio = (top_px + bot_px + left_px + right_px) / edge_total
    if edge_fg_ratio > 0.05:
        issues.append('possible_edge_clipping')

    r_band, g_band, b_band = rgb.split()
    red_ok = r_band.point(lambda v: 255 if v >= 160 else 0, mode='L')
    green_ok = g_band.point(lambda v: 255 if v <= 90 else 0, mode='L')
    blue_ok = b_band.point(lambda v: 255 if v <= 90 else 0, mode='L')
    red_mask = ImageChops.darker(ImageChops.darker(red_ok, green_ok), blue_ok)
    red_pixels = int(red_mask.histogram()[255])
    if require_red_bend_pixels and red_pixels == 0:
        issues.append('missing_visible_red_bend_lines')

    return {
        'path': str(p),
        'width': width,
        'height': height,
        'fg_ratio': round(fg_ratio, 4),
        'edge_fg_ratio': round(edge_fg_ratio, 4),
        'red_pixel_count': red_pixels,
        'issues': issues,
        'passed': len(issues) == 0,
    }


def _mtext_box(e: Any) -> tuple[float, float, float, float, str, float] | None:
    try:
        x, y = float(e.dxf.insert[0]), float(e.dxf.insert[1])
    except Exception:
        return None
    if not (38800.0 <= x <= 41350.0 and 3200.0 <= y <= 6200.0):
        return None
    txt = _plain(e.text).strip()
    if not txt:
        return None
    ch = float(getattr(e.dxf, 'char_height', 40.0) or 40.0)
    lines = txt.splitlines() or [txt]
    w = max(_est_text_width(line, ch) for line in lines)
    h = ch * 1.25 * len(lines)
    ap = int(getattr(e.dxf, 'attachment_point', 1) or 1)
    h_align = (ap - 1) % 3
    v_align = (ap - 1) // 3
    if h_align == 0:
        x0, x1 = x, x + w
    elif h_align == 1:
        x0, x1 = x - w / 2.0, x + w / 2.0
    else:
        x0, x1 = x - w, x
    if v_align == 0:
        y0, y1 = y - h, y
    elif v_align == 1:
        y0, y1 = y - h / 2.0, y + h / 2.0
    else:
        y0, y1 = y, y + h
    return (x0, y0, x1, y1, txt, h)


def _check_mtext_collisions(dxf_path: Path, sheet_name: str) -> list[dict[str, Any]]:
    import ezdxf

    if not dxf_path.is_file():
        return []
    doc = ezdxf.readfile(str(dxf_path))
    boxes: list[tuple[float, float, float, float, str, float]] = []
    for e in doc.modelspace().query('MTEXT'):
        box = _mtext_box(e)
        if box is not None:
            boxes.append(box)

    collisions: list[dict[str, Any]] = []
    for i in range(len(boxes)):
        ax0, ay0, ax1, ay1, atxt, ah = boxes[i]
        for j in range(i + 1, len(boxes)):
            bx0, by0, bx1, by1, btxt, bh = boxes[j]
            ox = min(ax1, bx1) - max(ax0, bx0)
            oy = min(ay1, by1) - max(ay0, by0)
            if ox > 25.0 and oy > 0.45 * min(ah, bh):
                collisions.append({
                    'sheet': sheet_name,
                    'text_a': atxt[:30],
                    'text_b': btxt[:30],
                    'overlap_x': round(ox, 1),
                    'overlap_y': round(oy, 1),
                })
    return collisions


def audit_five_sheets_visual(
    pack_dir: str | Path,
    *,
    vlm_reviewer: Callable[..., dict[str, Any]] | None = None,
    write_report: bool = True,
) -> dict[str, Any]:
    """Run deterministic DXF + rendered PNG visual audit on a generated five-sheets pack."""
    pack = Path(pack_dir).expanduser().resolve(strict=True)
    m_path = pack / 'five_sheets_manifest.json'
    if not m_path.is_file():
        raise FileNotFoundError(f'目录内缺少 five_sheets_manifest.json：{pack}')
    manifest = json.loads(m_path.read_text(encoding='utf-8-sig'))
    sheets = manifest.get('sheets') or ()
    dxf_val = validate_five_sheets_pack(sheets, manifest)

    require_live_red = (
        manifest.get('banjin_geometry_from_template') is False
        and int(((manifest.get('banjin_live_info') or {}).get('bend_lines_colored_red')) or 0) > 0
    )

    sheet_reports: list[dict[str, Any]] = []
    text_collisions: list[dict[str, Any]] = []
    for srow in sheets:
        if not isinstance(srow, dict):
            continue
        sname = str(srow.get('name') or '')
        png_raw = srow.get('preview_png')
        png_p = Path(str(png_raw)) if png_raw else (pack / f'{sname}_preview.png')
        if png_p.is_file():
            png_audit = audit_preview_png(
                png_p,
                require_red_bend_pixels=(sname == '钣金图' and require_live_red),
            )
            sheet_reports.append({'sheet': sname, **png_audit})
        else:
            sheet_reports.append({
                'sheet': sname,
                'path': str(png_p),
                'issues': ['missing_preview_png'],
                'passed': False,
            })

        if sname in ('明细图', '总图', '钣金图') and srow.get('path'):
            text_collisions.extend(_check_mtext_collisions(Path(str(srow['path'])), sname))

    if vlm_reviewer is not None:
        vlm_review = vlm_reviewer(pack, sheet_reports)
    else:
        vlm_review = {
            'status': 'skipped_no_vision_endpoint',
            'note': '未配置视觉大模型，已完成确定性像素与 DXF 几何核验',
        }

    passed_det = bool(dxf_val.get('passed')) and bool(sheet_reports) and all(s.get('passed') for s in sheet_reports) and not text_collisions
    report = {
        'schema_version': 1,
        'kind': 'drawing_visual_review',
        'target_kind': 'five_sheets',
        'pack_dir': str(pack),
        'passed_deterministic': passed_det,
        'status': 'review_required' if passed_det else 'needs_attention',
        'dxf_validation': dxf_val,
        'sheets': sheet_reports,
        'text_collisions': text_collisions,
        'vlm_review': vlm_review,
        'production_approved': False,
    }
    if write_report:
        (pack / 'visual_review_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def audit_laser_pack_visual(pack_dir: str | Path, *, write_report: bool = True) -> dict[str, Any]:
    """Run deterministic topology + preview PNG visual audit on a laser DXF export pack."""
    pack = Path(pack_dir).expanduser().resolve(strict=True)
    m_path = pack / 'laser_export_manifest.json'
    if not m_path.is_file():
        raise FileNotFoundError(f'目录内缺少 laser_export_manifest.json：{pack}')
    manifest = json.loads(m_path.read_text(encoding='utf-8-sig'))
    failed_parts = list(manifest.get('failed_parts') or ())

    parts_reports: list[dict[str, Any]] = []
    all_topo_ok = True
    all_png_ok = True
    for srow in manifest.get('sheet_parts') or ():
        if not isinstance(srow, dict):
            continue
        name = str(srow.get('name') or '')
        topo = ((srow.get('audit') or {}).get('topology') or {})
        topo_ok = bool(topo.get('verified')) and not topo.get('issues')
        if not topo_ok:
            all_topo_ok = False
        prev_rel = srow.get('preview_relpath')
        png_res = None
        if prev_rel and (pack / str(prev_rel)).is_file():
            png_res = audit_preview_png(pack / str(prev_rel))
            if not png_res['passed']:
                all_png_ok = False
        parts_reports.append({
            'name': name,
            'thickness_tag': srow.get('thickness_tag', ''),
            'topology_verified': topo_ok,
            'preview': png_res,
        })

    passed_det = bool(parts_reports) and not failed_parts and all_topo_ok and all_png_ok
    report = {
        'schema_version': 1,
        'kind': 'drawing_visual_review',
        'target_kind': 'laser_export',
        'pack_dir': str(pack),
        'passed_deterministic': passed_det,
        'status': 'review_required' if passed_det else 'needs_attention',
        'failed_parts': failed_parts,
        'parts': parts_reports,
        'vlm_review': {
            'status': 'skipped_no_vision_endpoint',
            'note': '已完成整机激光下料拓扑闭合与预览 PNG 像素核验',
        },
        'production_approved': False,
    }
    if write_report:
        (pack / 'visual_review_report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def audit_pack_visual_auto(
    pack_dir: str | Path,
    *,
    kind: str = 'auto',
    write_report: bool = True,
) -> dict[str, Any]:
    """Auto-detect manifest type inside ``pack_dir`` and run visual/geometric self-review."""
    pack = Path(pack_dir).expanduser().resolve(strict=True)
    mode = str(kind or 'auto').strip().lower()
    if mode == 'five_sheets' or (mode == 'auto' and (pack / 'five_sheets_manifest.json').is_file()):
        return audit_five_sheets_visual(pack, write_report=write_report)
    if mode == 'laser' or (mode == 'auto' and (pack / 'laser_export_manifest.json').is_file()):
        return audit_laser_pack_visual(pack, write_report=write_report)
    raise FileNotFoundError(f'目录下未找到 five_sheets_manifest.json 或 laser_export_manifest.json：{pack}')
