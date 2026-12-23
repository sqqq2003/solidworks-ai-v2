# -*- coding: utf-8 -*-
"""外部下载标准件（STEP/X_T/IGES/SLDASM/多实体SLDPRT）一键活动化改造器、极限配置生成、本地复用库与总装柔性切换。"""

from __future__ import annotations

from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import uuid
from typing import Any

from cad_checkpoint import digest_file

SUPPORTED_EXTERNAL_EXTENSIONS: frozenset[str] = frozenset({
    '.step', '.stp', '.igs', '.iges', '.x_t', '.x_b', '.sldasm', '.sldprt',
})

_MOVING_KEYWORDS: tuple[str, ...] = (
    'rod', 'piston', 'shaft', 'slider', 'carriage', 'block', 'runner', 'truck',
    'jaw', 'finger', 'arm', 'lever', 'door', 'leaf', 'blade', 'table', 'platen', 'yoke',
    '活塞', '活塞杆', '推杆', '动子', '滑块', '滑台', '工作台', '夹指', '夹爪',
    '摆臂', '摇臂', '活动页', '门页', '动页', '推板', '螺母', '杆端',
)

_FIXED_KEYWORDS: tuple[str, ...] = (
    'body', 'barrel', 'tube', 'housing', 'cylinder_body', 'rail', 'guide', 'track',
    'base', 'frame', 'mount', 'cover', 'endcap', 'head', 'stator', 'bracket', 'flange',
    '缸筒', '缸体', '导轨', '滑轨', '基座', '底座', '壳体', '本体', '定子', '固定', '端盖', '法兰',
)

_CYLINDER_HINTS = ('气缸', '无杆', '电缸', 'cylinder', 'sc', 'sda', 'mal', 'tn', 'mgpm', 'cxsm', 'cy3', 'my1b', 'cdj', 'cq2', 'acu')
_GUIDE_HINTS = ('导轨', '滑块', 'rail', 'guide', 'hgr', 'hgh', 'egr', 'egh', 'mgn', 'mgw', 'hiwin', 'ths', 'lm')
_ROTARY_HINTS = ('铰链', '合页', '夹爪', '手指', '摆动', '旋转', 'hinge', 'clamp', 'gripper', 'rotary', 'msq', 'mhf', 'mhz')

_STROKE_RE = re.compile(
    r'(?:sc|sda|mal|tn|mgpm|mgpl|cxsm|cdq2|cq2|cy3r|cy3b|my1b|cjp|mi|ma|si|su)\s*\d+[a-z]?\s*[-_xX×*]\s*(\d{2,4})'
    r'|行程\s*[:=]?\s*(\d{1,4})'
    r'|stroke\s*[-_:=]?\s*(\d{1,4})',
    re.IGNORECASE,
)

# SolidWorks 基准面中英文名称候选（保证导入 STEP 零件 100% 稳定选面，不依赖易碎拓扑面 ID）
_PLANE_CANDIDATES_BY_NORMAL: dict[str, tuple[str, ...]] = {
    'X': ('Right Plane', '右视基准面', 'Right'),
    'Y': ('Top Plane', '上视基准面', 'Top'),
    'Z': ('Front Plane', '前视基准面', 'Front'),
}

_ORTHO_AXES: dict[str, tuple[str, str]] = {
    'X': ('Y', 'Z'),
    'Y': ('X', 'Z'),
    'Z': ('X', 'Y'),
}


def default_mobilized_library_dir() -> Path:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    root = Path(base) if base else Path.home()
    return root / 'SolidWorksAI' / 'mobilized-standard-parts'


def infer_motion_axis_from_items(items: list[dict[str, Any]]) -> str:
    """根据所有子件/实体的 3D 包围盒主伸展方向推断最可能的运动轴（X / Y / Z）。"""
    xs: list[float] = []
    ys: list[float] = []
    zs: list[float] = []
    for it in items or ():
        bb = it.get('bbox_mm')
        if isinstance(bb, (list, tuple)) and len(bb) == 6:
            xs.extend((float(bb[0]), float(bb[3])))
            ys.extend((float(bb[1]), float(bb[4])))
            zs.extend((float(bb[2]), float(bb[5])))
    if not xs:
        return 'Z'
    dx = max(xs) - min(xs)
    dy = max(ys) - min(ys)
    dz = max(zs) - min(zs)
    best = max((dx, 'X'), (dy, 'Y'), (dz, 'Z'), key=lambda p: p[0])
    return best[1] if best[0] > 1e-3 else 'Z'


