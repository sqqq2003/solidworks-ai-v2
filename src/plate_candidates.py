"""Read-only eligibility inventory; no guessed production parameters or CAD calls."""
from pathlib import Path

REASONS={'bends_present':'含折弯，不能当纯平板改型','line_roles_pending':'折弯/焊接线用途待核对',
 'non_rectangular':'外形不是本入口支持的轴向矩形','pattern_not_supported':'孔槽组合不适用当前阵列改型',
 'row_direction':'单排孔方向不是X正向'}


def assess_plate_candidates(analysis):
    from batch_export import discover_sheet_parts
    from cad_analyzer import primitive_bounds
    from profile_selection import contained_hole_indices
    from solidworks_generator import axis_aligned_rect_bounds
    from native_hole_patterns import plan_native_hole_cuts
    from hole_patterns import detect_hole_patterns
    from sheet_metal_pipeline import file_hash
    source_hash=file_hash(analysis.path);parts=[];excluded=[]
    jobs=discover_sheet_parts(analysis)
    if len(jobs)>256:raise ValueError('图纸零件候选超过预检上限，请先分区。')
    for job in jobs:
        if job.text_frame:
            excluded.append({'profile':job.profile_index+1,'reason':'含文字的轮廓暂不自动列为零件，需核对是否说明框'});continue
        profile=analysis.profiles[job.profile_index];bounds=primitive_bounds(profile)
        holes=[analysis.profiles[index] for index in contained_hole_indices(analysis.profiles,job.profile_index)]
        rectangle=axis_aligned_rect_bounds(profile) is not None
        routing=plan_native_hole_cuts([(hole,()) for hole in holes],rectangular_blank=rectangle,origin_xy_mm=[0,0])
        cut_jobs=routing['jobs'];pattern=cut_jobs[0]['pattern'] if len(cut_jobs)==1 else None
        reasons=[]
        if job.bend_indices:reasons.append('bends_present')
        if job.line_role_pending:reasons.append('line_roles_pending')
        if not rectangle:reasons.append('non_rectangular')
        if pattern is None or pattern['type'] not in {'rectangular','linear'}:reasons.append('pattern_not_supported')
        elif pattern['type']=='linear' and (abs(pattern['direction_xy'][0]-1)>1e-10 or abs(pattern['direction_xy'][1])>1e-10):
            reasons.append('row_direction')
        circles=[{'id':str(i),'center':hole.circle_center,'radius':hole.circle_radius} for i,hole in enumerate(holes)
                 if hole.kind=='CIRCLE' and hole.circle_center is not None and hole.circle_radius is not None]
        detected=detect_hole_patterns(circles,scope='profile-'+str(job.profile_index+1))
        parts.append({'profile':job.profile_index+1,'size_mm':[bounds[2]-bounds[0],bounds[3]-bounds[1]],
            'hole_count':len(holes),'bend_count':len(job.bend_indices),'bend_indices':list(job.bend_indices),
            'geometry_supported':not reasons,'blocked_reasons':reasons,'reasons':[REASONS[key] for key in reasons],
            'ordinary_flat_candidate':not job.bend_indices and not job.line_role_pending,
            'pattern_candidates':[{'type':p['type'],'radius_mm':p['radius_mm'],
               'count':p.get('count',p.get('counts')),'pitch_mm':p.get('pitch_mm',p.get('pitch_xy_mm'))} for p in detected['patterns']],
            'thickness_hint':{'value_mm':job.thickness_mm,'source':job.thickness_source,'confirmed':False},
            'manufacturing_approved':False})
    if file_hash(analysis.path)!=source_hash:raise ValueError('预检时源图发生变化，请重新读取。')
    return {'source_sha256':source_hash,'layout':analysis.layout_name,'units_name':analysis.units_name,
            'parts':parts,'excluded':excluded,'cad_executed':False,'manufacturing_approved':False}
