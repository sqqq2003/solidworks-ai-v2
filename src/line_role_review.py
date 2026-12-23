"""Host-controlled, source-bound per-line review. No AI approval tool is exposed."""
from dataclasses import asdict
import json
from pathlib import Path


def candidate_indices(analysis, profile_index):
    from profile_selection import contained_hole_indices
    from solidworks_generator import profile_bend_indices
    if type(profile_index) is not int or not 0<=profile_index<len(analysis.profiles):
        raise ValueError('review profile does not exist')
    return tuple(profile_bend_indices(analysis.profiles[profile_index],analysis.bend_lines,
        [analysis.profiles[i] for i in contained_hole_indices(analysis.profiles,profile_index)]))


def make_line_role_review(analysis, profile_index, roles=None, *, confirmed=False, confirmed_by=''):
    from sheet_metal_pipeline import digest,analysis_hash,code_hash,file_hash
    if type(confirmed) is not bool or not isinstance(confirmed_by,str) or len(confirmed_by)>120:
        raise ValueError('explicit review confirmation and bounded operator identity required')
    if confirmed and not confirmed_by.strip():raise ValueError('confirmed review requires operator identity')
    indices=candidate_indices(analysis,profile_index)
    if roles is None:roles={i:'unreviewed' for i in indices}
    if not isinstance(roles,dict):raise ValueError('line roles must be an object')
    normalized={}
    for raw,role in roles.items():
        if type(raw) is int:index=raw
        elif isinstance(raw,str) and raw.isascii() and raw.isdigit():index=int(raw)
        else:raise ValueError('line index must be an integer')
        if index in normalized or role not in ('bend','reverse_bend','mark','annotation','unreviewed'):
            raise ValueError('duplicate line index or unsupported role')
        normalized[index]=role
    if set(normalized)!=set(indices):raise ValueError('review must classify every selected-profile candidate exactly once')
    if confirmed and 'unreviewed' in normalized.values():raise ValueError('unreviewed lines cannot be confirmed')
    result={'schema_version':1,'profile_index':profile_index,'source_sha256':file_hash(analysis.path),
        'analysis_sha256':analysis_hash(analysis),'code_sha256':code_hash(),
        'confirmed':confirmed,'confirmed_by':confirmed_by.strip(),'native_write_allowed':False,
        'lines':[{'bend_index':i,'role':normalized[i],'geometry_sha256':digest(asdict(analysis.bend_lines[i])),
                  'start':list(analysis.bend_lines[i].points[0]),'end':list(analysis.bend_lines[i].points[-1])} for i in indices]}
    result['review_sha256']=digest(result)
    return result


def resolve_line_role_review(analysis,profile_index,review,*,require_confirmed=True):
    from sheet_metal_pipeline import digest
    if not isinstance(review,dict) or not isinstance(review.get('lines'),list):
        raise ValueError('invalid line role review')
    try:
        roles={line['bend_index']:line['role'] for line in review['lines']}
        if len(roles)!=len(review['lines']):raise ValueError('duplicate reviewed line')
        expected=make_line_role_review(analysis,profile_index,roles,
            confirmed=review['confirmed'],confirmed_by=review['confirmed_by'])
    except (KeyError,TypeError) as error:
        raise ValueError('malformed line role review') from error
    if review!=expected or review.get('review_sha256')!=digest({k:v for k,v in review.items() if k!='review_sha256'}):
        raise ValueError('source, geometry, profile, code or review changed; review again')
    if require_confirmed and not expected['confirmed']:raise ValueError('line role review is not confirmed')
    return {'bend_indices':tuple(i for i,role in roles.items() if role in ('bend','reverse_bend')),
            'reverse_bend_indices':tuple(i for i,role in roles.items() if role=='reverse_bend'),
            'excluded_indices':tuple(i for i,role in roles.items() if role in ('mark','annotation')),
            'confirmed':expected['confirmed'],'review_sha256':expected['review_sha256']}


def load_line_role_review(path, *, expected_file_sha256=None):
    path=Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size>512*1024:raise ValueError('review file must be at most 512 KB')
    with path.open('rb') as stream:data=stream.read(512*1024+1)
    if len(data)>512*1024:raise ValueError('review file must be at most 512 KB')
    if expected_file_sha256 is not None:
        import hashlib,re
        if not isinstance(expected_file_sha256,str) or not re.fullmatch('[0-9a-f]{64}',expected_file_sha256):raise ValueError('invalid expected review file hash')
        if hashlib.sha256(data).hexdigest()!=expected_file_sha256:raise ValueError('逐线审核文件已变化，请重新审核并加入队列。')
    result=json.loads(data.decode('utf-8-sig'))
    if not isinstance(result,dict):raise ValueError('review file must contain an object')
    return result


def read_line_role_snapshot(source,profile_index):
    from cad_analyzer import analyze_dxf
    from sheet_metal_pipeline import file_hash
    source=Path(source).expanduser().resolve(strict=True)
    if source.suffix.lower()!='.dxf':raise ValueError('逐线核对请使用DXF工作副本')
    before=file_hash(source);analysis=analyze_dxf(source)
    from profile_selection import outermost_containing_profile_index
    if type(profile_index) is not int or not 0<=profile_index<len(analysis.profiles) or outermost_containing_profile_index(analysis.profiles,profile_index)!=profile_index:
        raise ValueError('请选择零件外轮廓编号，不能审核内部孔轮廓')
    snapshot=make_line_role_review(analysis,profile_index)
    if len(snapshot['lines'])>512:raise ValueError('候选线超过512条，请先分区再核对')
    if snapshot['source_sha256']!=before:raise ValueError('图纸读取期间发生变化，请重新读取')
    return analysis,snapshot


