"""Explicit, source-bound drawing details. No inferred production parameters.

Model pick points identify native edges; numerical dimension text is never set.
COM imports stay inside the Windows execution path.
"""
import math
import re
from .native_machine import read_member


def vector(value, count):
    if (not isinstance(value, (list, tuple)) or len(value) != count or
            any(type(v) not in (int, float) or not math.isfinite(v) for v in value)):
        raise ValueError('finite drawing coordinate vector required')
    return list(value)


def expected_dimension(item):
    angular=item.get('kind')=='angular'
    key='expected_degrees' if angular else 'expected_mm'
    other='expected_mm' if angular else 'expected_degrees'
    value=item.get(key)
    if (other in item or type(value) not in (int,float) or not math.isfinite(value) or value<=0 or
            (angular and value>=180)):
        raise ValueError('explicit positive dimension expectation with matching units required (angular <180 degrees)')
    return (1,'rad',math.radians(value)) if angular else (0,'m',value/1000)


EXTENDED_TITLE_BLOCK_FIELDS = frozenset({
    'name',
    'number',
    'material',
    'stage',
    'revision',
    'designer',
    'checker',
    'approver',
    'date',
    'part_code',
    'company',
})


def validate_title_block_fields(title, *, allowed_fields=EXTENDED_TITLE_BLOCK_FIELDS):
    if not isinstance(title, dict) or set(title) - set(allowed_fields):
        raise ValueError('unsupported title block fields')
    for field in title.values():
        if (not isinstance(field, dict) or set(field) != {'value', 'source', 'confirmed'} or
                type(field['confirmed']) is not bool or not isinstance(field['source'], str) or not field['source'] or
                not isinstance(field['value'], str) or not field['value'].strip() or len(field['value']) > 80 or
                any(c in field['value'] for c in '\r\n$')):
            raise ValueError('literal title value, source and explicit confirmation status required')
    return title


def validate_details(details, source_sha256):
    if (not isinstance(source_sha256,str) or not re.fullmatch('[0-9a-f]{64}',source_sha256) or
            not isinstance(details, dict) or details.get('source_sha256') != source_sha256):
        raise ValueError('drawing details must bind the exact source model hash')
    if set(details) - {'source_sha256', 'dimensions', 'title_block'}:
        raise ValueError('unsupported drawing detail fields')
    dimensions = details.get('dimensions', [])
    if not isinstance(dimensions, list) or not 1 <= len(dimensions) <= 64:
        raise ValueError('bounded drawing dimension list required')
    ids = set()
    for item in dimensions:
        if not isinstance(item,dict):raise ValueError('drawing dimension object required')
        if set(item) - {'id', 'view', 'kind', 'references', 'offset_mm', 'expected_mm', 'expected_degrees', 'source'}:
            raise ValueError('unsupported drawing dimension fields')
        if not isinstance(item.get('id'), str) or not item['id'] or item['id'] in ids:
            raise ValueError('unique drawing dimension IDs required')
        ids.add(item['id'])
        if item.get('view') not in {'front', 'top', 'right'} or item.get('kind') not in {'horizontal', 'vertical', 'general','angular'}:
            raise ValueError('standard view and supported dimension kind required')
        vector(item.get('offset_mm'), 2)
        expected_dimension(item)
        if not isinstance(item.get('source'),str) or not item['source'].strip():
            raise ValueError('dimension source required')
        refs = item.get('references')
        if not isinstance(refs, list) or not 1 <= len(refs) <= 2:
            raise ValueError('one or two explicit native edge references required')
        if item['kind']=='angular' and len(refs)!=2:raise ValueError('angular dimension requires two native edges')
        for ref in refs:
            if not isinstance(ref,dict) or set(ref) != {'model_point_mm'}:
                raise ValueError('only model-space edge pick points are supported')
            vector(ref['model_point_mm'], 3)
    validate_title_block_fields(details.get('title_block', {}), allowed_fields={'name', 'number', 'material'})
    return details


def _typed(obj, name):
    from .model_dimensions import _typed as typed
    return typed(obj, name)


