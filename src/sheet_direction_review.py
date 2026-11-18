"""Source-bound operator frame declarations; read-only geometric verification."""
import hashlib
import json
from pathlib import Path

_CODE_FILES=('sheet_direction_review.py','sheet_export_frame.py','sheet_hole_compare.py',
             'sheet_cad_delivery.py','cad_analyzer.py','profile_edit.py',
             'profile_selection.py','profile_sanitize.py')


def _plain(value):
    return json.loads(json.dumps(value,ensure_ascii=False,allow_nan=False))


def _digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,ensure_ascii=False,
                                    separators=(',',':'),allow_nan=False).encode()).hexdigest()


def _code_hashes():
    root=Path(__file__).resolve().parent
    return {name:hashlib.sha256((root/name).read_bytes()).hexdigest() for name in _CODE_FILES}


def _rows(comparison):
    actual={item['profile']:item for item in comparison.get('actual',[])}
    matches={item['source_profile']:item for item in comparison.get('matches',[])}
    rows=[];used=set()
    for expected in comparison.get('expected',[]):
        match=matches.get(expected['profile'])
        observed=actual.get(match['cutting_profile']) if match else None
        row={'source_profile':expected['profile'],'kind':expected['kind'],
             'status':'matched' if observed else 'unmatched',
             'expected':expected,'actual':observed,'deviation':None,
             'cutting_profile':observed['profile'] if observed else None,
             'expected_center':expected['center'],'actual_center':observed['center'] if observed else None,
             'expected_width_mm':expected['width_mm'],'expected_length_mm':expected['length_mm'],
             'actual_width_mm':observed['width_mm'] if observed else None,
             'actual_length_mm':observed['length_mm'] if observed else None}
        if observed:
            used.add(observed['profile'])
            row['deviation']={
                'center_dx_mm':observed['center'][0]-expected['center'][0],
                'center_dy_mm':observed['center'][1]-expected['center'][1],
                'width_mm':observed['width_mm']-expected['width_mm'],
                'length_mm':observed['length_mm']-expected['length_mm'],
                'endpoint_error_mm':match['endpoint_error_mm']}
        rows.append(row)
    return rows,[item for item in actual.values() if item['profile'] not in used]


def preview_frame_review(source,cutting,profile,*,axis_map,scale=None,preserve_holes=False,tolerance_mm=.02):
    """Evaluate a user-selected outer-compatible frame without approving it.

    A mismatching hole pattern remains a mismatching report. It never triggers
    a search for a different frame or guessed nearest-hole correspondence.
    """
    from sheet_export_frame import check_export_holes
    from sheet_hole_compare import AXIS_MAPS,compare_sheet_holes
    if not isinstance(axis_map,str) or axis_map not in AXIS_MAPS:
        raise ValueError('请明确选择坐标方向，不自动按孔位拟合方向')
    source=str(Path(source).expanduser().resolve(strict=True))
    cutting=str(Path(cutting).expanduser().resolve(strict=True))
    if Path(source).samefile(cutting):raise ValueError('来源图纸与导出图纸必须是不同文件，不能自我对照')
    code=_code_hashes()
    outer=check_export_holes(source,cutting,profile,scale=scale,
                             preserve_holes=preserve_holes,tolerance_mm=tolerance_mm)
    candidates=outer.get('candidate_axis_maps',[])
    if axis_map not in candidates:
        raise ValueError('所选方向与外轮廓不一致，或外轮廓尚不支持核对')
    comparison=compare_sheet_holes(source,cutting,profile=profile,axis_map=axis_map,
                                   scale=scale,preserve_holes=preserve_holes,tolerance_mm=tolerance_mm)
    from cad_analyzer import analyze_cad_file,primitive_bounds
    bounds=primitive_bounds(analyze_cad_file(source).profiles[profile-1])
    size=((bounds[2]-bounds[0])*(scale if scale is not None else 1),
          (bounds[3]-bounds[1])*(scale if scale is not None else 1))
    ix,iy,_,_=AXIS_MAPS[axis_map]
    expected_size=(size[ix],size[iy]);actual_size=comparison['cutting_audit']['size_mm']
    dimensions=[{'name':name,'expected_mm':expected,'actual_mm':actual,
                 'deviation_mm':actual-expected,'within_tolerance':abs(actual-expected)<=tolerance_mm}
                for name,expected,actual in zip(('width','height'),expected_size,actual_size)]
    if comparison['file_sha256']!=outer['file_sha256'] or _code_hashes()!=code:
        raise ValueError('核对期间文件或程序发生变化，请重新预览')
    for name,sha in comparison['file_sha256'].items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest()!=sha:
            raise ValueError('核对期间图纸变化，请重新预览')
    rows,unmatched=_rows(comparison)
    preview=_plain({'schema_version':1,
        'request':{'source':source,'cutting':cutting,'profile':profile,'axis_map':axis_map,
                   'scale':scale,'preserve_holes':preserve_holes,'tolerance_mm':tolerance_mm},
        'file_sha256':comparison['file_sha256'],'code_sha256':code,
        'candidate_axis_maps':candidates,'outer_frame_status':outer['status'],
        'comparison':comparison,'dimensions':dimensions,'hole_rows':rows,'unmatched_actual':unmatched,
        'geometry_matches_declared_frame':comparison['geometry_matches_declared_frame'],
        'confirmed':False,'native_api_transform_verified':False,'production_approved':False})
    preview['preview_sha256']=_digest(preview)
    return preview


