"""Read-only planar resize preview using the same transform as native jobs."""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path


def _hole_geometry_stats(drawing, outer_index: int) -> dict:
    from cad_analyzer import primitive_bounds
    from profile_selection import contained_hole_indices

    ox0, oy0, ox1, oy1 = primitive_bounds(drawing.profiles[outer_index])
    hole_idxs = contained_hole_indices(drawing.profiles, outer_index)
    circles = Counter()
    other_holes = 0
    centers: list[tuple[float, float]] = []
    min_edge_margin: float | None = None

    for hi in hole_idxs:
        hp = drawing.profiles[hi]
        hx0, hy0, hx1, hy1 = primitive_bounds(hp)
        cx, cy = (hx0 + hx1) * 0.5, (hy0 + hy1) * 0.5
        centers.append((cx, cy))
        margin = min(hx0 - ox0, ox1 - hx1, hy0 - oy0, oy1 - hy1)
        min_edge_margin = margin if min_edge_margin is None else min(min_edge_margin, margin)
        if hp.kind.upper() == 'CIRCLE' and hp.circle_radius is not None:
            circles[round(hp.circle_radius * 2.0, 6)] += 1
        else:
            other_holes += 1

    min_pitch: float | None = None
    for i in range(len(centers)):
        for j in range(i + 1, len(centers)):
            d = math.dist(centers[i], centers[j])
            if d > 1e-6:
                min_pitch = d if min_pitch is None else min(min_pitch, d)

    return {
        'total_count': len(hole_idxs),
        'circles': circles,
        'non_circle_count': other_holes,
        'min_pitch_mm': round(min_pitch, 4) if min_pitch is not None else None,
        'min_edge_margin_mm': round(min_edge_margin, 4) if min_edge_margin is not None else None,
    }