def edge_catalog(source):
    """One task-local topology snapshot; never cache COM objects across sessions."""
    part=_typed(source,'IPartDoc');result=[]
    for body in part.GetBodies2(0,True) or []:
        for raw in read_member(_typed(body,'IBody2'),'GetEdges') or []:
            edge=_typed(raw,'IEdge');curve=_typed(read_member(edge,'GetCurve'),'ICurve')
            kind='line' if read_member(curve,'IsLine') else 'circle' if read_member(curve,'IsCircle') else 'other'
            params=read_member(edge,'GetCurveParams2')
            result.append((edge,curve,kind,params,read_member(curve,'CircleParams') if kind=='circle' else None))
    return result


def find_edge(source, point_mm, *, catalog=None):
    """Reject missing/ambiguous topology, including coincident edges.

    Closest curve point is checked in 3D, then line trim limits. This keeps
    collinear short segments and back-face edges from silently substituting.
    """
    point = [v / 1000 for v in vector(point_mm, 3)]
    candidates = []
    if catalog is None:catalog=edge_catalog(source)
    for edge,curve,kind,params,circle in catalog:
        # Cheap local rejection prevents thousands of COM closest-point
        # calls on unrelated edges when annotating a bent part.
        if kind=='line' and params and len(params)>=6:
            if any(point[i]<min(params[i],params[i+3])-1e-7 or point[i]>max(params[i],params[i+3])+1e-7 for i in range(3)):continue
        if kind=='circle' and circle and len(circle)==7:
            delta=[point[i]-circle[i] for i in range(3)]
            if abs(sum(delta[i]*circle[i+3] for i in range(3)))>1e-7 or abs(math.sqrt(sum(v*v for v in delta))-circle[6])>1e-7:continue
        closest = curve.GetClosestPointOn(*point)
        if not closest or len(closest) < 3 or math.dist(point, closest[:3]) > 1e-7:
            continue
        if kind=='line':
            ends = params
            if not ends or len(ends) < 6 or any(point[i] < min(ends[i], ends[i+3])-1e-7 or
                    point[i] > max(ends[i], ends[i+3])+1e-7 for i in range(3)):
                continue
        elif kind=='circle':
            if not params or len(params) < 8 or not circle or len(circle) != 7:
                raise RuntimeError('trimmed circular edge parameter readback missing')
            low, high = float(params[6]), float(params[7])
            if not all(math.isfinite(v) for v in (*params[:8], *circle)) or high < low:
                raise RuntimeError('invalid circular edge parameter interval')
            # ClosestPointOn's extra slots are not GetCurveParams2 U.
            # Check the arc geometrically in its native circle plane.
            span = high-low
            if span < 2*math.pi-1e-7:
                start=[params[i]-circle[i] for i in range(3)]
                end=[params[i+3]-circle[i] for i in range(3)]
                pick=[point[i]-circle[i] for i in range(3)]
                axis=circle[3:6]
                def angle(v):
                    cross=[start[1]*v[2]-start[2]*v[1], start[2]*v[0]-start[0]*v[2], start[0]*v[1]-start[1]*v[0]]
                    return math.atan2(sum(a*b for a,b in zip(axis,cross)),sum(a*b for a,b in zip(start,v)))%(2*math.pi)
                if not math.isclose(angle(end),span,abs_tol=1e-7):
                    raise RuntimeError('unsupported circular trim orientation')
                if angle(pick)>span+1e-7:continue
        else:
            raise ValueError('edge selector supports line and circle geometry only')
        candidates.append(edge)
    if len(candidates) != 1:
        raise RuntimeError(f'edge pick point {point_mm}: expected one native edge, found {len(candidates)}')
    return candidates[0]


