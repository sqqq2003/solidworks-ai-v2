"""Read-only preflight for batch sheet extraction; never writes CAD."""
from collections import OrderedDict
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import threading

_PREPARED_BATCH_LOCK = threading.RLock()
_PREPARED_BATCH_CACHE: "OrderedDict[tuple[str, str, str], tuple[str, list, tuple]]" = OrderedDict()
_PREPARED_BATCH_MAX = 4


def _review_entries_key(entries) -> str:
    if not entries:
        return '[]'
    return json.dumps(list(entries), sort_keys=True, ensure_ascii=False, default=str)


def invalidate_prepared_sheet_batch_cache() -> None:
    """Clear the read-only prepared sheet batch cache."""
    with _PREPARED_BATCH_LOCK:
        _PREPARED_BATCH_CACHE.clear()


def _store_prepared_sheet_batch(source: Path, checksum: str, entries, jobs) -> None:
    norm_entries = list(entries) if entries else []
    key = (str(source), str(checksum), _review_entries_key(norm_entries))
    with _PREPARED_BATCH_LOCK:
        _PREPARED_BATCH_CACHE[key] = (str(checksum), norm_entries, tuple(jobs))
        _PREPARED_BATCH_CACHE.move_to_end(key)
        while len(_PREPARED_BATCH_CACHE) > _PREPARED_BATCH_MAX:
            _PREPARED_BATCH_CACHE.popitem(last=False)


def get_cached_prepared_sheet_batch(source, binding=None):
    """Return cached (checksum, entries, jobs) only if live file SHA256 matches exactly."""
    path = Path(source).resolve(strict=True)
    checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    entries = list(binding['entries']) if binding and binding.get('source') == str(path) else []
    key = (str(path), checksum, _review_entries_key(entries))
    with _PREPARED_BATCH_LOCK:
        hit = _PREPARED_BATCH_CACHE.get(key)
        if hit is None:
            return None
        _PREPARED_BATCH_CACHE.move_to_end(key)
        cached_sha, cached_entries, cached_jobs = hit
        if cached_sha != checksum:
            return None
        return cached_sha, list(cached_entries), cached_jobs


def _locate_text_xy(text_entities, target_text, bounds):
    if not target_text:
        return None
    from drawing_notes import _strip_formatting
    from roller_drawing import decode_solidworks_text

    needle = str(target_text).strip()
    ref_x = (float(bounds[0]) + float(bounds[2])) / 2.0
    ref_y = float(bounds[3])
    best_dist = float('inf')
    best_xy = None
    for te in text_entities or ():
        raw = str(getattr(te, 'text', '') or '').strip()
        cleaned = _strip_formatting(decode_solidworks_text(raw)).strip()
        if raw != needle and cleaned != needle and needle not in cleaned:
            continue
        dx = float(te.x) - ref_x
        dy = float(te.y) - ref_y
        dist = dx * dx + dy * dy
        if dist < best_dist:
            best_dist = dist
            best_xy = [round(float(te.x), 2), round(float(te.y), 2)]
    return best_xy


