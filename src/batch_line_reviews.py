"""Per-profile references to existing operator reviews; no approval creation."""
import hashlib
from pathlib import Path


def read_batch_review_bindings(source,entries):
    from line_role_review import load_line_role_review
    from sheet_metal_pipeline import code_hash,digest
    if not isinstance(entries,list) or len(entries)>400:raise ValueError('批量逐件审核清单必须为列表，最多400项')
    source=Path(source).resolve(strict=True);source_hash=hashlib.sha256(source.read_bytes()).hexdigest()
    result={}
    for entry in entries:
        if not isinstance(entry,dict) or set(entry)!={'profile','path','file_sha256'}:raise ValueError('批量审核引用字段无效')
        profile=entry['profile']
        if type(profile) is not int or profile<1 or profile-1 in result:raise ValueError('逐件审核轮廓编号无效或重复')
        if not isinstance(entry['file_sha256'],str):raise ValueError('逐件审核需要文件哈希')
        review=load_line_role_review(entry['path'],expected_file_sha256=entry['file_sha256'])
        if (review.get('source_sha256')!=source_hash or review.get('profile_index')!=profile-1 or
                review.get('code_sha256')!=code_hash() or review.get('confirmed') is not True or
                review.get('review_sha256')!=digest({k:v for k,v in review.items() if k!='review_sha256'})):
            raise ValueError('逐件审核与来源、轮廓、代码或确认状态不符，请重新核对')
        result[profile-1]=review
    return result


def load_batch_line_reviews(analysis,entries):
    from line_role_review import resolve_line_role_review
    from profile_selection import outermost_containing_profile_index
    reviews=read_batch_review_bindings(analysis.path,entries)
    for index,review in reviews.items():
        if not 0<=index<len(analysis.profiles) or outermost_containing_profile_index(analysis.profiles,index)!=index:
            raise ValueError('逐件审核必须绑定零件外轮廓')
        resolve_line_role_review(analysis,index,review)
    return reviews


def cli_batch_reviews(args,analysis):
    import json
    raw=getattr(args,'batch_line_reviews',None)
    if raw is None:return {}
    if len(raw)>400 or any(len(value)>8192 for value in raw):raise ValueError('批量审核引用过多或过长')
    try:entries=[json.loads(value) for value in raw]
    except (ValueError,TypeError) as error:raise ValueError('批量审核引用JSON无效') from error
    return load_batch_line_reviews(analysis,entries)