def save_line_role_record(analysis,snapshot,roles,destination,*,confirmed=False,confirmed_by=''):
    resolve_line_role_review(analysis,snapshot['profile_index'],snapshot,require_confirmed=False)
    review=make_line_role_review(analysis,snapshot['profile_index'],roles,confirmed=confirmed,confirmed_by=confirmed_by)
    if any(review[key]!=snapshot[key] for key in ('source_sha256','analysis_sha256','code_sha256')):
        raise ValueError('图纸或建模代码已变化，请重新读取并核对')
    data=json.dumps(review,ensure_ascii=False,indent=2).encode('utf-8')
    if len(data)>512*1024:raise ValueError('逐线审核记录过大')
    destination=Path(destination).expanduser().resolve()
    if destination.suffix.lower()!='.json':raise ValueError('审核记录请保存为新的JSON文件')
    destination.parent.mkdir(parents=True,exist_ok=True)
    with destination.open('xb') as stream:stream.write(data)
    return review


def audit_line_role_review_text_evidence(analysis, profile_index, review, *, callout_analysis=None):
    """核验逐线审核中标定的焊接/打码线与反刀折弯是否具备图纸文字依据，并保留未解歧义。"""
    from batch_line_scope import analyze_special_note_spatial_scope
    from drawing_notes import line_instruction_intent

    resolved = resolve_line_role_review(analysis, profile_index, review, require_confirmed=False)
    scope = analyze_special_note_spatial_scope(analysis)
    prof_scope = (scope.get('profiles') or {}).get(profile_index, {})
    local_notes = list(prof_scope.get('local_special_notes') or ())
    global_notes = list(scope.get('global_unpositioned_special_notes') or ())

    # 收集全图与当前轮廓作用域可验证的特殊工艺文字
    available_texts = []
    for raw in list(getattr(analysis, 'texts', ()) or ()):
        s = str(raw or '').strip()
        if s and s not in available_texts:
            available_texts.append(s)
    for te in list(getattr(analysis, 'text_entities', ()) or ()):
        s = str(getattr(te, 'text', '') or '').strip()
        if s and s not in available_texts:
            available_texts.append(s)

    scoped_intents = {n.get('instruction_hint') for n in local_notes + global_notes}
    all_intents = {line_instruction_intent(t) for t in available_texts} - {None}

    linked_entries = [
        e for e in (callout_analysis or {}).get('entries', ())
        if e.get('status') == 'linked_candidate'
    ]
    unresolved_callouts = [
        e for e in (callout_analysis or {}).get('entries', ())
        if e.get('status') != 'linked_candidate'
    ]

    mark_indices = [
        int(row['bend_index']) for row in review['lines']
        if row['role'] == 'mark'
    ]
    reverse_indices = [
        int(row['bend_index']) for row in review['lines']
        if row['role'] == 'reverse_bend'
    ]

    missing_evidence_items = []
    has_mark_text = bool({'non_bend_mark', 'weld_instruction'} & (scoped_intents | all_intents))
    if mark_indices and not has_mark_text:
        missing_evidence_items.append({
            'role': 'mark',
            'bend_indices': mark_indices,
            'reason': 'mark_role_missing_text_evidence',
        })

    has_reverse_text = bool('reverse_bend' in (scoped_intents | all_intents))
    if reverse_indices and not has_reverse_text:
        missing_evidence_items.append({
            'role': 'reverse_bend',
            'bend_indices': reverse_indices,
            'reason': 'reverse_bend_missing_text_evidence',
        })

    explicit_ambiguities = list(prof_scope.get('line_ambiguities') or ())
    if 'ambiguous_mark_note' in all_intents:
        explicit_ambiguities.append({
            'reason': 'ambiguous_mark_note_present_in_drawing',
            'texts': [t for t in available_texts if line_instruction_intent(t) == 'ambiguous_mark_note'],
        })
    for entry in unresolved_callouts:
        explicit_ambiguities.append({
            'reason': 'unresolved_callout_' + str(entry.get('status', 'unresolved')),
            'intent': entry.get('intent'),
            'source_texts': list(entry.get('source_texts') or ()),
            'reasons': list(entry.get('ambiguity_reasons') or entry.get('pending') or ()),
        })

    return {
        'schema_version': 1,
        'profile_index': profile_index,
        'review_sha256': resolved['review_sha256'],
        'mark_indices': mark_indices,
        'reverse_bend_indices': reverse_indices,
        'linked_callout_count': len(linked_entries),
        'has_mark_text_evidence': has_mark_text,
        'has_reverse_bend_text_evidence': has_reverse_text,
        'missing_evidence_items': missing_evidence_items,
        'has_missing_text_evidence': bool(missing_evidence_items),
        'explicit_ambiguities': explicit_ambiguities,
        'production_approved': False,
    }