def inspect_sheet_batch(path, *, line_reviews=()):
    from batch_line_scope import analyze_special_note_spatial_scope, audit_profile_line_text_evidence
    from cad_analyzer import analyze_cad_file,primitive_bounds
    from batch_export import discover_sheet_parts
    from hole_patterns import detect_hole_patterns
    from profile_edit import _looks_like_obround
    from profile_sanitize import densify_closed_profile
    from profile_selection import contained_hole_indices
    from sheet_safety import bend_note_warning
    from drawing_understanding import inspect_drawing
    from dxf_overview import preview_geometry
    source=Path(path).resolve(strict=True)
    if source.suffix.casefold()!='.dxf':
        raise ValueError('批量预检目前需要 DXF；DWG 请先转换为 DXF 工作副本。')
    before=hashlib.sha256(source.read_bytes()).hexdigest()
    analysis=analyze_cad_file(source)
    from batch_line_reviews import load_batch_line_reviews
    loaded_reviews=load_batch_line_reviews(analysis, line_reviews) if line_reviews else {}
    jobs=discover_sheet_parts(analysis, line_role_reviews=loaded_reviews)
    scope_info=analyze_special_note_spatial_scope(analysis, jobs=jobs if not loaded_reviews else None)
    evidence=inspect_drawing(source)
    try:
        preview=preview_geometry(source, before)
    except Exception:
        preview=None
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

        holes_list=[]
        circle_inputs=[]
        for hi in contained_hole_indices(analysis.profiles, job.profile_index):
            hole=analysis.profiles[hi]
            if hole.kind.upper()=='CIRCLE' and hole.circle_center is not None and hole.circle_radius is not None:
                cx, cy = float(hole.circle_center[0]), float(hole.circle_center[1])
                r = float(hole.circle_radius)
                holes_list.append({'profile': hi+1, 'kind': 'circle', 'cx': round(cx, 3), 'cy': round(cy, 3), 'r': round(r, 3)})
                circle_inputs.append({'id': str(hi), 'center': (cx, cy), 'radius': r})
            elif _looks_like_obround(hole):
                hb=primitive_bounds(hole)
                pts=[[round(float(pt[0]), 3), round(float(pt[1]), 3)] for pt in densify_closed_profile(hole, segments_per_arc=16).points]
                holes_list.append({
                    'profile': hi+1, 'kind': 'obround',
                    'cx': round((hb[0]+hb[2])/2.0, 3), 'cy': round((hb[1]+hb[3])/2.0, 3),
                    'points': pts,
                })
            else:
                pts=[[round(float(pt[0]), 3), round(float(pt[1]), 3)] for pt in hole.points]
                holes_list.append({'profile': hi+1, 'kind': hole.kind.lower(), 'points': pts})

        hole_pattern_hints=[]
        if circle_inputs:
            try:
                detected=detect_hole_patterns(circle_inputs, scope=f'profile_{job.profile_index+1}')
                for p in detected.get('patterns') or ():
                    cnt = p.get('count')
                    if cnt is None and isinstance(p.get('counts'), (list, tuple)) and len(p['counts']) == 2:
                        cnt = int(p['counts'][0]) * int(p['counts'][1])
                    hole_pattern_hints.append({
                        'type': p['type'],
                        'count': cnt,
                        'diameter_mm': round(float(p['radius_mm']) * 2.0, 3),
                        'pitch_mm': p.get('pitch_mm') if p.get('pitch_mm') is not None else p.get('pitch_xy_mm'),
                    })
            except Exception:
                hole_pattern_hints=[]

        part_type = '疑似文字框' if (job.text_frame or text_inside) else ('钣金折弯件' if job.bend_indices else '钣金平板件')
        review_roles = {}
        rev_obj = loaded_reviews.get(job.profile_index)
        if isinstance(rev_obj, dict):
            for lr in rev_obj.get('lines') or ():
                if 'bend_index' in lr:
                    review_roles[int(lr['bend_index'])] = lr.get('role')

        line_evidence_map = {}
        if job.bend_indices:
            try:
                line_audit = audit_profile_line_text_evidence(
                    analysis,
                    job.profile_index,
                    callout_analysis=evidence.get('callout_analysis'),
                    spatial_scope=scope_info,
                    bend_indices=job.bend_indices if not loaded_reviews else None,
                )
                for lrow in line_audit.get('lines') or ():
                    line_evidence_map[int(lrow['bend_index'])] = lrow
            except Exception:
                line_evidence_map = {}

        bend_evidence = []
        for bi in job.bend_indices:
            if not (0 <= bi < len(analysis.bend_lines) and len(analysis.bend_lines[bi].points) >= 2):
                continue
            role = review_roles.get(bi)
            if role is None:
                role = 'unconfirmed' if (job.line_role_pending or has_local_special) else 'bend'
            le = line_evidence_map.get(bi, {})
            bend_evidence.append({
                'bend_index': bi,
                'coords': [list(analysis.bend_lines[bi].points[0][:2]), list(analysis.bend_lines[bi].points[-1][:2])],
                'role': role,
                'nearby_special_notes': list(le.get('nearby_special_notes') or ()),
            })

        part_evidence = {
            'thickness': {
                'value_mm': job.thickness_mm,
                'source_text': job.thickness_source or '',
                'source_xy': _locate_text_xy(analysis.text_entities, job.thickness_source, b),
                'conflict': thickness_conflict,
                'candidates': thickness_sources,
            },
            'quantity': {
                'value': job.quantity,
                'source_text': job.quantity_source or '',
                'source_xy': _locate_text_xy(analysis.text_entities, job.quantity_source, b),
            },
            'bend_lines': bend_evidence,
            'special_notes': local_special,
        }

        row=asdict(job)
        row.update(
            profile=job.profile_index + 1,
            candidate_bend_count=len(job.bend_indices),
            part_no=f'P{idx:02d}',
            part_type=part_type,
            bounds_mm=list(b),
            contour_points=[[round(pt[0], 3), round(pt[1], 3)] for pt in prof.points],
            bend_segments=bend_coords,
            holes=holes_list,
            hole_pattern_hints=hole_pattern_hints,
            evidence=part_evidence,
            nearby_texts=nearby_texts[:12],
            local_special_notes=local_special,
            has_local_special_note=has_local_special,
            thickness_sources=thickness_sources,
            thickness_conflict=thickness_conflict,
            text_inside=text_inside,
            inside_texts=list(text_inside[:6]),
            quantity_confirmed=bool(job.quantity_source),
            thickness_confirmed=False,
            pending_items=pending_items,
            review_status='可能是文字框，需排除或确认' if (job.text_frame or text_inside) else ('板厚冲突，待人工裁定' if thickness_conflict else '候选零件，需确认'),
        )
        rows.append(row)
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before:raise ValueError('图纸读取期间发生变化，请重新检查。')
    _store_prepared_sheet_batch(source, before, line_reviews, jobs)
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
