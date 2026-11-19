"""Read-only preflight for batch sheet extraction; never writes CAD."""
from dataclasses import asdict
from pathlib import Path
import hashlib


def inspect_sheet_batch(path):
    from batch_line_scope import analyze_special_note_spatial_scope
    from cad_analyzer import analyze_cad_file,primitive_bounds
    from batch_export import discover_sheet_parts
    from sheet_safety import bend_note_warning
    from drawing_understanding import inspect_drawing
    from dxf_overview import preview_geometry
    source=Path(path).resolve(strict=True)
    if source.suffix.casefold()!='.dxf':
        raise ValueError('批量预检目前需要 DXF；DWG 请先转换为 DXF 工作副本。')
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    analysis=analyze_cad_file(source)
    evidence=inspect_drawing(source)
    scope_info=analyze_special_note_spatial_scope(analysis)
    try:
        preview=preview_geometry(source, before)
    except Exception:
        preview=None
    jobs=discover_sheet_parts(analysis)
    regions=evidence.get('region_analysis',{}).get('regions',[])
    callouts=evidence.get('callout_analysis',{}).get('entries',[])
    rows=[]
    for idx, job in enumerate(jobs, start=1):
        prof=analysis.profiles[job.profile_index]
        b=primitive_bounds(prof)
        text_inside=[t.text for t in analysis.text_entities if b[0]<=t.x<=b[2] and b[1]<=t.y<=b[3]]
        pad=max(25.0, min(b[2]-b[0], b[3]-b[1])*0.35)
        nearby_texts=[
            {'text': t.text, 'x': round(t.x, 2), 'y': round(t.y, 2)}
            for t in analysis.text_entities
            if (b[0]-pad)<=t.x<=(b[2]+pad) and (b[1]-pad)<=t.y<=(b[3]+pad)
        ]
        # 匹配区域级厚度来源与冲突标记
        matched_region=next(
            (
                r for r in regions
                if isinstance(r.get('bounds'), list) and len(r['bounds'])==4
                and abs(r['bounds'][0]-b[0])<=5.0 and abs(r['bounds'][1]-b[1])<=5.0
                and abs(r['bounds'][2]-b[2])<=5.0 and abs(r['bounds'][3]-b[3])<=5.0
            ),
            None,
        )
        thickness_conflict=bool(matched_region and 'conflicting_thickness_sources' in matched_region.get('pending', []))
        thickness_sources=[
            {'value': p.get('value'), 'unit': p.get('unit'), 'source_text': p.get('text', '')}
            for p in (matched_region or {}).get('parameters', [])
        ]
        pending_items=[]
        if job.text_frame or text_inside:
            pending_items.append('疑似文字框或含内部文字，需确认是否排除')
        if not job.quantity_source:
            pending_items.append('数量未确认')
        if job.thickness_mm is None:
            pending_items.append('板厚未确认')
        if thickness_conflict:
            pending_items.append('区域存在多处冲突板厚标注，禁止跨区猜用')
        if job.bend_indices:
            pending_items.append(f'含 {len(job.bend_indices)} 条候选折弯线，需核对正反刀与扣除')

        bend_coords=[
            [list(analysis.bend_lines[bi].points[0][:2]), list(analysis.bend_lines[bi].points[-1][:2])]
            for bi in job.bend_indices
            if 0 <= bi < len(analysis.bend_lines) and len(analysis.bend_lines[bi].points) >= 2
        ]
        prof_scope=(scope_info.get('profiles') or {}).get(job.profile_index, {})
        local_special=list(prof_scope.get('local_special_notes') or ())
        has_local_special=bool(prof_scope.get('has_local_special_note'))
        if has_local_special:
            pending_items.append('周边存在焊接/打码/反刀局部说明，需逐线确认')
        row=asdict(job)
        row.update(
            profile=job.profile_index + 1,
            candidate_bend_count=len(job.bend_indices),
            part_no=f'P{idx:02d}',
            bounds_mm=list(b),
            contour_points=[[round(pt[0], 3), round(pt[1], 3)] for pt in prof.points],
            bend_segments=bend_coords,
            nearby_texts=nearby_texts[:12],
            local_special_notes=local_special,
            has_local_special_note=has_local_special,
            thickness_sources=thickness_sources,
            thickness_conflict=thickness_conflict,
            text_inside=text_inside,
            quantity_confirmed=bool(job.quantity_source),
            thickness_confirmed=False,
            pending_items=pending_items,
            review_status='可能是文字框，需排除或确认' if (job.text_frame or text_inside) else ('板厚冲突，待人工裁定' if thickness_conflict else '候选零件，需确认'),
        )
        rows.append(row)
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise ValueError('图纸读取期间发生变化，请重新检查。')
    warning=bend_note_warning(analysis)
    return {'source':str(source),'source_sha256':before,'layout':analysis.layout_name,
            'status':'review_required','production_approved':False,'cad_written':False,
            'annotation_summary':evidence.get('annotation_analysis',{}),
            'callout_summary':{'count':len(callouts)},
            'special_note_scope':scope_info,
            'preview':preview,
            'candidates':rows,'warnings':[warning] if warning else [],
            'note':'候选包含轮廓和可能的文字框；数量、板厚和折弯须逐件确认，不能直接批量生成。'}


def format_batch_review(report):
    lines=['钣金批量预检 · 未生成模型',f"图纸：{report['source']}",
           f"布局：{report['layout']}    候选：{len(report['candidates'])} 项",'']
    for row in report['candidates']:
        quantity=(f"{row['quantity']}（来源：{row.get('quantity_source')}）" if row['quantity_confirmed'] else '未确认')
        thickness=(f"{row['thickness_mm']} mm（来源：{row.get('thickness_source') or '邻近标注'}，未确认）" if row['thickness_mm'] is not None else '未确认')
        bends=len(row.get('bend_indices') or ())
        lines.append(
            f"[{row.get('part_no','--')}] {row['label']} | 轮廓#{row['profile_index']+1} | {row['size_hint']} | "
            f"数量：{quantity} | 板厚：{thickness} | 折弯线：{bends} | {row['review_status']}"
        )
        if row['text_inside']:lines.append('  框内文字：'+'；'.join(row['text_inside'][:3]))
        if row.get('pending_items'):lines.append('  待确认项：'+'；'.join(row['pending_items']))
    lines.extend(['',*report['warnings'],report['note']])
    return '\n'.join(lines)