def infer_preset_and_stroke(filename_or_name: str, items: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """根据标准件名称与子件包围盒自动推测运动类型（直线/旋转）、默认分类与推荐行程。"""
    low = str(filename_or_name or '').casefold()
    preset = 'cylinder_linear'
    motion_type = 'linear'
    category = '气缸'
    default_travel = 50.0

    if any(k in low for k in _ROTARY_HINTS):
        preset = 'rotary_hinge'
        motion_type = 'rotary'
        category = '铰链/摆动件'
        default_travel = 90.0
    elif any(k in low for k in _GUIDE_HINTS):
        preset = 'linear_guide'
        motion_type = 'linear'
        category = '直线导轨滑块'
        default_travel = 200.0
    elif any(k in low for k in _CYLINDER_HINTS):
        preset = 'cylinder_linear'
        motion_type = 'linear'
        category = '气缸'
        default_travel = 100.0

    m = _STROKE_RE.search(str(filename_or_name or ''))
    if m and motion_type == 'linear':
        raw_num = m.group(1) or m.group(2) or m.group(3)
        if raw_num:
            val = float(raw_num)
            if 5.0 <= val <= 3000.0:
                default_travel = val

    axis = infer_motion_axis_from_items(items or [])
    # 若为导轨滑块且拿到了导轨与滑块包围盒，自动用「导轨长 - 滑块长 - 10」估算有效滑行行程
    if preset == 'linear_guide' and items and not m:
        axis_idx = {'X': 0, 'Y': 1, 'Z': 2}[axis]
        spans = []
        for it in items:
            bb = it.get('bbox_mm')
            if isinstance(bb, (list, tuple)) and len(bb) == 6:
                spans.append(abs(float(bb[axis_idx + 3]) - float(bb[axis_idx])))
        if len(spans) >= 2:
            rail_len = max(spans)
            blk_len = min(spans)
            if rail_len - blk_len >= 15.0:
                default_travel = round(max(10.0, rail_len - blk_len - 10.0), 1)

    return {
        'recommended_preset': preset,
        'motion_type': motion_type,
        'category': category,
        'recommended_axis': axis,
        'recommended_min_travel': 0.0,
        'recommended_max_travel': default_travel,
    }


def classify_part_components(
    raw_items: list[dict[str, Any]],
    *,
    preset: str = 'cylinder_linear',
) -> list[dict[str, Any]]:
    """对导入的实体或子零件执行「定子(fixed) vs 动子(moving)」智能初判，并保留人工勾选调整空间。"""
    classified: list[dict[str, Any]] = []
    for idx, raw in enumerate(raw_items, start=1):
        name = str(raw.get('name') or f'Body_{idx}').strip()
        low = name.casefold()
        bb = raw.get('bbox_mm')
        vol_est = None
        if isinstance(bb, (list, tuple)) and len(bb) == 6:
            vol_est = max(0.0, (float(bb[3]) - float(bb[0])) * (float(bb[4]) - float(bb[1])) * (float(bb[5]) - float(bb[2])))

        role = ''
        reason = ''
        if any(k in low for k in _MOVING_KEYWORDS):
            role = 'moving'
            reason = '名称命中活动件词条（活塞杆/滑块/动页/夹指等）'
        elif any(k in low for k in _FIXED_KEYWORDS):
            role = 'fixed'
            reason = '名称命中固定件词条（缸筒/导轨/基座/端盖等）'

        classified.append({
            'index': idx,
            'name': name,
            'kind': str(raw.get('kind') or 'component'),
            'bbox_mm': list(bb) if isinstance(bb, (list, tuple)) and len(bb) == 6 else None,
            'bbox_volume_mm3': round(vol_est, 1) if vol_est is not None else None,
            'is_fixed_in_cad': bool(raw.get('is_fixed_in_cad', True)),
            'role': role,
            'reason': reason,
        })

    undecided = [c for c in classified if not c['role']]
    if undecided and len(classified) >= 2:
        has_fixed = any(c['role'] == 'fixed' for c in classified)
        has_moving = any(c['role'] == 'moving' for c in classified)
        if not has_fixed and not has_moving:
            ranked = sorted(
                classified,
                key=lambda c: (c['bbox_volume_mm3'] if c['bbox_volume_mm3'] is not None else -c['index']),
                reverse=True,
            )
            ranked[0]['role'] = 'fixed'
            ranked[0]['reason'] = '包围盒体积最大，初判为固定基体（可手动切换）'
            for other in ranked[1:]:
                other['role'] = 'moving'
                other['reason'] = '初判为活动执行件（可手动勾选调整）'
        elif not has_moving:
            smallest = min(
                undecided,
                key=lambda c: (c['bbox_volume_mm3'] if c['bbox_volume_mm3'] is not None else float('inf')),
            )
            smallest['role'] = 'moving'
            smallest['reason'] = '其余件均判为固定体，按较小体积初判为活动件'
            for c in undecided:
                if not c['role']:
                    c['role'] = 'fixed'
                    c['reason'] = '默认归入固定组'
        else:
            for c in undecided:
                c['role'] = 'fixed'
                c['reason'] = '未命中活动关键词，默认归入固定组'
    elif len(classified) == 1 and not classified[0]['role']:
        classified[0]['role'] = 'fixed'
        classified[0]['reason'] = '仅检测到 1 个单一实体（厂商合并成死块，无法直接拆动）'

    return classified


def _extract_raw_items_from_doc(raw_doc: Any, model: Any, module: Any, sw: Any) -> tuple[str, list[dict[str, Any]]]:
    """从已打开的装配体或多实体零件抽取组件/实体包围盒清单。"""
    doc_type = int(sw._com_read(model, 'GetType') or 1)
    items_found: list[dict[str, Any]] = []
    if doc_type == 2:
        asm = sw._as_interface(module, raw_doc, 'IAssemblyDoc')
        for raw_c in list(asm.GetComponents(True) or ()):
            comp = sw._as_interface(module, raw_c, 'IComponent2')
            try:
                if bool(comp.IsSuppressed()):
                    continue
            except Exception:
                continue
            cname = str(sw._com_read(comp, 'Name2') or '').strip()
            bb = _safe_box_mm(comp, 'GetBox', (False, False))
            is_fix = False
            try:
                is_fix = bool(comp.IsFixed())
            except Exception:
                is_fix = True
            items_found.append({
                'name': cname,
                'kind': 'component',
                'bbox_mm': bb,
                'is_fixed_in_cad': is_fix,
            })
        return 'assembly', items_found
    part = sw._as_interface(module, raw_doc, 'IPartDoc')
    for idx, raw_b in enumerate(list(part.GetBodies2(0, True) or ()), start=1):
        body = sw._as_interface(module, raw_b, 'IBody2')
        bname = str(sw._com_read(body, 'Name') or f'SolidBody_{idx}').strip()
        bb = _safe_box_mm(body, 'GetBodyBox', ())
        items_found.append({
            'name': bname,
            'kind': 'solid_body',
            'bbox_mm': bb,
            'is_fixed_in_cad': True,
        })
    return 'multibody_part', items_found


def scan_external_standard_part(
    source_path: str | Path | None,
    *,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """只读扫描下载的 STEP/X_T/IGES/SLDASM/SLDPRT，识别子件或实体、自动初判定子/动子与运动轴（源件零改动）。"""
    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        src_p = Path(source_path).expanduser().resolve() if source_path and Path(source_path).is_file() else None
        sha = digest_file(src_p) if src_p else str(fx.get('source_sha256') or '')
        display_name = str(fx.get('name') or (src_p.stem if src_p else '外购标准件'))
        source_kind = str(fx.get('source_kind') or 'assembly')
        has_3di = bool(fx.get('has_3d_interconnect', False))
        raw_items = list(fx.get('items') or ())
        inferred = infer_preset_and_stroke(display_name, raw_items)
        classified = classify_part_components(raw_items, preset=inferred['recommended_preset'])
        can_mobilize = len(classified) >= 2
        warnings: list[str] = []
        if has_3di:
            warnings.append('检测到 3D Interconnect 外部链接锁，活动化改造时将自动断开链接后重建配合。')
        if not can_mobilize:
            warnings.append('该下载件仅包含 1 个融合实体，厂商已将定子与动子布尔合并；建议从官网下载「多实体/装配体版 STEP」或在 SolidWorks 中先用分割特征拆分。')
        return {
            'schema_version': 1,
            'kind': 'standard_part_scan',
            'mode': 'offline_fixture',
            'source_path': str(src_p or source_path or ''),
            'name': display_name,
            'source_kind': source_kind if can_mobilize else 'single_body_warning',
            'has_3d_interconnect': has_3di,
            'can_mobilize': can_mobilize,
            'item_count': len(classified),
            'items': classified,
            **inferred,
            'warnings': warnings,
            'source_sha256': sha,
            'source_unchanged': True,
            'production_approved': False,
        }

    if not source_path or not sw_exe:
        raise ValueError('实机扫描外部标准件需要提供模型路径 source_path 与 SolidWorks 路径 sw_exe')
    src = Path(source_path).expanduser().resolve(strict=True)
    if src.suffix.casefold() not in SUPPORTED_EXTERNAL_EXTENSIONS:
        raise ValueError(f"不支持的文件格式 {src.suffix}，支持：{', '.join(sorted(SUPPORTED_EXTERNAL_EXTENSIONS))}")
    sha_before = digest_file(src)
    sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)

    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    def _sta_scan() -> tuple[str, bool, list[dict[str, Any]]]:
        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)

            raw_doc = _open_or_import_doc(app, module, src)
            if raw_doc is None:
                raise RuntimeError(f'无法在 SolidWorks 中打开或导入标准件：{src}')
            model = sw._as_interface(module, raw_doc, 'IModelDoc2')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(raw_doc))
            try:
                has_3di = _detect_3d_interconnect(model, module)
                src_kind_local, items_found = _extract_raw_items_from_doc(raw_doc, model, module, sw)
                return src_kind_local, has_3di, items_found
            finally:
                close_owned_document(lease, app, title)

    src_kind, has_3di, raw_items = run_on_task_sta(_sta_scan, timeout=300, task_name='scan-external-std-part')
    if digest_file(src) != sha_before:
        raise RuntimeError('只读扫描外部标准件期间检测到源文件异常变化')

    inferred = infer_preset_and_stroke(src.stem, raw_items)
    classified = classify_part_components(raw_items, preset=inferred['recommended_preset'])
    can_mobilize = len(classified) >= 2
    warnings: list[str] = []
    if has_3di:
        warnings.append('检测到 3D Interconnect 外部链接锁，执行活动化改造时将自动断开链接。')
    if not can_mobilize:
        warnings.append('该下载件仅包含 1 个实体，定子与动子被厂商合并成死块；请下载多实体/装配体版 STEP 或先分割实体。')

    return {
        'schema_version': 1,
        'kind': 'standard_part_scan',
        'mode': 'live_solidworks',
        'source_path': str(src),
        'name': src.stem,
        'source_kind': src_kind if can_mobilize else 'single_body_warning',
        'has_3d_interconnect': has_3di,
        'can_mobilize': can_mobilize,
        'item_count': len(classified),
        'items': classified,
        **inferred,
        'warnings': warnings,
        'source_sha256': sha_before,
        'source_unchanged': True,
        'production_approved': False,
    }


