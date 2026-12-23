"""Bounded Chinese request parser; unsupported language returns confirmation items."""
import re


def parse_request(text):
    if not isinstance(text,str) or not text.strip():raise ValueError('nonempty design instruction required')
    matches=re.findall(r'(?:总长(?:度)?|总长度)\s*(?:改为|改成|为|=)?\s*(\d+(?:\.\d+)?)\s*(mm|毫米)',text,re.I)
    missing=[];target=None
    if len(matches)!=1:missing.append('one explicit overall length in mm')
    else:
        target=float(matches[0][0])
        if target<=0:raise ValueError('positive overall length required')
    if '滚筒' not in text:missing.append('supported machine/part identity')
    protections=[]
    if '轴径不变' in text:protections.append('shaft_diameter')
    if re.search(r'两端(?:安装)?结构不变',text):protections.append('shaft_end_installation_interfaces')
    if not protections:missing.append('explicit protected interface requirements')
    return {'part_kind':'roller' if '滚筒' in text else None,'target_overall_mm':target,'units':'mm','protected_requirements':protections,
        'source_text':text,'pending_confirmation':missing+['confirm native parameter bindings and actual interface inventory'],
        'status':'review_required','native_write_allowed':False,'cad_executed':False}


def instruction_request(request):
    import hashlib,json
    parsed=parse_request(request['text'])
    return {'parsed':parsed,'native_write_allowed':False,'cad_executed':False,
            'status':'review_required','request_sha256':hashlib.sha256(json.dumps(request,ensure_ascii=False,sort_keys=True).encode()).hexdigest()}


def parse_existing_part_resize(text):
    """Recognize a complete relative resize request for a user-selected model."""
    match = re.fullmatch(
        r'(?:请)?(?:把|将)?(?:这根|这个|该)?(?:原件|原模型)?(?:滚筒|方管)'
        r'(?:的)?(?:总长)?\s*(加长|缩短)\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)[。！!，,\s]*',
        text.strip(), re.IGNORECASE,
    )
    if match is None:
        return None
    import math
    amount = float(match[2])
    if not math.isfinite(amount) or amount <= 0:
        return None
    return amount if match[1] == '加长' else -amount


def parse_sheet_part_resize(text):
    """Recognize an explicit length adjustment instruction for the selected sheet part."""
    import math
    if not isinstance(text, str) or not text.strip():
        return None
    stripped = text.strip()
    if '滚筒' in stripped or '方管' in stripped:
        return None

    rel_matches = re.findall(
        r'(?:请)?(?:把|将)?(?:这件|这块(?:板|钣金)?|当前(?:零件|轮廓|这件)?|该(?:零件|件))?'
        r'(?:的)?(?:总长|长度)?\s*(加长|缩短)\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)',
        stripped,
        re.IGNORECASE,
    )
    abs_matches = re.findall(
        r'(?:请)?(?:把|将)?(?:这件|这块(?:板|钣金)?|当前(?:零件|轮廓|这件)?|该(?:零件|件))?'
        r'(?:的)?(?:总长|长度)\s*(?:改为|改成|调为|调成|为|=)\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)',
        stripped,
        re.IGNORECASE,
    )
    if len(re.findall(r'\d+(?:\.\d+)?\s*(?:mm|毫米)', stripped, re.IGNORECASE)) != 1:
        return None
    if len(rel_matches) + len(abs_matches) != 1:
        return None

    delta_mm = None
    target_length_mm = None
    if rel_matches:
        op, raw_val = rel_matches[0]
        val = float(raw_val)
        if not math.isfinite(val) or val <= 0:
            return None
        delta_mm = val if op == '加长' else -val
    else:
        val = float(abs_matches[0])
        if not math.isfinite(val) or val <= 0:
            return None
        target_length_mm = val

    keep_pos = ('保持孔位' in stripped) or ('孔位不变' in stripped)
    uniform = ('等比缩放' in stripped) or ('等比例' in stripped)
    prop = ('孔位同比' in stripped)
    if sum((keep_pos, uniform, prop)) > 1:
        return None

    mode = None
    preserve_hole_size = None
    if keep_pos:
        mode = 'length_keep_holes'
        preserve_hole_size = True
    elif uniform:
        mode = 'uniform_scale'
        preserve_hole_size = not any(k in stripped for k in ('孔径随', '孔也缩放', '孔随外形'))
    elif prop:
        mode = 'length_proportional_holes'
        preserve_hole_size = True

    return {
        'delta_mm': delta_mm,
        'target_length_mm': target_length_mm,
        'mode': mode,
        'preserve_hole_size': preserve_hole_size,
    }
