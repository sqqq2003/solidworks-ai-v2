"""Read-only planar resize preview using the same transform as native jobs."""
from collections import Counter
import hashlib
import math
from pathlib import Path


def preview_sheet_resize(values, preserve_holes=False):
    from cad_analyzer import analyze_cad_file, primitive_bounds
    from profile_selection import contained_hole_indices, outermost_containing_profile_index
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
        x,y,X,Y=primitive_bounds(drawing.profiles[index]);return [X-x,Y-y]
    def circles(drawing):
        return Counter(round(drawing.profiles[i].circle_radius*2,6)
                       for i in contained_hole_indices(drawing.profiles,index)
                       if drawing.profiles[i].kind.upper()=='CIRCLE' and drawing.profiles[i].circle_radius is not None)
    original,target=dimensions(analysis),dimensions(transformed)
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise ValueError('图纸在预览期间发生变化，请重新预览')
    holes=circles(transformed)
    policy='圆孔孔径、已支持长圆槽规格保持；中心随外形缩放' if preserve_holes else '孔槽与外形同比例缩放' if scale is not None else '外形及孔槽尺寸不变'
    description=(f'图中平面外形：{original[0]:g} × {original[1]:g} → {target[0]:g} × {target[1]:g} mm\n'
                 f'{policy}\n板厚：{thickness:g} mm，不随倍数变化')
    if holes:description+='\n目标圆孔：'+ '、'.join(f'Φ{diameter:g} × {count}' for diameter,count in sorted(holes.items()))
    description+='\n仅预览平面尺寸，未运行CAD；折弯成形、工艺及制造仍需核对。'
    return {'source':str(source),'source_sha256':before,'profile':profile,'original_size_mm':original,
            'target_size_mm':target,'thickness_mm':thickness,'uniform_scale':scale,
            'preserve_holes':bool(preserve_holes),'description':description,
            'cad_executed':False,'production_approved':False}