def _open_or_import_doc(app: Any, module: Any, src: Path) -> Any:
    ext = src.suffix.casefold()
    if ext == '.sldasm':
        res = app.OpenDoc6(str(src), 2, 3, '', 0, 0)
        return res[0] if isinstance(res, tuple) else res
    if ext == '.sldprt':
        res = app.OpenDoc6(str(src), 1, 3, '', 0, 0)
        return res[0] if isinstance(res, tuple) else res
    try:
        imp_data = app.GetImportFileData(str(src))
    except Exception:
        imp_data = None
    res = app.LoadFile4(str(src), 'r', imp_data, 0)
    return res[0] if isinstance(res, tuple) else res


def _detect_3d_interconnect(model: Any, module: Any) -> bool:
    import solidworks_generator as sw

    feat = sw._com_read(model, 'FirstFeature')
    steps = 0
    while feat is not None and steps < 256:
        steps += 1
        f = sw._as_interface(module, feat, 'IFeature')
        try:
            if bool(f.Is3rdPartyNativeCADFeature()):
                return True
        except Exception:
            pass
        ftype = str(sw._com_read(f, 'GetTypeName2') or '').casefold()
        if '3dinterconnect' in ftype or ('imported' in ftype and 'link' in ftype):
            return True
        feat = sw._com_read(f, 'GetNextFeature')
    return False


def _break_3d_interconnect_links(model: Any, module: Any) -> int:
    import solidworks_generator as sw

    broken = 0
    feat = sw._com_read(model, 'FirstFeature')
    steps = 0
    while feat is not None and steps < 256:
        steps += 1
        f = sw._as_interface(module, feat, 'IFeature')
        try:
            if hasattr(f, 'Is3rdPartyNativeCADFeature') and bool(f.Is3rdPartyNativeCADFeature()):
                f.BreakLink(True, True)
                broken += 1
        except Exception:
            pass
        feat = sw._com_read(f, 'GetNextFeature')
    return broken


def _safe_box_mm(obj: Any, method_name: str, args: tuple[Any, ...]) -> list[float] | None:
    try:
        fn = getattr(obj, method_name)
        raw = fn(*args) if args else fn()
        if isinstance(raw, (list, tuple)) and len(raw) >= 6:
            return [round(float(v) * 1000.0, 2) for v in raw[:6]]
    except Exception:
        return None
    return None


def _build_mobilization_blueprint(
    *,
    name: str,
    motion_type: str,
    axis: str,
    min_travel: float,
    max_travel: float,
    flip_direction: bool,
    fixed_items: list[str],
    moving_items: list[str],
    model_code: str,
    brand: str,
    category: str,
    create_configurations: bool,
) -> dict[str, Any]:
    mtype = str(motion_type or 'linear').strip().lower()
    if mtype not in {'linear', 'rotary'}:
        raise ValueError(f'不支持的运动类型：{motion_type!r}（仅支持 linear / rotary）')
    ax = str(axis or 'Z').strip().upper()
    if ax not in {'X', 'Y', 'Z'}:
        raise ValueError(f'运动轴必须为 X / Y / Z，收到：{axis!r}')
    lo = float(min_travel)
    hi = float(max_travel)
    if not (math.isfinite(lo) and math.isfinite(hi)) or hi <= lo:
        raise ValueError(f'运动极限范围非法：下限 {lo:g} 必须小于上限 {hi:g}')
    if not fixed_items or not moving_items:
        raise ValueError('固定组（定子）与活动组（动子）均必须至少包含 1 个子件或实体')
    overlap = set(fixed_items) & set(moving_items)
    if overlap:
        raise ValueError(f"同一实体/子件不能同时属于定子与动子：{', '.join(sorted(overlap))}")

    mid = round(0.5 * (lo + hi), 2)
    unit = 'mm' if mtype == 'linear' else 'deg'
    ortho1, ortho2 = _ORTHO_AXES[ax]

    if mtype == 'linear':
        mates = [
            {'name': f'防偏转导向_{ortho1}面重合', 'type': 'coincident', 'plane_normal': ortho1},
            {'name': f'防偏转导向_{ortho2}面重合', 'type': 'coincident', 'plane_normal': ortho2},
            {
                'name': f'自由拖动极限行程_{lo:g}_{hi:g}mm',
                'type': 'limit_distance',
                'plane_normal': ax,
                'min_mm': lo,
                'max_mm': hi,
                'flip': bool(flip_direction),
            },
        ]
        configs = (
            [
                {'name': '默认_自由拖动', 'mode': 'limit_free', 'position': lo, 'unit': unit},
                {'name': f'缩回_{lo:g}mm', 'mode': 'fixed_position', 'position': lo, 'unit': unit},
                {'name': f'中位_{mid:g}mm', 'mode': 'fixed_position', 'position': mid, 'unit': unit},
                {'name': f'伸出_{hi:g}mm', 'mode': 'fixed_position', 'position': hi, 'unit': unit},
            ]
            if create_configurations
            else [{'name': '默认_自由拖动', 'mode': 'limit_free', 'position': lo, 'unit': unit}]
        )
    else:
        mates = [
            {'name': f'转轴同轴_{ax}轴', 'type': 'concentric', 'axis': ax},
            {'name': f'轴向限位_{ax}面重合', 'type': 'coincident', 'plane_normal': ax},
            {
                'name': f'自由摆动极限角度_{lo:g}_{hi:g}deg',
                'type': 'limit_angle',
                'plane_normal': ortho1,
                'min_deg': lo,
                'max_deg': hi,
                'flip': bool(flip_direction),
            },
        ]
        configs = (
            [
                {'name': '默认_自由拖动', 'mode': 'limit_free', 'position': lo, 'unit': unit},
                {'name': f'闭合_{lo:g}deg', 'mode': 'fixed_position', 'position': lo, 'unit': unit},
                {'name': f'半开_{mid:g}deg', 'mode': 'fixed_position', 'position': mid, 'unit': unit},
                {'name': f'全开_{hi:g}deg', 'mode': 'fixed_position', 'position': hi, 'unit': unit},
            ]
            if create_configurations
            else [{'name': '默认_自由拖动', 'mode': 'limit_free', 'position': lo, 'unit': unit}]
        )

    clean_model = str(model_code or name).strip()
    clean_brand = str(brand or '外购标准件').strip()
    clean_cat = str(category or ('气缸' if mtype == 'linear' else '铰链/摆动件')).strip()
    custom_props = {
        '备注': '外购件',
        '零件类别': '可动外购标准件',
        '品牌': clean_brand,
        '型号': clean_model,
        '类型': clean_cat,
        '运动行程': f'{lo:g}~{hi:g}{unit} ({ax}轴)',
    }
    return {
        'motion_type': mtype,
        'axis': ax,
        'min_travel': lo,
        'max_travel': hi,
        'unit': unit,
        'flip_direction': bool(flip_direction),
        'fixed_items': list(fixed_items),
        'moving_items': list(moving_items),
        'mates': mates,
        'configurations': configs,
        'custom_properties': custom_props,
        'bom_row': {
            'name': f'{clean_cat}（可动模型）',
            'spec': f'{clean_brand} {clean_model} (行程{lo:g}~{hi:g}{unit})'.strip(),
            'qty': 1,
            'remark': '外购件',
        },
    }


def _ensure_isolated_out_dir(out_dir: str | Path, source_path: Path | None) -> Path:
    dst = Path(out_dir).expanduser().resolve()
    if source_path is not None and dst == source_path.parent:
        raise ValueError('可动标准件输出目录严禁与下载源文件同目录，必须使用独立新目录')
    if dst.exists() and any(dst.iterdir()):
        raise ValueError(f'目标输出目录非空，为防覆盖已有模型请指定全新目录：{dst}')
    dst.mkdir(parents=True, exist_ok=True)
    return dst