def insert_dimensions(driver, drawing, source, views, dimensions, evidence):
    from .drawing_verification import annotation_evidence
    from .model_dimensions import display_dimension_value
    catalog=edge_catalog(source) if dimensions else []
    for item in dimensions:
        driver.guard()
        view = _typed(views[item['view']], 'IView')
        drawing.ClearSelection2(True)
        for index, reference in enumerate(item['references']):
            edge = find_edge(source, reference['model_point_mm'],catalog=catalog)
            if not view.SelectEntity(_typed(edge, 'IEntity'), index > 0):
                raise RuntimeError('native view edge selection failed: ' + item['id'])
        anchor = read_member(view, 'Position')
        x, y = [float(anchor[i])+item['offset_mm'][i]/1000 for i in range(2)]
        method = {'horizontal':'AddHorizontalDimension2', 'vertical':'AddVerticalDimension2',
                  'general':'AddDimension2','angular':'AddDimension2'}[item['kind']]
        display = getattr(drawing, method)(x, y, 0)
        if display is None:
            raise RuntimeError('native dimension creation failed: ' + item['id'])
        actual = display_dimension_value(display)
        parameter_type,unit,value=expected_dimension(item)
        if (actual['parameter_type']!=parameter_type or actual['unit_si'] != unit or actual['overridden'] or
                not math.isclose(actual['value_si'], value, rel_tol=0, abs_tol=1e-8)):
            raise RuntimeError('native dimension differs from source expectation: ' + item['id'] + ' ' + str(actual))
        row = annotation_evidence(display, 'model_dimension', item)
        row['model_dimension'] = actual
        row['drawing_reference_dimension'] = True
        evidence['annotations'].append(row)
    drawing.ClearSelection2(True)


_TITLE_PATTERNS = {
    'name': {'“图样名称”', '图样名称'},
    'number': {'“图样代号”', '图样代号'},
    'material': {'材质 <未指定>', '<未指定>', '材料 <未指定>'},
    'stage': {'“阶段标记”', '阶段标记占位'},
    'revision': {'“版本”', '<版本>'},
    'designer': {'“设计”', '<设计>'},
    'checker': {'“校核”', '<校核>'},
    'approver': {'“批准”', '<批准>'},
    'date': {'“日期”', '<日期>'},
    'part_code': {'“零件代号”', '<零件代号>'},
    'company': {'“单位名称”', '<单位名称>'},
}


def _title_cell_position_mm(field_key, width_mm):
    """GB A2/A3 title-block value cell offsets measured from right edge (mm)."""
    offsets = {
        'material': (width_mm - 90.0, 56.0),
        'stage': (width_mm - 107.0, 32.0),
        'revision': (width_mm - 66.0, 13.5),
        'designer': (width_mm - 172.0, 34.5),
        'checker': (width_mm - 172.0, 27.5),
        'approver': (width_mm - 132.0, 13.5),
        'date': (width_mm - 158.0, 34.5),
        'part_code': (width_mm - 165.0, 56.0),
        'company': (width_mm - 35.0, 56.0),
        'name': (width_mm - 44.0, 36.0),
        'number': (width_mm - 44.0, 22.0),
    }
    return offsets.get(field_key)


def _read_sheet_width_mm(drawing, fallback=594.0):
    try:
        sheet = read_member(drawing, 'GetCurrentSheet')
        props = read_member(sheet, 'GetProperties2')
        if props and len(props) >= 6:
            w = float(props[5]) * 1000.0
            if math.isfinite(w) and w > 0:
                return w
    except Exception:
        pass
    return float(fallback)


