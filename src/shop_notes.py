"""Dimension/process reference accompanying a separate unmodified cutting DXF."""
import hashlib
import math
from pathlib import Path
from sheet_cad_delivery import audit_cutting_dxf


def write_shop_notes(path,*,cutting_dxf,expected_size_mm,thickness_mm,bend_count,factory_selection=None,pattern=None):
    if type(thickness_mm) not in (int,float) or not math.isfinite(thickness_mm) or thickness_mm<=0:raise ValueError('explicit positive thickness required')
    if type(bend_count) is not int or bend_count<0:raise ValueError('explicit bend count required')
    audit=audit_cutting_dxf(cutting_dxf,expected_size_mm=expected_size_mm)
    if audit['issues'] or not audit['numeric_scale_verified']:raise ValueError('DXF geometry, closure and numerical scale must pass before shop notes')
    lines=['尺寸与工艺说明参考稿 · 未批准生产',f'下料文件：{Path(cutting_dxf).name}',
        'SHA256：'+hashlib.sha256(Path(cutting_dxf).read_bytes()).hexdigest(),
        f'外形包围尺寸：{audit["size_mm"][0]:g} × {audit["size_mm"][1]:g} mm（不代替完整尺寸链）',
        f'板厚：{thickness_mm:g} mm','材料牌号、正式图号、公差：待工程确认',
        '切割仅使用 cutting/下料 DXF；带折弯线的 reference 文件不能直接用于切割。']
    if bend_count:
        if not factory_selection or factory_selection.get('status')!='ready':raise ValueError('confirmed factory deduction selection required')
        lines.extend([f'折弯数：{bend_count}；中心折弯线；每弯 BD：{factory_selection["deduction_mm"]:g} mm',
                      f'内圆角 R{factory_selection["radius_mm"]:g}；折弯角：{factory_selection["angle_degrees"]:g}°',
                      '已有展开毛坯不得再次扣除 BD。'])
    else:lines.append('本件无折弯，未应用折弯扣除。')
    if pattern:lines.append('原生孔阵列参数读回：'+str(pattern))
    lines.append('本文件为尺寸与工艺参考，仍需图纸、尺寸、公差及制造验收。')
    path=Path(path)
    if path.suffix.lower()!='.txt':raise ValueError('shop notes output must be TXT')
    with path.open('x',encoding='utf-8-sig') as stream:stream.write('\n'.join(lines)+'\n')
    return path