def mobilize_standard_part(
    source_path: str | Path | None,
    out_dir: str | Path,
    *,
    motion_type: str = 'linear',
    axis: str = 'Z',
    min_travel: float = 0.0,
    max_travel: float = 100.0,
    flip_direction: bool = False,
    fixed_items: list[str] | None = None,
    moving_items: list[str] | None = None,
    model_code: str = '',
    brand: str = '',
    category: str = '气缸',
    create_configurations: bool = True,
    save_to_library: bool = False,
    library_dir: str | Path | None = None,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """将下载的外部死块标准件改造为带极限限位配合 + 缩回/中位/伸出多配置 + 标准外购属性的可动 .SLDASM。"""
    src_obj = Path(source_path).expanduser().resolve() if source_path and Path(source_path).is_file() else None
    sha_before = digest_file(src_obj) if src_obj else ''

    scan_res: dict[str, Any] | None = None
    if offline_fixture is not None and (not fixed_items or not moving_items):
        scan_res = scan_external_standard_part(
            source_path,
            sw_exe=sw_exe,
            reuse_existing=reuse_existing,
            offline_fixture=offline_fixture,
        )
        if not scan_res['can_mobilize']:
            raise ValueError('该标准件仅含单个实体无法自动拆动，请先获取多实体/装配体版 STEP 或手动拆分实体')
        fixed_items = [it['name'] for it in scan_res['items'] if it['role'] == 'fixed']
        moving_items = [it['name'] for it in scan_res['items'] if it['role'] == 'moving']

    base_name = (
        str(model_code).strip()
        or (scan_res['name'] if scan_res else '')
        or (src_obj.stem if src_obj else '可动标准件')
    )
    safe_stem = re.sub(r'[<>:"/\\|?*\s]+', '_', base_name).strip('._-') or 'mobilized_std_part'

    dst = _ensure_isolated_out_dir(out_dir, src_obj)
    asm_out = dst / f'{safe_stem}_可动标准件.SLDASM'

    if offline_fixture is not None:
        blueprint = _build_mobilization_blueprint(
            name=base_name,
            motion_type=motion_type,
            axis=axis,
            min_travel=min_travel,
            max_travel=max_travel,
            flip_direction=flip_direction,
            fixed_items=list(fixed_items or ()),
            moving_items=list(moving_items or ()),
            model_code=model_code or base_name,
            brand=brand,
            category=category,
            create_configurations=create_configurations,
        )
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        src_kind = str(fx.get('source_kind') or 'multibody_part')
        generated_files: list[str] = []
        if src_kind == 'multibody_part':
            stator_p = dst / f'{safe_stem}_定子固定组.SLDPRT'
            mover_p = dst / f'{safe_stem}_动子活动组.SLDPRT'
            stator_p.write_text(f'OFFLINE_STUB_STATOR:{json.dumps(blueprint["fixed_items"], ensure_ascii=False)}\n', encoding='utf-8')
            mover_p.write_text(f'OFFLINE_STUB_MOVER:{json.dumps(blueprint["moving_items"], ensure_ascii=False)}\n', encoding='utf-8')
            generated_files.extend((str(stator_p), str(mover_p)))
        asm_out.write_text(
            json.dumps({'stub': 'mobilized_sldasm', 'blueprint': blueprint}, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        generated_files.append(str(asm_out))

        if src_obj and digest_file(src_obj) != sha_before:
            raise RuntimeError('改造后检测到下载源文件 SHA256 异常变动')

        result: dict[str, Any] = {
            'schema_version': 1,
            'kind': 'standard_part_mobilization',
            'mode': 'offline_fixture',
            'source_path': str(src_obj or source_path or ''),
            'source_kind': src_kind,
            'out_dir': str(dst),
            'output_assembly_path': str(asm_out),
            'generated_files': generated_files,
            'links_broken_count': 1 if fx.get('has_3d_interconnect') else 0,
            'subassembly_default_flexible_ready': True,
            'blueprint': blueprint,
            'source_unchanged': True,
            'production_approved': False,
        }
    else:
        if not src_obj or not sw_exe:
            raise ValueError('实机执行外部标准件活动化需要提供源文件 source_path 与 SolidWorks 路径 sw_exe')
        sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)
        blueprint: dict[str, Any] | None = None
        if fixed_items and moving_items:
            blueprint = _build_mobilization_blueprint(
                name=base_name,
                motion_type=motion_type,
                axis=axis,
                min_travel=min_travel,
                max_travel=max_travel,
                flip_direction=flip_direction,
                fixed_items=list(fixed_items),
                moving_items=list(moving_items),
                model_code=model_code or base_name,
                brand=brand,
                category=category,
                create_configurations=create_configurations,
            )
        blueprint_params = {
            'name': base_name,
            'motion_type': motion_type,
            'axis': axis,
            'min_travel': min_travel,
            'max_travel': max_travel,
            'flip_direction': flip_direction,
            'fixed_items': list(fixed_items or ()),
            'moving_items': list(moving_items or ()),
            'model_code': model_code or base_name,
            'brand': brand,
            'category': category,
            'create_configurations': create_configurations,
        }
        live_info = _execute_live_mobilization(
            src_obj,
            dst,
            safe_stem,
            asm_out,
            blueprint,
            sw_exe_path,
            reuse_existing,
            blueprint_params=blueprint_params,
        )
        blueprint = live_info.pop('blueprint', blueprint)
        if digest_file(src_obj) != sha_before:
            raise RuntimeError('实机活动化后检测到下载源文件 SHA256 异常变动')
        result = {
            'schema_version': 1,
            'kind': 'standard_part_mobilization',
            'mode': 'live_solidworks',
            'source_path': str(src_obj),
            'out_dir': str(dst),
            'output_assembly_path': str(asm_out),
            'subassembly_default_flexible_ready': True,
            'blueprint': blueprint,
            'source_unchanged': True,
            'production_approved': False,
            **live_info,
        }

    manifest_path = dst / 'mobilized_standard_part.json'
    manifest_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    result['manifest_path'] = str(manifest_path)

    if save_to_library:
        lib_entry = register_to_mobilized_library(result, library_dir=library_dir)
        result['library_entry'] = lib_entry
    return result


def _resolve_plane_selection_name(model: Any, comp_name: str, asm_title: str, plane_normal: str) -> str | None:
    """用非追加(append=False)模式逐一探测组件基准面完整选择名，避免失败的 SelectByID2(0,0,0,append=True) 污染选集。"""
    title_variants: list[str] = []
    stem = Path(asm_title).stem
    for candidate in (stem, asm_title):
        if candidate and candidate not in title_variants:
            title_variants.append(candidate)
    for tv in title_variants:
        for p_label in _PLANE_CANDIDATES_BY_NORMAL[plane_normal]:
            full_sel = f'{p_label}@{comp_name}@{tv}'
            try:
                model.ClearSelection2(True)
                if bool(model.Extension.SelectByID2(full_sel, 'PLANE', 0.0, 0.0, 0.0, False, 1, None, 0)):
                    return full_sel
            except Exception:
                continue
    return None


def _select_plane_in_component(model: Any, comp_name: str, asm_title: str, plane_normal: str, *, append: bool) -> bool:
    if not append:
        return _resolve_plane_selection_name(model, comp_name, asm_title, plane_normal) is not None
    title_variants: list[str] = []
    stem = Path(asm_title).stem
    for candidate in (stem, asm_title):
        if candidate and candidate not in title_variants:
            title_variants.append(candidate)
    for tv in title_variants:
        for p_label in _PLANE_CANDIDATES_BY_NORMAL[plane_normal]:
            full_sel = f'{p_label}@{comp_name}@{tv}'
            try:
                if bool(model.Extension.SelectByID2(full_sel, 'PLANE', 0.0, 0.0, 0.0, True, 1, None, 0)):
                    return True
            except Exception:
                continue
    return False


def _as_mate_feature(mate_obj: Any, model: Any) -> Any:
    """将 AddMate5 返回的 IMate2（或离线 Mock）解析为支持命名与压缩控制的特征接口。"""
    if mate_obj is None:
        return None
    if hasattr(mate_obj, 'SetSuppression2') and hasattr(mate_obj, 'Name'):
        return mate_obj
    try:
        import solidworks_generator as sw
        module = sw.ensure_solidworks_typelib()
        try:
            feat = sw._as_interface(module, mate_obj, 'IFeature')
            if feat is not None and hasattr(feat, 'SetSuppression2'):
                return feat
        except Exception:
            pass
        # IMate2 在 SolidWorks COM 中常不直接继承 IFeature：取 MateGroup 末尾新增配合特征
        f_cur = sw._com_read(model, 'FirstFeature')
        last_sub = None
        guard_f = 0
        while f_cur is not None and guard_f < 256:
            guard_f += 1
            f_obj = sw._as_interface(module, f_cur, 'IFeature')
            if str(sw._com_read(f_obj, 'GetTypeName2') or '') == 'MateGroup':
                sf = sw._com_read(f_obj, 'GetFirstSubFeature')
                guard_m = 0
                while sf is not None and guard_m < 1024:
                    guard_m += 1
                    last_sub = sw._as_interface(module, sf, 'IFeature')
                    sf = sw._com_read(last_sub, 'GetNextSubFeature')
                if last_sub is not None:
                    return last_sub
            f_cur = sw._com_read(f_obj, 'GetNextFeature')
    except Exception:
        pass
    return mate_obj


def _add_plane_mate_sw(
    asm: Any,
    model: Any,
    comp_a: str,
    comp_b: str,
    asm_title: str,
    *,
    plane_normal: str,
    mate_type: int,
    dist_m: float = 0.0,
    dist_upper_m: float = 0.0,
    dist_lower_m: float = 0.0,
    angle_rad: float = 0.0,
    angle_upper_rad: float = 0.0,
    angle_lower_rad: float = 0.0,
    flip: bool = False,
    mate_name: str = '',
) -> Any:
    sel_a = _resolve_plane_selection_name(model, comp_a, asm_title, plane_normal)
    sel_b = _resolve_plane_selection_name(model, comp_b, asm_title, plane_normal)
    model.ClearSelection2(True)
    if not (sel_a and sel_b):
        raise RuntimeError(f'无法在 {comp_a} / {comp_b} 上选中 {plane_normal} 向基准面以建立配合 {mate_name}')
    res = None
    mate_obj = None
    err_code = 0
    for align_opt in (0, 2):
        model.ClearSelection2(True)
        ok_a = bool(model.Extension.SelectByID2(sel_a, 'PLANE', 0.0, 0.0, 0.0, False, 1, None, 0))
        ok_b = bool(model.Extension.SelectByID2(sel_b, 'PLANE', 0.0, 0.0, 0.0, True, 1, None, 0))
        if not (ok_a and ok_b):
            continue
        res = asm.AddMate5(
            mate_type,
            align_opt,
            bool(flip),
            dist_m,
            dist_upper_m,
            dist_lower_m,
            0.0,
            0.0,
            angle_rad,
            angle_upper_rad,
            angle_lower_rad,
            False,
            False,
            0,
        )
        mate_obj = res[0] if isinstance(res, tuple) else res
        err_code = int(res[1]) if isinstance(res, tuple) and len(res) > 1 else (1 if mate_obj is not None else 0)
        if mate_obj is not None and err_code == 1:
            break
    model.ClearSelection2(True)
    if mate_obj is None or err_code != 1:
        raise RuntimeError(f'SolidWorks 建立活动配合 {mate_name!r} 失败 (err_code={err_code})')
    mate_feat = _as_mate_feature(mate_obj, model)
    try:
        if mate_name and mate_feat is not None:
            mate_feat.Name = mate_name
    except Exception:
        pass
    return mate_feat if mate_feat is not None else mate_obj


def _execute_live_mobilization(
    src: Path,
    dst: Path,
    safe_stem: str,
    asm_out: Path,
    blueprint: dict[str, Any] | None,
    sw_exe_path: Path,
    reuse_existing: bool,
    *,
    blueprint_params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在隔离 SolidWorks STA 会话中执行拆体/解锁/限位配合/多配置与外购属性写入。"""
    from batch_custom_properties import _write_prop_to_mgr
    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    def _sta_run() -> dict[str, Any]:
        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)

            raw_doc = _open_or_import_doc(app, module, src)
            if raw_doc is None:
                raise RuntimeError(f'无法导入或打开标准件：{src}')
            model = sw._as_interface(module, raw_doc, 'IModelDoc2')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(raw_doc))
            doc_type = int(sw._com_read(model, 'GetType') or 1)
            bp = blueprint
            if bp is None:
                _sk, raw_items = _extract_raw_items_from_doc(raw_doc, model, module, sw)
                inferred = infer_preset_and_stroke(src.stem, raw_items)
                classified = classify_part_components(raw_items, preset=inferred['recommended_preset'])
                if len(classified) < 2:
                    raise ValueError('该标准件仅含单个实体无法自动拆动，请先获取多实体/装配体版 STEP 或手动拆分实体')
                bp_kwargs = dict(blueprint_params or {})
                fix_list = bp_kwargs.get('fixed_items') or [it['name'] for it in classified if it['role'] == 'fixed']
                mov_list = bp_kwargs.get('moving_items') or [it['name'] for it in classified if it['role'] == 'moving']
                bp = _build_mobilization_blueprint(
                    name=str(bp_kwargs.get('name') or src.stem),
                    motion_type=str(bp_kwargs.get('motion_type') or inferred['motion_type']),
                    axis=str(bp_kwargs.get('axis') or inferred['recommended_axis']),
                    min_travel=float(bp_kwargs.get('min_travel', inferred.get('recommended_min_travel', 0.0))),
                    max_travel=float(bp_kwargs.get('max_travel', inferred.get('recommended_max_travel', 50.0))),
                    flip_direction=bool(bp_kwargs.get('flip_direction', False)),
                    fixed_items=list(fix_list),
                    moving_items=list(mov_list),
                    model_code=str(bp_kwargs.get('model_code') or src.stem),
                    brand=str(bp_kwargs.get('brand') or ''),
                    category=str(bp_kwargs.get('category') or '气缸'),
                    create_configurations=bool(bp_kwargs.get('create_configurations', True)),
                )
            links_broken = _break_3d_interconnect_links(model, module)
            generated: list[str] = []

            try:
                if doc_type == 1:
                    base_prt = dst / f'{safe_stem}_源导入.SLDPRT'
                    model.Extension.SaveAs(str(base_prt), 0, 1, None, 0, 0)
                    saved_title = str(sw._com_read(model, 'GetTitle') or '').strip()
                    if saved_title and saved_title != title:
                        lease.rename_owned(title, saved_title)
                        title = saved_title
                    close_owned_document(lease, app, title)

                    stator_prt = dst / f'{safe_stem}_定子固定组.SLDPRT'
                    mover_prt = dst / f'{safe_stem}_动子活动组.SLDPRT'
                    shutil.copy2(base_prt, stator_prt)
                    shutil.copy2(base_prt, mover_prt)

                    for prt_path, keep_names in ((stator_prt, set(bp['fixed_items'])), (mover_prt, set(bp['moving_items']))):
                        op = app.OpenDoc6(str(prt_path), 1, 1, '', 0, 0)
                        rd = op[0] if isinstance(op, tuple) else op
                        pm = sw._as_interface(module, rd, 'IModelDoc2')
                        pt = str(sw._com_read(pm, 'GetTitle'))
                        lease.note_owned_document(pt, handle_id=id(rd))
                        try:
                            part_doc = sw._as_interface(module, rd, 'IPartDoc')
                            pm.ClearSelection2(True)
                            del_count = 0
                            for raw_b in list(part_doc.GetBodies2(0, True) or ()):
                                b = sw._as_interface(module, raw_b, 'IBody2')
                                bname = str(sw._com_read(b, 'Name') or '').strip()
                                if bname not in keep_names:
                                    b.Select2(True, None)
                                    del_count += 1
                            if del_count > 0:
                                pm.FeatureManager.InsertDeleteBody2(False)
                                pm.EditRebuild3()
                            pm.Save3(1, 0, 0)
                        finally:
                            close_owned_document(lease, app, pt)
                    generated.extend((str(stator_prt), str(mover_prt)))
                    try:
                        base_prt.unlink()
                    except OSError:
                        pass

                    asm_tpl = str(app.GetUserPreferenceStringValue(9) or '')
                    raw_asm = app.NewDocument(asm_tpl, 0, 0.0, 0.0) if asm_tpl else app.NewAssembly()
                    asm_model = sw._as_interface(module, raw_asm, 'IModelDoc2')
                    asm_doc = sw._as_interface(module, raw_asm, 'IAssemblyDoc')
                    asm_title = str(sw._com_read(asm_model, 'GetTitle'))
                    lease.note_owned_document(asm_title, handle_id=id(raw_asm))
                    try:
                        c_fix = sw._as_interface(module, asm_doc.AddComponent5(str(stator_prt), 0, '', False, '', 0.0, 0.0, 0.0), 'IComponent2')
                        c_mov = sw._as_interface(module, asm_doc.AddComponent5(str(mover_prt), 0, '', False, '', 0.0, 0.0, 0.0), 'IComponent2')
                        fix_name = str(sw._com_read(c_fix, 'Name2'))
                        mov_name = str(sw._com_read(c_mov, 'Name2'))
                        asm_model.ClearSelection2(True)
                        c_mov.Select4(False, None, False)
                        asm_doc.UnfixComponent()
                        asm_model.ClearSelection2(True)
                        _apply_blueprint_mates_and_configs(asm_doc, asm_model, asm_title, fix_name, mov_name, bp)
                        mgr = asm_model.Extension.CustomPropertyManager('')
                        for pk, pv in bp['custom_properties'].items():
                            _write_prop_to_mgr(mgr, pk, pv)
                        asm_model.EditRebuild3()
                        asm_model.Extension.SaveAs(str(asm_out), 0, 1, None, 0, 0)
                        saved_asm_title = str(sw._com_read(asm_model, 'GetTitle') or '').strip()
                        if saved_asm_title and saved_asm_title != asm_title:
                            lease.rename_owned(asm_title, saved_asm_title)
                            asm_title = saved_asm_title
                        generated.append(str(asm_out))
                    finally:
                        close_owned_document(lease, app, asm_title)
                    return {'source_kind': 'multibody_part', 'links_broken_count': links_broken, 'generated_files': generated, 'blueprint': bp}

                model.Extension.SaveAs(str(asm_out), 0, 1, None, 0, 0)
                asm_doc = sw._as_interface(module, raw_doc, 'IAssemblyDoc')
                asm_title = str(sw._com_read(model, 'GetTitle'))
                if asm_title and asm_title != title:
                    lease.rename_owned(title, asm_title)
                    title = asm_title
                # 压缩外部下载装配体自带的固死/冲突旧配合，避免新加活动配合与极限配置过定义
                feat_cur = sw._com_read(model, 'FirstFeature')
                guard_f = 0
                while feat_cur is not None and guard_f < 256:
                    guard_f += 1
                    f_obj = sw._as_interface(module, feat_cur, 'IFeature')
                    if str(sw._com_read(f_obj, 'GetTypeName2') or '') == 'MateGroup':
                        sub_f = sw._com_read(f_obj, 'GetFirstSubFeature')
                        guard_m = 0
                        while sub_f is not None and guard_m < 512:
                            guard_m += 1
                            sf_obj = sw._as_interface(module, sub_f, 'IFeature')
                            try:
                                sf_obj.SetSuppression2(0, 2, None)
                            except Exception:
                                pass
                            sub_f = sw._com_read(sf_obj, 'GetNextSubFeature')
                    feat_cur = sw._com_read(f_obj, 'GetNextFeature')
                model.EditRebuild3()

                fixed_set = set(bp['fixed_items'])
                moving_set = set(bp['moving_items'])
                fixed_candidates: list[tuple[tuple[int, float], str]] = []
                lead_mov = ''
                extra_movs: list[Any] = []
                for raw_c in list(asm_doc.GetComponents(True) or ()):
                    c = sw._as_interface(module, raw_c, 'IComponent2')
                    cn = str(sw._com_read(c, 'Name2') or '').strip()
                    if cn in fixed_set:
                        bb_c = _safe_box_mm(c, 'GetBox', (False, False))
                        vol_c = (
                            abs((bb_c[3] - bb_c[0]) * (bb_c[4] - bb_c[1]) * (bb_c[5] - bb_c[2]))
                            if bb_c and len(bb_c) >= 6
                            else 0.0
                        )
                        kw_score = 1 if any(k in cn.casefold() for k in _FIXED_KEYWORDS) else 0
                        fixed_candidates.append(((kw_score, vol_c), cn))
                        model.ClearSelection2(True)
                        c.Select4(False, None, False)
                        asm_doc.FixComponent()
                    elif cn in moving_set:
                        model.ClearSelection2(True)
                        c.Select4(False, None, False)
                        asm_doc.UnfixComponent()
                        if not lead_mov:
                            lead_mov = cn
                        else:
                            extra_movs.append(c)
                lead_fix = max(fixed_candidates, key=lambda x: x[0])[1] if fixed_candidates else ''
                model.ClearSelection2(True)
                if not lead_fix or not lead_mov:
                    raise RuntimeError('装配体中未同时匹配到定子与动子组件，无法自动建立活动配合')
                asm_stem = Path(asm_title).stem
                for sec_c in extra_movs:
                    try:
                        model.ClearSelection2(True)
                        ok_l = model.Extension.SelectByID2(f'{lead_mov}@{asm_title}', 'COMPONENT', 0, 0, 0, False, 1, None, 0)
                        if not ok_l and asm_stem:
                            model.Extension.SelectByID2(f'{lead_mov}@{asm_stem}', 'COMPONENT', 0, 0, 0, False, 1, None, 0)
                        sec_c.Select4(True, None, False)
                        asm_doc.AddMate5(16, 0, False, 0, 0, 0, 0, 0, 0, 0, 0, False, False, 0)
                        model.ClearSelection2(True)
                    except Exception:
                        pass
                _apply_blueprint_mates_and_configs(asm_doc, model, asm_title, lead_fix, lead_mov, bp)
                mgr = model.Extension.CustomPropertyManager('')
                for pk, pv in bp['custom_properties'].items():
                    _write_prop_to_mgr(mgr, pk, pv)
                model.EditRebuild3()
                model.Save3(1, 0, 0)
                generated.append(str(asm_out))
                return {'source_kind': 'assembly', 'links_broken_count': links_broken, 'generated_files': generated, 'blueprint': bp}
            finally:
                try:
                    close_owned_document(lease, app, title)
                except Exception:
                    pass

    return run_on_task_sta(_sta_run, timeout=600, task_name='mobilize-standard-part')


def _apply_blueprint_mates_and_configs(
    asm_doc: Any,
    asm_model: Any,
    asm_title: str,
    fix_name: str,
    mov_name: str,
    blueprint: dict[str, Any],
) -> None:
    ax = blueprint['axis']
    ortho1, ortho2 = _ORTHO_AXES[ax]
    lo = float(blueprint['min_travel'])
    hi = float(blueprint['max_travel'])
    flip = bool(blueprint['flip_direction'])

    if blueprint['motion_type'] == 'linear':
        _add_plane_mate_sw(asm_doc, asm_model, fix_name, mov_name, asm_title, plane_normal=ortho1, mate_type=0, mate_name=f'导向_{ortho1}重合')
        _add_plane_mate_sw(asm_doc, asm_model, fix_name, mov_name, asm_title, plane_normal=ortho2, mate_type=0, mate_name=f'导向_{ortho2}重合')
        limit_mate = _add_plane_mate_sw(
            asm_doc,
            asm_model,
            fix_name,
            mov_name,
            asm_title,
            plane_normal=ax,
            mate_type=5,
            dist_m=lo / 1000.0,
            dist_upper_m=hi / 1000.0,
            dist_lower_m=lo / 1000.0,
            flip=flip,
            mate_name='自由拖动_极限行程',
        )
    else:
        _add_plane_mate_sw(asm_doc, asm_model, fix_name, mov_name, asm_title, plane_normal=ax, mate_type=0, mate_name=f'轴向_{ax}重合')
        limit_mate = _add_plane_mate_sw(
            asm_doc,
            asm_model,
            fix_name,
            mov_name,
            asm_title,
            plane_normal=ortho1,
            mate_type=6,
            angle_rad=math.radians(lo),
            angle_upper_rad=math.radians(hi),
            angle_lower_rad=math.radians(lo),
            flip=flip,
            mate_name='自由摆动_极限角度',
        )

    cfg_specs = [c for c in blueprint['configurations'] if c['mode'] == 'fixed_position']
    if cfg_specs and hasattr(asm_model, 'AddConfiguration3'):
        for cfg in cfg_specs:
            try:
                asm_model.AddConfiguration3(cfg['name'], f"自动生成极限位置配置({cfg['position']:g}{cfg['unit']})", '', 0)
                asm_model.ShowConfiguration2(cfg['name'])
                if hasattr(limit_mate, 'SetSuppression2'):
                    limit_mate.SetSuppression2(0, 1, None)
                pos = float(cfg['position'])
                pos_mate = None
                if blueprint['motion_type'] == 'linear':
                    pos_mate = _add_plane_mate_sw(
                        asm_doc,
                        asm_model,
                        fix_name,
                        mov_name,
                        asm_title,
                        plane_normal=ax,
                        mate_type=5,
                        dist_m=pos / 1000.0,
                        dist_upper_m=pos / 1000.0,
                        dist_lower_m=pos / 1000.0,
                        flip=flip,
                        mate_name=f"定距_{cfg['name']}",
                    )
                else:
                    rad = math.radians(pos)
                    pos_mate = _add_plane_mate_sw(
                        asm_doc,
                        asm_model,
                        fix_name,
                        mov_name,
                        asm_title,
                        plane_normal=ortho1,
                        mate_type=6,
                        angle_rad=rad,
                        angle_upper_rad=rad,
                        angle_lower_rad=rad,
                        flip=flip,
                        mate_name=f"定角_{cfg['name']}",
                    )
                if pos_mate is not None and hasattr(pos_mate, 'SetSuppression2'):
                    # 仅在当前配置激活该极限位置配合，其余配置中自动压缩避免过定义
                    pos_mate.SetSuppression2(0, 2, None)
                    pos_mate.SetSuppression2(1, 1, None)
            except Exception:
                continue
        try:
            default_cfgs = list(asm_model.GetConfigurationNames() or ())
            if default_cfgs:
                asm_model.ShowConfiguration2(default_cfgs[0])
        except Exception:
            pass


# ---- 本机「可动标准件复用库」CRUD ----

def _library_index_path(library_dir: str | Path | None = None) -> Path:
    base = Path(library_dir).expanduser().resolve() if library_dir is not None else default_mobilized_library_dir()
    return base / 'index.json'


def list_mobilized_library(
    *,
    keyword: str = '',
    library_dir: str | Path | None = None,
) -> dict[str, Any]:
    """查询本机已改好的可动标准件复用库（按型号/品牌/类别过滤）。"""
    idx_path = _library_index_path(library_dir)
    entries: list[dict[str, Any]] = []
    if idx_path.is_file():
        try:
            raw = json.loads(idx_path.read_text(encoding='utf-8-sig'))
            if isinstance(raw, dict) and isinstance(raw.get('entries'), list):
                entries = [dict(x) for x in raw['entries'] if isinstance(x, dict)]
        except Exception:
            entries = []
    q = str(keyword or '').strip().casefold()
    matched = []
    for item in entries:
        asm_p = Path(str(item.get('output_assembly_path') or ''))
        item['exists_on_disk'] = asm_p.is_file()
        if not q or q in json.dumps(item, ensure_ascii=False).casefold():
            matched.append(item)
    return {
        'library_dir': str(idx_path.parent),
        'count': len(matched),
        'entries': matched,
        'production_approved': False,
    }


def register_to_mobilized_library(
    mobilization_result: dict[str, Any],
    *,
    library_dir: str | Path | None = None,
) -> dict[str, Any]:
    """将已改造完成的可动标准件登记到本地复用库，后续项目直接检索调用。"""
    idx_path = _library_index_path(library_dir)
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    cur = list_mobilized_library(library_dir=idx_path.parent)['entries']

    bp = mobilization_result.get('blueprint') or {}
    props = bp.get('custom_properties') or {}
    entry = {
        'id': f'mob_{uuid.uuid4().hex[:8]}',
        'model_code': str(props.get('型号') or Path(str(mobilization_result.get('output_assembly_path') or '')).stem),
        'brand': str(props.get('品牌') or '外购标准件'),
        'category': str(props.get('类型') or '气缸'),
        'motion_type': str(bp.get('motion_type') or 'linear'),
        'axis': str(bp.get('axis') or 'Z'),
        'min_travel': float(bp.get('min_travel', 0.0)),
        'max_travel': float(bp.get('max_travel', 0.0)),
        'unit': str(bp.get('unit') or 'mm'),
        'configurations': [c['name'] for c in (bp.get('configurations') or ())],
        'output_assembly_path': str(mobilization_result.get('output_assembly_path') or ''),
        'out_dir': str(mobilization_result.get('out_dir') or ''),
        'bom_row': dict(bp.get('bom_row') or {}),
        'saved_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
    }
    cur = [x for x in cur if str(x.get('output_assembly_path')) != entry['output_assembly_path']]
    cur.insert(0, entry)

    tmp = tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=str(idx_path.parent), prefix='moblib-', suffix='.tmp', delete=False)
    try:
        json.dump({'schema_version': 1, 'entries': cur}, tmp, ensure_ascii=False, indent=2)
        tmp.flush()
        os.fsync(tmp.fileno())
    finally:
        tmp.close()
    os.replace(tmp.name, idx_path)
    return entry


def delete_from_mobilized_library(entry_id: str, *, library_dir: str | Path | None = None) -> dict[str, Any]:
    """从本机可动标准件复用库中删除指定索引条目。"""
    idx_path = _library_index_path(library_dir)
    cur = list_mobilized_library(library_dir=idx_path.parent)['entries']
    kept = [x for x in cur if str(x.get('id') or '') != str(entry_id or '').strip()]
    removed = len(cur) - len(kept)
    if removed > 0:
        idx_path.parent.mkdir(parents=True, exist_ok=True)
        idx_path.write_text(json.dumps({'schema_version': 1, 'entries': kept}, ensure_ascii=False, indent=2), encoding='utf-8')
    return {'removed_count': removed, 'entry_id': entry_id, 'production_approved': False}


# ---- 现有总装子装配体刚性/柔性扫描与隔离副本一键切换 ----

def inspect_assembly_subassemblies(
    asm_path: str | Path | None,
    *,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """只读扫描总装中的子装配体，列出当前刚性/柔性状态及可用配置（识别被锁成刚性的标准气缸/导轨）。"""
    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        src_p = Path(asm_path).expanduser().resolve() if asm_path and Path(asm_path).is_file() else None
        subs = []
        for raw in fx.get('subassemblies') or ():
            if not isinstance(raw, dict):
                continue
            cname = str(raw.get('name') or '').strip()
            low = cname.casefold()
            is_act = any(k in low for k in _CYLINDER_HINTS + _GUIDE_HINTS + _ROTARY_HINTS) or '可动' in cname
            solving = str(raw.get('solving') or 'rigid').strip().lower()
            subs.append({
                'name': cname,
                'solving': solving,
                'is_likely_actuator': is_act,
                'active_configuration': str(raw.get('active_configuration') or '默认_自由拖动'),
                'available_configurations': list(raw.get('available_configurations') or ('默认_自由拖动',)),
                'recommendation': '建议切为柔性(Flexible)或切换缩回/伸出配置复核干涉' if (is_act and solving == 'rigid') else '保持现状',
            })
        return {
            'schema_version': 1,
            'kind': 'assembly_subassembly_flex_audit',
            'mode': 'offline_fixture',
            'asm_path': str(src_p or asm_path or ''),
            'subassembly_count': len(subs),
            'rigid_actuator_count': sum(1 for s in subs if s['is_likely_actuator'] and s['solving'] == 'rigid'),
            'subassemblies': subs,
            'source_unchanged': True,
            'production_approved': False,
        }

    if not asm_path or not sw_exe:
        raise ValueError('实机扫描总装子装配体需要 asm_path 与 sw_exe')
    src = Path(asm_path).expanduser().resolve(strict=True)
    sha0 = digest_file(src)
    sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)

    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    def _sta_inspect() -> list[dict[str, Any]]:
        out_subs: list[dict[str, Any]] = []
        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            op = app.OpenDoc6(str(src), 2, 3, '', 0, 0)
            rd = op[0] if isinstance(op, tuple) else op
            if rd is None:
                raise RuntimeError(f'无法只读打开总装：{src}')
            model = sw._as_interface(module, rd, 'IModelDoc2')
            asm = sw._as_interface(module, rd, 'IAssemblyDoc')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(rd))
            try:
                for raw_c in list(asm.GetComponents(True) or ()):
                    c = sw._as_interface(module, raw_c, 'IComponent2')
                    cp = str(sw._com_read(c, 'GetPathName') or '')
                    if not cp.casefold().endswith('.sldasm'):
                        continue
                    cname = str(sw._com_read(c, 'Name2') or '').strip()
                    solv_int = 0
                    try:
                        solv_int = int(sw._com_read(c, 'Solving') or 0)
                    except Exception:
                        solv_int = 0
                    solving = 'flexible' if solv_int == 1 else 'rigid'
                    ref_cfg = str(sw._com_read(c, 'ReferencedConfiguration') or '')
                    avail_cfgs: list[str] = [ref_cfg] if ref_cfg else []
                    try:
                        sub_doc = sw._com_read(c, 'GetModelDoc2')
                        if sub_doc is not None:
                            sub_m = sw._as_interface(module, sub_doc, 'IModelDoc2')
                            avail_cfgs = [str(x) for x in (sub_m.GetConfigurationNames() or ())] or avail_cfgs
                    except Exception:
                        pass
                    low = cname.casefold()
                    is_act = any(k in low for k in _CYLINDER_HINTS + _GUIDE_HINTS + _ROTARY_HINTS) or '可动' in cname
                    out_subs.append({
                        'name': cname,
                        'path': cp,
                        'solving': solving,
                        'is_likely_actuator': is_act,
                        'active_configuration': ref_cfg,
                        'available_configurations': avail_cfgs,
                        'recommendation': '建议切为柔性(Flexible)或切换缩回/伸出配置复核干涉' if (is_act and solving == 'rigid') else '保持现状',
                    })
            finally:
                close_owned_document(lease, app, title)
        return out_subs

    subs = run_on_task_sta(_sta_inspect, timeout=300, task_name='inspect-subassemblies')
    if digest_file(src) != sha0:
        raise RuntimeError('只读扫描总装后源装配体哈希异常变动')
    return {
        'schema_version': 1,
        'kind': 'assembly_subassembly_flex_audit',
        'mode': 'live_solidworks',
        'asm_path': str(src),
        'subassembly_count': len(subs),
        'rigid_actuator_count': sum(1 for s in subs if s['is_likely_actuator'] and s['solving'] == 'rigid'),
        'subassemblies': subs,
        'source_unchanged': True,
        'production_approved': False,
    }


def set_subassemblies_flexible_copy(
    asm_path: str | Path | None,
    out_dir: str | Path,
    target_subassemblies: list[str],
    *,
    solving: str = 'flexible',
    target_configuration: str | None = None,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """在独立隔离副本中将指定子装配体一键切换为「柔性(Flexible)」或切换其「缩回/伸出」配置（严禁直接改写原总装）。"""
    solv = str(solving or 'flexible').strip().lower()
    if solv not in {'flexible', 'rigid'}:
        raise ValueError("solving 仅允许 'flexible' 或 'rigid'")
    targets = [str(t).strip() for t in (target_subassemblies or ()) if str(t).strip()]
    if not targets:
        raise ValueError('请至少选择 1 个要切换柔性/配置的子装配体')

    src_obj = Path(asm_path).expanduser().resolve() if asm_path and Path(asm_path).is_file() else None
    sha_before = digest_file(src_obj) if src_obj else ''
    dst = _ensure_isolated_out_dir(out_dir, src_obj)

    if offline_fixture is not None:
        copy_asm = dst / (src_obj.name if src_obj else 'assembly_flexible_copy.SLDASM')
        if src_obj:
            shutil.copy2(src_obj, copy_asm)
        else:
            copy_asm.write_text('OFFLINE_FLEXIBLE_ASM_COPY\n', encoding='utf-8')
        updated = [
            {'name': t, 'solving': solv, 'active_configuration': target_configuration or '默认_自由拖动', 'updated': True}
            for t in targets
        ]
        if src_obj and digest_file(src_obj) != sha_before:
            raise RuntimeError('原总装哈希异常变动')
        res = {
            'schema_version': 1,
            'kind': 'assembly_subassembly_flex_update',
            'mode': 'offline_fixture',
            'source_asm_path': str(src_obj or asm_path or ''),
            'copy_asm_path': str(copy_asm),
            'updated_count': len(updated),
            'updated_subassemblies': updated,
            'source_unchanged': True,
            'production_approved': False,
        }
        (dst / 'flexible_switch_manifest.json').write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
        return res

    if not src_obj or not sw_exe:
        raise ValueError('实机切换柔性子装配体需要 asm_path 与 sw_exe')
    copy_asm = dst / src_obj.name
    shutil.copy2(src_obj, copy_asm)
    sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)

    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    target_set = set(targets)
    solve_as_val = 1 if solv == 'flexible' else 0

    def _sta_switch() -> list[dict[str, Any]]:
        updated_live: list[dict[str, Any]] = []
        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            op = app.OpenDoc6(str(copy_asm), 2, 1, '', 0, 0)
            rd = op[0] if isinstance(op, tuple) else op
            if rd is None:
                raise RuntimeError(f'无法打开总装副本：{copy_asm}')
            model = sw._as_interface(module, rd, 'IModelDoc2')
            asm = sw._as_interface(module, rd, 'IAssemblyDoc')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(rd))
            try:
                for raw_c in list(asm.GetComponents(True) or ()):
                    c = sw._as_interface(module, raw_c, 'IComponent2')
                    cn = str(sw._com_read(c, 'Name2') or '').strip()
                    if cn not in target_set:
                        continue
                    model.ClearSelection2(True)
                    c.Select4(False, None, False)
                    cfg_to_use = str(target_configuration or sw._com_read(c, 'ReferencedConfiguration') or '')
                    ok = False
                    try:
                        ok = bool(asm.CompConfigProperties6(2, solve_as_val, True, True, cfg_to_use, False, False, 0))
                    except Exception:
                        try:
                            ok = bool(asm.CompConfigProperties5(2, solve_as_val, True, True, cfg_to_use, False, False))
                        except Exception:
                            ok = False
                    model.ClearSelection2(True)
                    updated_live.append({'name': cn, 'solving': solv, 'active_configuration': cfg_to_use, 'updated': ok})
                model.EditRebuild3()
                model.Save3(1, 0, 0)
            finally:
                close_owned_document(lease, app, title)
        return updated_live

    updated_list = run_on_task_sta(_sta_switch, timeout=300, task_name='set-subassemblies-flexible')
    if digest_file(src_obj) != sha_before:
        raise RuntimeError('切换总装柔性副本后源总装哈希异常变动')
    res = {
        'schema_version': 1,
        'kind': 'assembly_subassembly_flex_update',
        'mode': 'live_solidworks',
        'source_asm_path': str(src_obj),
        'copy_asm_path': str(copy_asm),
        'updated_count': sum(1 for u in updated_list if u.get('updated')),
        'updated_subassemblies': updated_list,
        'source_unchanged': True,
        'production_approved': False,
    }
    (dst / 'flexible_switch_manifest.json').write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
    return res