def fill_title_block(drawing, fields, *, place_unmatched_title_fields=False, sheet_width_mm=None):
    """Edit known template placeholders, preserving formatting and position.

    When place_unmatched_title_fields=True is opted in (e.g. assembly drawings
    where templates omit single-part material or empty sign-off cells), place a
    positioned note inside the verified GB title-block cell. Never overwrite
    unrelated engineering notes.
    """
    from sw_compat.annotation import set_annotation_position
    from .drawing_verification import annotation_evidence
    sheet_view = read_member(drawing, 'GetFirstView')
    notes = []
    for annotation in read_member(sheet_view, 'GetAnnotations') or []:
        annotation = _typed(annotation, 'IAnnotation')
        if int(read_member(annotation, 'GetType')) == 6:
            note = _typed(read_member(annotation, 'GetSpecificAnnotation'), 'INote')
            notes.append((note, str(read_member(note, 'GetText'))))
    width_mm = float(sheet_width_mm) if sheet_width_mm is not None else _read_sheet_width_mm(drawing)
    rows = []; pending = []
    for key, field in fields.items():
        allowed_texts = _TITLE_PATTERNS.get(key, set())
        matches = [(note, text) for note, text in notes if text.strip() in allowed_texts]
        # The GB A2/A3 template repeats its drawing number in the top border.
        allowed_counts = {1, 2} if key == 'number' else {1}
        value = field['value'] if field['confirmed'] else field['value'] + '（待确认）'
        if len(matches) in allowed_counts:
            for note, old in matches:
                text_to_set = value
                if key == 'material' and (old.startswith('材质 ') or old.startswith('材料 ')):
                    text_to_set = old[:3] + value
                ok = bool(note.SetText(text_to_set))
                if not ok and hasattr(drawing, 'EditTemplate') and hasattr(drawing, 'EditSheet'):
                    drawing.EditTemplate()
                    try:
                        ok = bool(note.SetText(text_to_set))
                    finally:
                        drawing.EditSheet()
                if not ok:
                    raise RuntimeError('native title block update failed: ' + key)
                row = annotation_evidence(note, 'note', {'text': text_to_set, 'title_field': key, **field})
                rows.append(row)
            continue
        if place_unmatched_title_fields and callable(getattr(drawing, 'InsertNote', None)):
            pos_mm = _title_cell_position_mm(key, width_mm)
            if pos_mm is not None:
                text_to_set = ('材质 ' + value) if key == 'material' and not value.startswith(('材质', '材料')) else value
                if hasattr(drawing, 'ClearSelection2'):
                    drawing.ClearSelection2(True)
                note = drawing.InsertNote(text_to_set)
                if note is None:
                    raise RuntimeError('native title block note insert failed: ' + key)
                set_annotation_position(note, pos_mm[0] / 1000.0, pos_mm[1] / 1000.0, 0)
                row = annotation_evidence(note, 'note', {'text': text_to_set, 'title_field': key, **field})
                rows.append(row)
                continue
        pending.append(key)
    return {'fields': fields, 'pending_template_fields': pending, 'annotations': rows,
            'template_note_inventory': [text for _, text in notes], 'manufacturing_approved': False}


def reference_dimensions_verified(data):
    """Recompute explicit coverage and source expectations after native reopen."""
    try:
        details = data['requested']['drawing_details']
        validate_details(details, data['source']['sha256'])
        expected = {item['id']: item for item in details['dimensions']}
        rows = [r for r in data['annotations'] if r.get('kind') == 'model_dimension']
        if not expected or len(rows) != len(expected) or not data.get('annotation_reopen_verified'):
            return False
        if len({r['requested']['id'] for r in rows}) != len(rows):
            return False
        for row in rows:
            item = expected[row['requested']['id']]; dim = row['model_dimension']
            parameter_type,unit,value=expected_dimension(item)
            if (row.get('drawing_reference_dimension') is not True or row.get('reopened') is not True or
                    row['requested'] != item or dim['parameter_type'] != parameter_type or dim['unit_si'] != unit or
                    dim['overridden'] is not False or dim['uses_document_units'] is not True or dim['visibility_state'] != 1 or
                    not math.isclose(dim['value_si'], value, rel_tol=0, abs_tol=1e-8)):
                return False
        return True
    except (KeyError, TypeError, ValueError):
        return False


def title_block_verified(data):
    try:
        req = data.get('requested') or {}
        if 'drawing_details' in req and isinstance(req['drawing_details'], dict):
            fields = req['drawing_details'].get('title_block', {})
        elif 'title_block' in req and isinstance(req['title_block'], dict):
            fields = req['title_block']
        else:
            return False
        title=data['title_block']
        if title['fields']!=fields or title['pending_template_fields']:
            return False
        for key,field in fields.items():
            rows=[r for r in data['annotations'] if r.get('requested',{}).get('title_field')==key]
            if len(rows) not in ({1,2} if key=='number' else {1}):return False
            value=field['value'] if field['confirmed'] else field['value']+'（待确认）'
            allowed_values = {value, '材质 ' + value, '材料 ' + value} if key == 'material' else {value}
            for row in rows:
                requested=row['requested']
                if (row['kind']!='note' or not row.get('reopened') or
                        any(requested[k]!=field[k] for k in ('value','confirmed','source')) or
                        row['text'] not in allowed_values):
                    return False
        return True
    except (KeyError,TypeError,ValueError):return False
