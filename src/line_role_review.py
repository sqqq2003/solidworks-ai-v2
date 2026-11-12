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


def load_line_role_review(path):
    path=Path(path).resolve(strict=True)
    if not path.is_file() or path.stat().st_size>512*1024:raise ValueError('review file must be at most 512 KB')
    with path.open('rb') as stream:data=stream.read(512*1024+1)
    if len(data)>512*1024:raise ValueError('review file must be at most 512 KB')
    result=json.loads(data.decode('utf-8-sig'))
    if not isinstance(result,dict):raise ValueError('review file must contain an object')
    return result