def confirm_frame_review(preview,*,confirmed_by,evidence_note):
    """Record an explicit operator declaration, including mismatch evidence."""
    if not isinstance(confirmed_by,str) or not 1<=len(confirmed_by.strip())<=120:
        raise ValueError('请填写审核人（1–120字）')
    if not isinstance(evidence_note,str) or not 1<=len(evidence_note.strip())<=2000:
        raise ValueError('请填写方向依据，例如对应基准边和原点；不能仅以孔位相似判断方向')
    if not isinstance(preview,dict) or not isinstance(preview.get('request'),dict):
        raise ValueError('无有效预览，请重新核对')
    try:
        fresh=preview_frame_review(**preview['request'])
        if _plain(preview)!=fresh:raise ValueError('文件、参数、程序或预览已变化，请重新核对')
    except TypeError as error:
        raise ValueError('预览参数无效，请重新核对') from error
    record=dict(fresh,confirmed=True,confirmed_by=confirmed_by.strip(),evidence_note=evidence_note.strip(),
                frame_basis='operator_declared_outer_compatible_not_native_transform',
                status='operator_frame_confirmed_geometry_matched' if fresh['geometry_matches_declared_frame'] else 'operator_frame_confirmed_geometry_mismatch')
    record['record_sha256']=_digest(record)
    return record


def save_frame_review(record,path):
    """Revalidate then create a separate immutable review, never edit manifests."""
    if not isinstance(record,dict):raise ValueError('审核记录无效')
    preview={k:v for k,v in record.items() if k not in
             ('confirmed_by','evidence_note','frame_basis','status','record_sha256')}
    preview['confirmed']=False
    expected=confirm_frame_review(preview,confirmed_by=record.get('confirmed_by'),
                                  evidence_note=record.get('evidence_note'))
    if _plain(record)!=expected:raise ValueError('审核记录已变化，请重新确认')
    destination=Path(path).expanduser().resolve()
    if destination.suffix.lower()!='.json':raise ValueError('审核记录请另存为新的 JSON 文件')
    if str(destination) in record['file_sha256']:raise ValueError('不能覆盖来源图纸')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with destination.open('x',encoding='utf-8') as stream:
        json.dump(record,stream,ensure_ascii=False,indent=2,allow_nan=False)
    return destination