def preview_sheet_resize(values, preserve_holes=False):
    from cad_analyzer import analyze_cad_file, primitive_bounds
    from profile_selection import outermost_containing_profile_index
    from sw_tool_cli import scaled_sheet_analysis
    source=Path(values['source']).expanduser().resolve(strict=True)
    if source.suffix.lower()!='.dxf':raise ValueError('尺寸预览请使用DXF工作副本')
    try:profile=int(values['profile'])
    except (ValueError,TypeError):raise ValueError('请填写从1开始的轮廓编号') from None
    try:thickness=float(values['thickness'])
    except (ValueError,TypeError):raise ValueError('请填写有效板厚（mm）') from None
    if not math.isfinite(thickness) or thickness<=0:raise ValueError('请填写有效板厚（mm）')
    text=str(values.get('uniform_scale','')).strip()
    try:scale=float(text) if text else None
    except ValueError:raise ValueError('缩放倍数必须为正数，留空表示不变') from None
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    analysis=analyze_cad_file(source)
    if analysis.units_name!='Millimeters':raise ValueError('尺寸预览需要图纸单位明确为毫米')
    index=profile-1
    if not 0<=index<len(analysis.profiles):raise ValueError('轮廓序号超出范围')
    if outermost_containing_profile_index(analysis.profiles,index)!=index:raise ValueError('请选择零件外轮廓，而不是内部孔')
    transformed=scaled_sheet_analysis(analysis,profile=profile,scale=scale,preserve_holes=preserve_holes)
    def dimensions(drawing):
        x,y,X,Y=primitive_bounds(drawing.profiles[index]);return [round(X-x,4),round(Y-y,4)]
    original,target=dimensions(analysis),dimensions(transformed)
    orig_stats=_hole_geometry_stats(analysis, index)
    tgt_stats=_hole_geometry_stats(transformed, index)
    if tgt_stats['min_edge_margin_mm'] is not None and tgt_stats['min_edge_margin_mm'] <= 0.05:
        raise ValueError(f"缩放后孔槽距外边缘净距不足（{tgt_stats['min_edge_margin_mm']:g} mm），拒绝执行")
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise ValueError('图纸在预览期间发生变化，请重新预览')

    eff_scale = 1.0 if scale is None else scale
    is_unchanged = math.isclose(eff_scale, 1.0, abs_tol=1e-9)
    holes=tgt_stats['circles']
    orig_holes_str='、'.join(f'Φ{d:g}×{c}' for d,c in sorted(orig_stats['circles'].items())) or '无圆孔'
    tgt_holes_str='、'.join(f'Φ{d:g}×{c}' for d,c in sorted(holes.items())) or '无圆孔'

    diff_rows = [
        {
            'item': '平面外形 (W×H)',
            'original': f'{original[0]:g} × {original[1]:g} mm',
            'target': f'{target[0]:g} × {target[1]:g} mm',
            'rule': '原尺寸不变' if is_unchanged else f'按 {eff_scale:g} 倍等比例缩放',
        },
        {
            'item': '板厚 (t)',
            'original': f'{thickness:g} mm',
            'target': f'{thickness:g} mm',
            'rule': '固定不变（板厚绝不随平面比例缩放）',
        },
        {
            'item': '圆孔直径规格',
            'original': orig_holes_str,
            'target': tgt_holes_str,
            'rule': '保持孔槽规格不变' if (preserve_holes or is_unchanged) else f'随外形按 {eff_scale:g} 倍缩放',
        },
        {
            'item': '最小孔心距',
            'original': f"{orig_stats['min_pitch_mm']:g} mm" if orig_stats['min_pitch_mm'] is not None else '单孔/无孔',
            'target': f"{tgt_stats['min_pitch_mm']:g} mm" if tgt_stats['min_pitch_mm'] is not None else '单孔/无孔',
            'rule': '不变' if is_unchanged else f'孔心随外形按 {eff_scale:g} 倍移动',
        },
        {
            'item': '最小孔边端距',
            'original': f"{orig_stats['min_edge_margin_mm']:g} mm" if orig_stats['min_edge_margin_mm'] is not None else '无内孔',
            'target': f"{tgt_stats['min_edge_margin_mm']:g} mm" if tgt_stats['min_edge_margin_mm'] is not None else '无内孔',
            'rule': '保持不变' if is_unchanged else ('孔心缩放、孔径保持后重算端距' if preserve_holes else f'按 {eff_scale:g} 倍同比例变化'),
        },
        {
            'item': '内部孔槽总数',
            'original': f"{orig_stats['total_count']} 处",
            'target': f"{tgt_stats['total_count']} 处",
            'rule': '数量不变',
        },
    ]

    policy='圆孔孔径、已支持长圆槽规格保持；中心随外形缩放' if preserve_holes else '孔槽与外形同比例缩放' if scale is not None else '外形及孔槽尺寸不变'
    diff_text='\n'.join(f"• {r['item']}：{r['original']} → {r['target']}（{r['rule']}）" for r in diff_rows)
    description=(f'图中平面外形：{original[0]:g} × {original[1]:g} → {target[0]:g} × {target[1]:g} mm\n'
                 f'{policy}\n板厚：{thickness:g} mm，不随倍数变化\n'
                 f'--- 变更差分核对 ---\n{diff_text}')
    if holes:description+='\n目标圆孔：'+ '、'.join(f'Φ{diameter:g} × {count}' for diameter,count in sorted(holes.items()))
    description+='\n仅预览平面尺寸，未运行CAD；折弯成形、工艺及制造仍需核对。'
    preview_digest = hashlib.sha256(
        json.dumps(
            {
                'source_sha256': before,
                'profile': profile,
                'thickness_mm': thickness,
                'uniform_scale': scale,
                'preserve_holes': bool(preserve_holes),
                'target_size_mm': target,
            },
            sort_keys=True,
        ).encode('utf-8')
    ).hexdigest()
    return {'source':str(source),'source_sha256':before,'profile':profile,'original_size_mm':original,
            'target_size_mm':target,'thickness_mm':thickness,'uniform_scale':scale,
            'preserve_holes':bool(preserve_holes),'diff_rows':diff_rows,
            'hole_stats_before': {**orig_stats, 'circles': dict(orig_stats['circles'])},
            'hole_stats_after': {**tgt_stats, 'circles': dict(tgt_stats['circles'])},
            'preview_digest': preview_digest,
            'description':description,
            'cad_executed':False,'production_approved':False}
