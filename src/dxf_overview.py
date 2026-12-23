"""Read-only drawing inventory; never creates CAD or approves dimensions."""
from __future__ import annotations

from collections import Counter
import hashlib
import math
from pathlib import Path
import re

import ezdxf

MAX_FILE_BYTES = 50 * 1024 * 1024
MAX_ENTITIES = 250_000
MAX_TEXTS = 100
MAX_WARNINGS = 100
_NUMBER = re.compile(r'^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$')


def _digest(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def inspect_dxf(path: str | Path) -> dict:
    """Describe model-space entities and explicit dimension overrides.

    A stored DXF measurement is not independently measured geometry: its
    coordinate system, scaling and freshness require engineering review.
    """
    source = Path(path).expanduser().resolve(strict=True)
    if not source.is_file() or source.suffix.casefold() != '.dxf':
        raise ValueError('请选择 DXF 文件；DWG 请先转换为 DXF。')
    if source.stat().st_size > MAX_FILE_BYTES:
        raise ValueError('文件超过 50 MB，无法在图纸概览中处理。')
    before = _digest(source)
    document = ezdxf.readfile(source)
    model = document.modelspace()
    if len(model) > MAX_ENTITIES:
        raise ValueError('图纸实体过多，请先拆分后再查看概览。')
    types, layers, texts, mismatches = Counter(), Counter(), [], []
    warning_count = 0
    for entity in model:
        kind = entity.dxftype()
        layer = str(entity.dxf.get('layer', '0'))
        types[kind] += 1
        layers[layer] += 1
        if kind in {'TEXT', 'MTEXT'} and len(texts) < MAX_TEXTS:
            raw = entity.dxf.get('text', '') if kind == 'TEXT' else entity.plain_text()
            value = ' '.join(str(raw).split())[:500]
            if value:
                texts.append({'layer': layer, 'text': value})
        if kind != 'DIMENSION':
            continue
        override = str(entity.dxf.get('text', '')).strip()
        stored = entity.dxf.get('actual_measurement', None)
        if not _NUMBER.fullmatch(override) or stored is None:
            continue
        try:
            display, measurement = float(override), float(stored)
        except (TypeError, ValueError, OverflowError):
            continue
        if not (math.isfinite(display) and math.isfinite(measurement)):
            continue
        if not math.isclose(display, measurement, rel_tol=1e-9, abs_tol=1e-6):
            warning_count += 1
            if len(mismatches) < MAX_WARNINGS:
                mismatches.append({'handle': str(entity.dxf.get('handle', '')),
                    'layer': layer, 'display_override': override,
                    'stored_measurement': measurement,
                    'unit': 'mm' if document.units == 4 else 'unconfirmed'})
    layouts=[]
    for layout in document.layouts:
        if layout.name.casefold()=='model':
            continue
        count=len(layout)
        if count > MAX_ENTITIES:
            layouts.append({'name':layout.name,'entity_count':count,'entity_types':None,'status':'too_many_entities'})
            continue
        layouts.append({'name':layout.name,'entity_count':count,
                        'entity_types':dict(sorted(Counter(entity.dxftype() for entity in layout).items())),
                        'status':'inventory_only'})
    if _digest(source) != before:
        raise ValueError('读取期间文件发生变化，请重新检查。')
    from drawing_understanding import inspect_drawing,summary
    from drawing_regions import region_briefs
    from cad_analyzer import analyze_dxf
    from part_detector_status import probe_part_detectors
    evidence=inspect_drawing(source)
    if evidence['source_sha256']!=before:raise ValueError('读取期间文件发生变化，请重新检查。')
    try:
        detector_probe=probe_part_detectors(analyze_dxf(source))
    except Exception as exc:
        detector_probe={'detectors':{'sheet':{'status':'error','count':None,'reason':str(exc)}},
                        'recognition_errors':{'dxf_analyze':str(exc)},'failure_reported':True}
    if _digest(source) != before:
        raise ValueError('读取期间文件发生变化，请重新检查。')
    entity_by_id = {row['id']: row for row in evidence['entities']}
    unresolved_notes = []
    for callout in evidence['callout_analysis']['entries']:
        if callout['status'] == 'linked_candidate':
            continue
        for note_id in callout['note_ids']:
            note = entity_by_id.get(note_id)
            if note is None:
                continue
            geometry = note['geometry']
            unresolved_notes.append({
                'layout': note['layout'], 'handle': note['source_handle'],
                'text': geometry.get('text', ''), 'position_mm': geometry.get('insert'),
                'status': callout['status'],
            })
    unresolved_note_count = len(unresolved_notes)
    return {'schema_version': 1, 'status': 'review_required', 'source': str(source),
        'region_candidates':region_briefs(evidence['region_analysis']),
        'unresolved_process_notes': unresolved_notes[:20],
        'unresolved_process_note_count': unresolved_note_count,
        'understanding':{**summary(evidence),'open_entity_count':len(evidence['open_entity_ids'])},
        'detectors':detector_probe['detectors'],
        'recognition_errors':detector_probe['recognition_errors'],
        'failure_reported':detector_probe['failure_reported'],
        'sha256': before, 'dxf_units_code': document.units,
        'unit_label': 'mm' if document.units == 4 else 'unconfirmed',
        'scope': 'modelspace_only', 'entity_count': len(model),
        'entity_types': dict(sorted(types.items())), 'layers': dict(sorted(layers.items())),
        'paper_layouts': layouts,
        'texts': texts, 'texts_limit': MAX_TEXTS,
        'dimension_mismatches': mismatches, 'dimension_mismatch_count': warning_count,
        'dimension_mismatches_truncated': warning_count > MAX_WARNINGS,
        'geometry_verified': False, 'production_approved': False,
        'caveats': ['只读概览不提取完整轮廓，也不验证零件或尺寸。',
            '显示标注与DXF存储测量值不同仅提示复核，不判定哪个值正确。',
            '布局仅统计实体种类和数量，未核对布局中的标注、几何或块内文字。',
            '原始图形预览不展开块；图元证据另行展开支持的块，外部引用仍未读取。']}


def format_overview(result: dict) -> str:
    lines = ['只读图纸概览 · 待复核', f"文件：{result['source']}",
        f"实体：{result['entity_count']}  单位：{result['unit_label']}  范围：模型空间",
        '', '图层：']
    lines.extend(f'  {name}: {count} 个实体' for name, count in result['layers'].items())
    lines.extend(['', f"模型空间标注显示与存储测量值不同：{result['dimension_mismatch_count']} 处"])
    for row in result['dimension_mismatches']:
        lines.append(f"  图层 {row['layer']} / 标注 {row['handle']}：显示 {row['display_override']}，存储值 {row['stored_measurement']:g} {row['unit']}")
    if result['dimension_mismatches_truncated']:
        lines.append('  差异数量较多，仅显示前 100 处。')
    lines.extend(['', '图纸布局（仅统计，未识别内容）：'])
    for layout in result.get('paper_layouts',[]):
        lines.append(f"  {layout['name']}: {layout['entity_count']} 个实体" + ('（数量过多，未统计类型）' if layout['status']=='too_many_entities' else ''))
    if any(layout['entity_count'] for layout in result.get('paper_layouts',[])):
        lines.append('  布局中有内容，当前概览和图形预览不检查布局；请在 CAD 中核对。')
    lines.extend(['', '图中文字（最多100条）：'])
    lines.extend('  ' + item['text'] for item in result['texts'])
    if result.get('understanding'):
        evidence=result['understanding']
        lines.extend(['','图元证据与零件候选（尚未确认）：',
            f"含块展开和布局共 {evidence['entity_count']} 条记录；开放图元 {evidence['open_entity_count']} 条；待复核 {evidence['flagged_count']} 条。",
            '候选：'+', '.join({'plate_or_sheet_candidate':'板件或钣金','rotational_candidate':'回转件',
                               'square_tube_candidate':'方管或型材','unknown':'证据不足'}.get(h['family'],h['family']) for h in evidence['hypotheses']),
            '待核实：'+(', '.join(evidence['issues']) or '零件类别、视图对应、参数来源与特征用途'),
            '开放线尚未判为折弯线；候选方案不能直接执行 CAD。'])
        regions=evidence.get('region_summary',{})
        if regions:
            lines.extend([f"轮廓区域候选 {regions['region_count']} 个，视图关联候选 {regions['view_link_count']} 组（尚未确认属于同一零件）。",
                          f"厚度来源候选 {regions['thickness_candidate_count']} 条，冲突区域 {regions['thickness_conflict_count']} 个；未经确认不作为生产参数。"])
            for region in result.get('region_candidates',[]):
                thickness='、'.join(f"{p['value']:g} {p['unit']}" for p in region['parameters']) or '尚未找到来源'
                conflict='；厚度冲突，请核对' if 'conflicting_thickness_sources' in region['pending'] else ''
                lines.append(f"  {region['layout']} / 区域 {region['reading_order']}：厚度候选 {thickness}{conflict}（待确认）")
            if regions['region_count']>len(result.get('region_candidates',[])):
                lines.append('  仅显示前20个区域；完整证据请使用只读图纸检查报告。')
        callouts=evidence.get('callout_summary',{})
        if callouts:
            statuses=callouts['status_counts']
            lines.extend([f"焊接/打码说明 {callouts['note_count']} 条：引线关联候选 {statuses.get('linked_candidate',0)} 组，歧义 {statuses.get('ambiguous',0)} 组，未定位 {statuses.get('unresolved',0)} 组。",
                          '红色仅是制造标记提示；焊接线、折弯线用途仍需确认。'])
        for note in result.get('unresolved_process_notes', []):
            position = note['position_mm']
            xy = f' / 图纸坐标 ({position[0]:.1f}, {position[1]:.1f})' if position and len(position) >= 2 else ''
            lines.append(f"  待定位工艺注记 / {note['layout']} / 实体 {note['handle']}{xy}：{note['text']}")
        if result.get('unresolved_process_note_count', 0) > 20:
            lines.append('  工艺注记较多，仅显示前 20 条。')
        if evidence.get('annotation_summary'):
            a=evidence['annotation_summary'];p=evidence['hole_pattern_summary']
            lines.extend([f"尺寸来源明确的标注图元 {a['dimension_component_count']} 条；数字附近尺寸线候选 {a['numeric_line_candidate_count']} 条（不自动删除）。",
                          f"参数化孔阵列候选 {p['count']} 组：种子孔、数量、间距及位置参数已记录；尚未创建原生阵列特征。"])
    if result.get('detectors'):
        from part_detector_status import format_detector_lines
        lines.extend(['', '各零件类型识别器状态（found / none / error）：', *format_detector_lines(result['detectors'])])
    lines.extend(['', *result['caveats'], '本结果不能作为生产参数或制造放行依据。'])
    return '\n'.join(lines)


def preview_geometry(path: str | Path, expected_sha256: str) -> dict:
    """Build a bounded, approximate 2D visual preview, never manufacturing geometry."""
    from ezdxf import path as dxf_path
    source = Path(path).expanduser().resolve(strict=True)
    if source.suffix.casefold() != '.dxf' or source.stat().st_size > MAX_FILE_BYTES:
        raise ValueError('只能预览不超过 50 MB 的 DXF 文件。')
    if _digest(source) != expected_sha256:
        raise ValueError('文件已改变，请重新打开图纸。')
    document = ezdxf.readfile(source)
    model = document.modelspace()
    if len(model) > MAX_ENTITIES:
        raise ValueError('图纸实体过多，无法预览。')
    supported = {'LINE','ARC','CIRCLE','LWPOLYLINE','POLYLINE','ELLIPSE','SPLINE'}
    paths, omitted, points_used = [], Counter(), 0
    max_paths, max_points = 10000, 120000
    truncated = False
    for entity in model:
        kind = entity.dxftype()
        if kind not in supported:
            omitted[kind] += 1
            continue
        if len(paths) >= max_paths or points_used >= max_points:
            truncated = True
            break
        try:
            # ezdxf converts curves to bounded line segments for a visual preview.
            from itertools import islice
            coords = [(float(p.x), float(p.y)) for p in islice(
                dxf_path.make_path(entity).flattening(distance=0.5, segments=4),
                max_points - points_used + 1)]
            if len(coords) > max_points - points_used:
                truncated = True
                break
            if len(coords) < 2 or not all(math.isfinite(v) for point in coords for v in point):
                omitted[kind] += 1
                continue
            points_used += len(coords)
            paths.append({'layer':str(entity.dxf.get('layer','0')), 'points':coords})
        except (ValueError, TypeError, AttributeError, NotImplementedError):
            omitted[kind] += 1
    if _digest(source) != expected_sha256:
        raise ValueError('读取期间文件发生变化，请重新打开图纸。')
    return {'paths':paths,'omitted':dict(omitted),'truncated':truncated,
            'source_sha256':expected_sha256}
