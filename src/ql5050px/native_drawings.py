"""Manufacturing SLDDRW/DXF adapter with explicit, mapped selection references."""
from pathlib import Path
import math
from .native_machine import NativeMachineDriver, read_member
from .native_exports import NativeExportsMixin
from .drawing_layout import DrawingAnnotationsMixin
from .assembly_builder import finite
from .drawing_verification import (lock_view_layout,verify_view_layout,
                                  annotation_evidence,verify_annotation_evidence)
import re
from sw_compat.annotation import read_annotation_position,set_annotation_position

_DESCRIPTION_PROP_NAMES = ('说明', 'Description', '规格', 'Specification', '材料', 'Material', 'PartCategory')


def sanitize_bom_text(value):
    from batch_drawing_export import sanitize_bom_cell_text
    return sanitize_bom_cell_text(value)


def _any_oleobj(*objs):
    return any(obj is not None and '_oleobj_' in getattr(obj, '__dict__', {}) for obj in objs)


def _optional_typelib(*objs):
    if _any_oleobj(*objs):
        import solidworks_generator as sw
        return sw.ensure_solidworks_typelib()
    return None


def _as_iface(module, obj, interface_name):
    if module is not None and obj is not None and '_oleobj_' in getattr(obj, '__dict__', {}):
        import solidworks_generator as sw
        return sw._as_interface(module, obj, interface_name)
    return obj


def _set_bom_cell(native_table, row_idx, col_idx, text):
    if hasattr(native_table, 'SetText') and callable(getattr(native_table, 'SetText')):
        native_table.SetText(row_idx, col_idx, str(text))
        return
    ole = getattr(native_table, '_oleobj_', None)
    if ole is not None:
        import pythoncom
        dispid = ole.GetIDsOfNames('Text')
        ole.Invoke(dispid, 0, pythoncom.DISPATCH_PROPERTYPUT, 0, row_idx, col_idx, str(text))
        return
    raise RuntimeError('BOM table cell setter unavailable')


def _read_table_cells(native_table, rows, cols):
    cells = []
    for r in range(rows):
        row_vals = []
        for c in range(cols):
            raw = None
            if hasattr(native_table, 'DisplayedText') and callable(getattr(native_table, 'DisplayedText')):
                try:
                    raw = native_table.DisplayedText(r, c)
                except Exception:
                    raw = None
            if raw is None or not str(raw).strip():
                raw = native_table.Text(r, c)
            row_vals.append(sanitize_bom_text(raw))
        cells.append(row_vals)
    return cells


def _is_placeholder_desc(val):
    s = sanitize_bom_text(val)
    if not s or s == '-':
        return True
    folded = s.casefold()
    stripped_u = s.lstrip('"').upper()
    if stripped_u.startswith(('$PRP', 'SW-')):
        return True
    return ('<未指定>' in s) or ('not specified' in folded)


def _read_custom_prop(ext, config_name, prop_name, module=None):
    try:
        mgr = ext.CustomPropertyManager(config_name)
    except Exception:
        return ''
    if mgr is None:
        return ''
    mgr = _as_iface(module, mgr, 'ICustomPropertyManager')
    for meth in ('Get6', 'Get5', 'Get4'):
        fn = getattr(mgr, meth, None)
        if fn is None:
            continue
        try:
            res = fn(prop_name, False)
            if isinstance(res, tuple):
                str_vals = [sanitize_bom_text(item) for item in res if isinstance(item, str)]
                # Get6/Get5/Get4 返回 [ValOut, ResolvedValOut]：仅当 ResolvedValOut 为空时才可看 ValOut；
                # 若 ResolvedValOut 已明确为未指定占位符，禁止回退到原始表达式 ValOut（如 "SW-Material@..."）
                if len(str_vals) >= 2:
                    raw_val, resolved_val = str_vals[0], str_vals[1]
                    if resolved_val:
                        candidates = [resolved_val]
                    else:
                        candidates = [raw_val]
                else:
                    candidates = str_vals
            elif isinstance(res, str):
                candidates = [sanitize_bom_text(res)]
            else:
                candidates = []
            for val in candidates:
                if not _is_placeholder_desc(val):
                    return val
            return ''
        except Exception:
            continue
    return ''


def collect_component_descriptions(source_model, module=None):
    """只读读取装配体活跃组件文档的真实自定义属性说明，无属性则返回空，绝不伪造。"""
    descriptions = {}
    if source_model is None:
        return descriptions
    asm_target = _as_iface(module, source_model, 'IAssemblyDoc') if (module is not None and int(read_member(source_model, 'GetType')) == 2) else source_model
    get_comps = getattr(asm_target, 'GetComponents', None)
    if not callable(get_comps):
        model_iface = _as_iface(module, source_model, 'IModelDoc2') if module is not None else source_model
        ext = None
        try:
            ext = read_member(model_iface, 'Extension')
        except Exception:
            ext = getattr(model_iface, 'Extension', None)
        if ext is not None:
            cfg = ''
            try:
                mgr = read_member(model_iface, 'ConfigurationManager')
                acfg = read_member(mgr, 'ActiveConfiguration') if mgr is not None else None
                cfg = str(read_member(acfg, 'Name') or '') if acfg is not None else ''
            except Exception:
                cfg = ''
            for prop in _DESCRIPTION_PROP_NAMES:
                val = (_read_custom_prop(ext, cfg, prop, module=module) if cfg else '') or _read_custom_prop(ext, '', prop, module=module)
                if val:
                    path_str = str(read_member(model_iface, 'GetPathName') or '')
                    if path_str:
                        descriptions[Path(path_str).stem] = val
                    break
        return descriptions
    comps = get_comps(False) or ()
    for raw_c in comps:
        try:
            comp = _as_iface(module, raw_c, 'IComponent2')
            if bool(read_member(comp, 'IsSuppressed')):
                continue
            c_doc = read_member(comp, 'GetModelDoc2')
            if c_doc is None:
                continue
            c_doc = _as_iface(module, c_doc, 'IModelDoc2') if module is not None else c_doc
            c_path = str(read_member(comp, 'GetPathName') or '')
            stem = Path(c_path).stem if c_path else str(read_member(comp, 'Name2') or '').rsplit('-', 1)[0]
            if not stem or stem in descriptions:
                continue
            cfg = ''
            try:
                cfg = str(read_member(comp, 'ReferencedConfiguration') or '')
            except Exception:
                cfg = ''
            try:
                ext = read_member(c_doc, 'Extension')
            except Exception:
                ext = getattr(c_doc, 'Extension', None)
            if ext is None:
                continue
            parts = []
            for prop in _DESCRIPTION_PROP_NAMES:
                val = (_read_custom_prop(ext, cfg, prop, module=module) if cfg else '') or _read_custom_prop(ext, '', prop, module=module)
                if val and val not in parts:
                    parts.append(val)
                if len(parts) >= 2:
                    break
            if parts:
                descriptions[stem] = ' | '.join(parts)
        except Exception:
            continue
    return descriptions


def populate_bom_table_descriptions(
    native_table,
    cells,
    *,
    explicit_descriptions=None,
    model_descriptions=None,
):
    from batch_drawing_export import parse_bom_quantities
    parsed = parse_bom_quantities(cells)
    desc_col = parsed.get('desc_col')
    part_col = parsed.get('part_col')
    item_col = parsed.get('item_col', 0)
    explicit = dict(explicit_descriptions or {})
    model_map = dict(model_descriptions or {})
    filled = []
    still_missing = []
    if desc_col is None:
        return cells, {'filled': filled, 'missing_descriptions': [], 'reason': 'bom_has_no_description_column'}
    updated = [list(r) for r in cells]
    existing_values = {}
    planned_writes = []
    for r_idx in range(1, len(updated)):
        row = updated[r_idx]
        part_key = sanitize_bom_text(row[part_col]) if part_col < len(row) else ''
        item_no = sanitize_bom_text(row[item_col]) if item_col < len(row) else str(r_idx)
        cur_desc = sanitize_bom_text(row[desc_col]) if desc_col < len(row) else ''
        if not _is_placeholder_desc(cur_desc):
            existing_values[r_idx] = cur_desc
            continue
        chosen = None
        source = None
        if part_key in explicit:
            chosen = sanitize_bom_text(explicit[part_key])
            source = 'explicit_bom_descriptions'
        elif part_key in model_map:
            chosen = sanitize_bom_text(model_map[part_key])
            source = 'model_custom_properties'
        if chosen and not _is_placeholder_desc(chosen):
            planned_writes.append((r_idx, item_no, part_key, chosen, source))
        elif part_key:
            still_missing.append({'item_no': item_no, 'part_key': part_key})

    if planned_writes:
        col_type = None
        if hasattr(native_table, 'GetColumnType3'):
            try:
                col_info = native_table.GetColumnType3(desc_col, False)
                raw_ct = col_info[0] if isinstance(col_info, tuple) else col_info
                if raw_ct is not None:
                    col_type = int(raw_ct)
            except Exception:
                col_type = None
        if col_type == 204:
            header_title = updated[0][desc_col] if desc_col < len(updated[0]) else '说明'
            if hasattr(native_table, 'GetColumnTitle2'):
                try:
                    t_val = sanitize_bom_text(native_table.GetColumnTitle2(desc_col, False))
                    if t_val:
                        header_title = t_val
                except Exception:
                    pass
            switched = False
            if hasattr(native_table, 'SetColumnType3'):
                try:
                    native_table.SetColumnType3(desc_col, 0, False, '')
                    switched = True
                except Exception:
                    switched = False
            if not switched and hasattr(native_table, 'SetColumnType2'):
                try:
                    switched = bool(native_table.SetColumnType2(desc_col, 0, False))
                except Exception:
                    switched = False
            if switched and hasattr(native_table, 'SetColumnTitle2') and header_title:
                try:
                    native_table.SetColumnTitle2(desc_col, header_title, False)
                except Exception:
                    pass
            if switched:
                for r_idx, existing_text in existing_values.items():
                    _set_bom_cell(native_table, r_idx, desc_col, existing_text)

        for r_idx, item_no, part_key, chosen, source in planned_writes:
            _set_bom_cell(native_table, r_idx, desc_col, chosen)
            readback = chosen
            if hasattr(native_table, 'DisplayedText') and callable(getattr(native_table, 'DisplayedText')):
                try:
                    rb = sanitize_bom_text(native_table.DisplayedText(r_idx, desc_col))
                    if not rb and hasattr(native_table, 'Text'):
                        rb = sanitize_bom_text(native_table.Text(r_idx, desc_col))
                    readback = rb
                except Exception:
                    readback = chosen
            updated[r_idx][desc_col] = readback
            if not _is_placeholder_desc(readback):
                filled.append({'row': r_idx, 'item_no': item_no, 'part_key': part_key, 'description': readback, 'source': source})
            elif part_key:
                still_missing.append({'item_no': item_no, 'part_key': part_key})

    return updated, {'filled': filled, 'missing_descriptions': still_missing}


def evaluate_bom_balloon_sync(bom_cells, balloon_texts):
    """核对工程图球标序号与 BOM 项目号覆盖同步关系，不编造缺失项。"""
    from batch_drawing_export import parse_bom_quantities
    parsed = parse_bom_quantities(bom_cells or [])
    bom_items = {str(r.get('item_no', '')).strip(): r.get('part_key', '') for r in parsed.get('rows', []) if str(r.get('item_no', '')).strip()}
    clean_balloons = []
    for text in balloon_texts or ():
        s = sanitize_bom_text(text)
        m = re.match(r'^(\d+)', s)
        if m:
            clean_balloons.append(m.group(1))
        elif s:
            clean_balloons.append(s)
    balloon_set = set(clean_balloons)
    matched = sorted([k for k in bom_items if k in balloon_set], key=lambda x: (len(x), x))
    missing = [{'item_no': k, 'part_key': bom_items[k]} for k in bom_items if k not in balloon_set]
    extra = sorted([b for b in balloon_set if b not in bom_items])
    return {
        'bom_item_count': len(bom_items),
        'balloon_count': len(balloon_texts or ()),
        'matched_items': matched,
        'missing_items': missing,
        'extra_balloons': extra,
        'in_sync': bool(bom_items) and len(missing) == 0,
    }


def _transform_point_m(pt_m, xform, math_util=None):
    if xform is None:
        return (float(pt_m[0]), float(pt_m[1]), float(pt_m[2]))
    if math_util is not None and hasattr(pt_m, '__len__'):
        try:
            from sw_math_arrays import double_array
            mpt = math_util.CreatePoint(double_array(pt_m, 3))
            out = mpt.MultiplyTransform(xform)
            arr = list(out.ArrayData)
            return (float(arr[0]), float(arr[1]), float(arr[2]))
        except Exception:
            pass
    a = list(getattr(xform, 'ArrayData', ()) or ())
    if len(a) >= 13:
        s = float(a[12]) if a[12] else 1.0
        x, y, z = float(pt_m[0]), float(pt_m[1]), float(pt_m[2])
        return (
            s * (x * float(a[0]) + y * float(a[3]) + z * float(a[6])) + float(a[9]),
            s * (x * float(a[1]) + y * float(a[4]) + z * float(a[7])) + float(a[10]),
            s * (x * float(a[2]) + y * float(a[5]) + z * float(a[8])) + float(a[11]),
        )
    return (float(pt_m[0]), float(pt_m[1]), float(pt_m[2]))


def _assembly_occurrence_transforms(model, module):
    if model is None or int(read_member(model, 'GetType')) != 2:
        return None
    from solidworks_generator import _com_read
    assembly = _as_iface(module, model, 'IAssemblyDoc')
    transforms = {}
    for raw in assembly.GetComponents(False) or ():
        component = _as_iface(module, raw, 'IComponent2')
        name = str(_com_read(component, 'Name2'))
        transform = _com_read(component, 'Transform2')
        if transform is not None:
            transforms[name] = _as_iface(module, transform, 'IMathTransform')
    return transforms


def _occurrence_transform(component, module, transforms):
    if component is None:
        if transforms is not None:
            raise ValueError('assembly occurrence is unavailable')
        return None
    if transforms is None:
        return getattr(component, 'Transform2', None)
    from solidworks_generator import _com_read
    component = _as_iface(module, component, 'IComponent2')
    name = str(_com_read(component, 'Name2'))
    # Drawing-view components include the top-level assembly occurrence prefix.
    path = name.split('/', 1)[-1]
    candidates = [key for key in dict.fromkeys((name, path)) if key in transforms]
    if len(candidates) == 1:
        return transforms[candidates[0]]
    raise ValueError('drawing occurrence has no unambiguous source-configuration transform: ' + name)


def _project_circle_edge_segment(curve, c_xform, v_xform, math_util):
    """将正交侧视圆弧/圆环边投影为视图极值直线段（如地脚圆盘底面、轴端圆环）。"""
    try:
        if not hasattr(curve, 'IsCircle') or not bool(read_member(curve, 'IsCircle')):
            return None
        cp = list(read_member(curve, 'CircleParams') or ())
        if len(cp) < 7:
            return None
        cx, cy, cz = float(cp[0]), float(cp[1]), float(cp[2])
        nx, ny, nz = float(cp[3]), float(cp[4]), float(cp[5])
        radius = abs(float(cp[6]))
        n_len = math.sqrt(nx * nx + ny * ny + nz * nz)
        if n_len <= 1e-9 or radius <= 1e-6 or not all(math.isfinite(v) for v in (cx, cy, cz, nx, ny, nz, radius)):
            return None
        ux, uy, uz = nx / n_len, ny / n_len, nz / n_len
        p_c = _transform_point_m((cx, cy, cz), c_xform, math_util)
        p_n = _transform_point_m((cx + ux, cy + uy, cz + uz), c_xform, math_util)
        s_c = _transform_point_m(p_c, v_xform, math_util)
        s_n = _transform_point_m(p_n, v_xform, math_util)
        dx, dy, dz = s_n[0] - s_c[0], s_n[1] - s_c[1], s_n[2] - s_c[2]
        scale = math.sqrt(dx * dx + dy * dy + dz * dz)
        if scale <= 1e-9 or not math.isfinite(scale):
            return None
        vnx, vny, vnz = dx / scale, dy / scale, dz / scale
        if abs(vnz) >= 0.05:
            return None
        tx, ty = -vny, vnx
        t_len = math.hypot(tx, ty)
        if t_len <= 1e-9:
            return None
        tx, ty = tx / t_len, ty / t_len
        half = radius * scale
        return (
            (s_c[0] - half * tx, s_c[1] - half * ty),
            (s_c[0] + half * tx, s_c[1] + half * ty),
        )
    except Exception:
        return None


def _collect_view_linear_edges(view, module, math_util, occurrence_transforms=None):
    """提取视图中带模型变换后的可见直线、轮廓切线及正交侧视圆边，用于总体外形尺寸极值配对。"""
    v_xform = None
    try:
        v_xform = read_member(view, 'ModelToViewTransform')
    except Exception:
        v_xform = None
    comps = []
    try:
        comps = list(read_member(view, 'GetVisibleComponents') or ())
    except Exception:
        comps = []
    linear_edges = []

    def _append_from_entity(ent, c_xform, source_kind):
        edge = _as_iface(module, ent, 'IEdge')
        curve = _as_iface(module, read_member(edge, 'GetCurve'), 'ICurve')
        if bool(read_member(curve, 'IsLine')):
            params = list(read_member(edge, 'GetCurveParams2') or ())
            if len(params) < 6:
                return
            p0 = _transform_point_m(params[:3], c_xform, math_util)
            p1 = _transform_point_m(params[3:6], c_xform, math_util)
            s0 = _transform_point_m(p0, v_xform, math_util)
            s1 = _transform_point_m(p1, v_xform, math_util)
            linear_edges.append({'entity': ent, 's0': s0[:2], 's1': s1[:2], 'source': source_kind})
            return
        if source_kind == 'line':
            seg = _project_circle_edge_segment(curve, c_xform, v_xform, math_util)
            if seg is not None:
                linear_edges.append({'entity': ent, 's0': seg[0], 's1': seg[1], 'source': 'circle'})

    for comp in comps or (None,):
        try:
            c_xform = _occurrence_transform(comp, module, occurrence_transforms)
        except Exception:
            continue
        for etype, source_kind in ((1, 'line'), (3, 'silhouette')):
            try:
                ents = view.GetVisibleEntities2(comp, etype) or ()
            except Exception:
                continue
            for ent in ents:
                try:
                    _append_from_entity(ent, c_xform, source_kind)
                except Exception:
                    continue

    if not linear_edges and comps and occurrence_transforms is None:
        for etype, source_kind in ((1, 'line'), (3, 'silhouette')):
            try:
                for ent in view.GetVisibleEntities2(None, etype) or ():
                    try:
                        _append_from_entity(ent, None, source_kind)
                    except Exception:
                        continue
            except Exception:
                pass
    return linear_edges


def _visible_vertex_extremes(view, module, math_util, axis, occurrence_transforms=None):
    """Read real vertices from the drawing view when no parallel edge pair exists."""
    try:
        transform = read_member(view, 'ModelToViewTransform')
    except Exception:
        return None
    if transform is None:
        return None
    try:
        components = read_member(view, 'GetVisibleComponents') or (None,)
    except Exception:
        return None

    candidates = []
    for component in components:
        try:
            component_transform = _occurrence_transform(component, module, occurrence_transforms)
            entities = view.GetVisibleEntities2(component, 2) or ()
        except Exception:
            continue
        for entity in entities:
            try:
                vertex = _as_iface(module, entity, 'IVertex')
                model_point = _transform_point_m(read_member(vertex, 'GetPoint'), component_transform, math_util)
                projected = _transform_point_m(model_point, transform, math_util)
                if math.isfinite(projected[axis]):
                    candidates.append((projected[axis], entity))
            except Exception:
                continue
    if not candidates and components and occurrence_transforms is None:
        try:
            for entity in view.GetVisibleEntities2(None, 2) or ():
                try:
                    vertex = _as_iface(module, entity, 'IVertex')
                    model_point = _transform_point_m(read_member(vertex, 'GetPoint'), None, math_util)
                    projected = _transform_point_m(model_point, transform, math_util)
                    if math.isfinite(projected[axis]):
                        candidates.append((projected[axis], entity))
                except Exception:
                    continue
        except Exception:
            pass
    if len(candidates) < 2:
        return None
    low = min(candidates, key=lambda item: item[0])
    high = max(candidates, key=lambda item: item[0])
    return (low[1], high[1]), high[0] - low[0]


def _edge_axis_span(edges, axis):
    coords = []
    for e in edges:
        coords.append(e['s0'][axis])
        coords.append(e['s1'][axis])
    if len(coords) < 2:
        return 0.0
    return max(coords) - min(coords)


def _parallel_extreme_pair(edges, kind, ref_span):
    if kind == 'horizontal':
        vert_lines = [
            e for e in edges
            if abs(e['s0'][0] - e['s1'][0]) < 5e-4 and abs(e['s0'][1] - e['s1'][1]) > 2e-3
        ]
        if len(vert_lines) >= 2:
            left = min(vert_lines, key=lambda e: (round((e['s0'][0] + e['s1'][0]) / 2.0, 4), -abs(e['s0'][1] - e['s1'][1])))
            right = max(vert_lines, key=lambda e: (round((e['s0'][0] + e['s1'][0]) / 2.0, 4), abs(e['s0'][1] - e['s1'][1])))
            span = abs((right['s0'][0] + right['s1'][0]) / 2.0 - (left['s0'][0] + left['s1'][0]) / 2.0)
            if span >= 0.4 * ref_span and span >= 2e-3:
                return (left['entity'], right['entity']), span, (left.get('source', 'line'), right.get('source', 'line'))
    else:
        horiz_lines = [
            e for e in edges
            if abs(e['s0'][1] - e['s1'][1]) < 5e-4 and abs(e['s0'][0] - e['s1'][0]) > 2e-3
        ]
        if len(horiz_lines) >= 2:
            bottom = min(horiz_lines, key=lambda e: (round((e['s0'][1] + e['s1'][1]) / 2.0, 4), -abs(e['s0'][0] - e['s1'][0])))
            top = max(horiz_lines, key=lambda e: (round((e['s0'][1] + e['s1'][1]) / 2.0, 4), abs(e['s0'][0] - e['s1'][0])))
            span = abs((top['s0'][1] + top['s1'][1]) / 2.0 - (bottom['s0'][1] + bottom['s1'][1]) / 2.0)
            if span >= 0.4 * ref_span and span >= 2e-3:
                return (bottom['entity'], top['entity']), span, (bottom.get('source', 'line'), top.get('source', 'line'))
    return None, 0.0, ()


def insert_overall_envelope_dimensions(driver, drawing, source_model, views, evidence):
    """为工程图三视图自动标注真实几何极值总体外形尺寸，不伪造覆盖数值。"""
    from .model_dimensions import display_dimension_value
    module = _optional_typelib(drawing, source_model, *views.values())
    occurrence_transforms = _assembly_occurrence_transforms(source_model, module)
    math_util = None
    if hasattr(driver.app, 'GetMathUtility') and callable(getattr(driver.app, 'GetMathUtility')):
        try:
            math_util = driver.app.GetMathUtility()
        except Exception:
            math_util = None

    # 在插入任何外形尺寸前先冻结所有视图原始包络，避免先标出 width 后撑大 GetOutline 导致后续 height 漏标
    initial_bounds = {}
    for vid, vobj in views.items():
        try:
            initial_bounds[vid] = [float(v) for v in read_member(vobj, 'GetOutline')]
        except Exception:
            pass

    plan_axes = [
        ('overall_width', ('front',), 'horizontal', (0.0, 0.014)),
        ('overall_height', ('front', 'right'), 'vertical', (0.014, 0.0)),
        ('overall_depth', ('top',), 'vertical', (0.014, 0.0)),
    ]
    inserted = []
    pending = []
    cached_edges = {}
    for axis_id, candidate_views, kind, text_offset in plan_axes:
        axis_inserted = False
        failure_record = None
        for view_id in candidate_views:
            if view_id not in views:
                if failure_record is None:
                    failure_record = {'id': axis_id, 'view': view_id, 'reason': 'view_missing'}
                continue
            view = views[view_id]
            if view_id not in cached_edges:
                cached_edges[view_id] = _collect_view_linear_edges(view, module, math_util, occurrence_transforms)
            edges = cached_edges[view_id]
            bounds = initial_bounds.get(view_id) or [float(v) for v in read_member(view, 'GetOutline')]
            view_w = max(bounds[2] - bounds[0], 1e-6)
            view_h = max(bounds[3] - bounds[1], 1e-6)
            axis_idx = 0 if kind == 'horizontal' else 1
            view_span = view_w if axis_idx == 0 else view_h
            geom_span = _edge_axis_span(edges, axis_idx)
            ref_span = min(view_span, geom_span) if geom_span > 2e-3 else view_span

            if axis_idx == 0:
                pos_x = (bounds[0] + bounds[2]) / 2.0
                pos_y = bounds[3] + text_offset[1]
            else:
                pos_x = bounds[2] + text_offset[0]
                pos_y = (bounds[1] + bounds[3]) / 2.0

            edge_pair, edge_span, edge_sources = _parallel_extreme_pair(edges, kind, ref_span)
            pure_line_edges = [e for e in edges if e.get('source', 'line') == 'line']
            line_pair, line_span, line_sources = _parallel_extreme_pair(pure_line_edges, kind, ref_span)
            extremes = None
            if edge_pair is None or edge_span < 0.92 * view_span:
                extremes = _visible_vertex_extremes(view, module, math_util, axis_idx, occurrence_transforms)
            vertex_pair = None
            vertex_span = None
            if extremes is not None and extremes[1] >= 0.65 * ref_span and extremes[1] >= 2e-3:
                vertex_pair, vertex_span = extremes

            attempts = []
            seen_pairs = set()

            def _add_attempt(mode_name, cand_pair, expected_span, verify_span, sources):
                if cand_pair is None:
                    return
                key = (mode_name, id(cand_pair[0]), id(cand_pair[1]))
                if key in seen_pairs:
                    return
                seen_pairs.add(key)
                attempts.append((mode_name, cand_pair, expected_span, verify_span, sources))

            # 若可见顶点跨度显著大于平行边跨度（如无轮廓直边的圆弧/斜台顶底），优先尝试可见顶点极值
            prefer_vertices = (
                vertex_pair is not None
                and vertex_span is not None
                and vertex_span <= view_span + 0.002
                and (edge_pair is None or vertex_span > edge_span + 0.002)
            )
            if prefer_vertices:
                _add_attempt('visible_vertices', vertex_pair, vertex_span, vertex_span, ('vertex', 'vertex'))
            if edge_pair is not None:
                need_span_check = any(src != 'line' for src in edge_sources)
                _add_attempt('parallel_edges', edge_pair, edge_span, edge_span if need_span_check else None, edge_sources)
            if not prefer_vertices and vertex_pair is not None:
                _add_attempt('visible_vertices', vertex_pair, vertex_span, vertex_span, ('vertex', 'vertex'))
            if line_pair is not None:
                _add_attempt('parallel_edges', line_pair, line_span, None, line_sources)

            if not attempts:
                failure_record = {'id': axis_id, 'view': view_id, 'reason': 'no_reliable_visible_extremes'}
                continue

            for ref_kind, pair, expected_sheet_span, verify_sheet_span, _sources in attempts:
                drawing.ClearSelection2(True)
                try:
                    ok1 = bool(view.SelectEntity(pair[0], False))
                    ok2 = bool(view.SelectEntity(pair[1], True))
                    if not (ok1 and ok2):
                        failure_record = {'id': axis_id, 'view': view_id, 'reason': 'edge_selection_failed'}
                        continue
                    method = 'AddHorizontalDimension2' if kind == 'horizontal' else 'AddVerticalDimension2'
                    display = getattr(drawing, method)(pos_x, pos_y, 0)
                    drawing.ClearSelection2(True)
                    if display is None:
                        failure_record = {'id': axis_id, 'view': view_id, 'reason': 'native_add_dimension_returned_none'}
                        continue
                    actual = display_dimension_value(display)
                    if actual.get('overridden') or not actual.get('uses_document_units') or actual.get('value_si', 0.0) <= 0:
                        failure_record = {'id': axis_id, 'view': view_id, 'reason': 'invalid_display_dimension_state'}
                        continue
                    if verify_sheet_span is not None:
                        scale = float(read_member(view, 'ScaleDecimal'))
                        if scale <= 0 or not math.isclose(actual['value_si'] * scale, verify_sheet_span, abs_tol=0.001):
                            try:
                                ann_obj = _as_iface(module, read_member(display, 'GetAnnotation'), 'IAnnotation')
                                if ann_obj.Select3(False, None):
                                    drawing.Extension.DeleteSelection2(0)
                            except Exception:
                                pass
                            drawing.ClearSelection2(True)
                            failure_record = {'id': axis_id, 'view': view_id, 'reason': 'vertex_dimension_projection_mismatch'}
                            continue
                    try:
                        scale_val = float(read_member(view, 'ScaleDecimal'))
                    except Exception:
                        scale_val = 0.0
                    coverage = round((actual['value_si'] * scale_val) / view_span, 4) if scale_val > 0 and view_span > 0 else None
                    inserted.append((display, actual, {'id': axis_id, 'view': view_id, 'kind': kind,
                                                       'auto_overall_dimension': True,
                                                       'reference_geometry': ref_kind,
                                                       'coverage_ratio': coverage}))
                    axis_inserted = True
                    break
                except Exception as exc:
                    drawing.ClearSelection2(True)
                    failure_record = {'id': axis_id, 'view': view_id, 'reason': str(exc)}
            if axis_inserted:
                break
        if not axis_inserted and failure_record is not None:
            pending.append(failure_record)
    recorded = []
    if inserted:
        read_member(drawing, 'EditRebuild3')
        for display, actual, meta in inserted:
            row = annotation_evidence(display, 'model_dimension', meta)
            row['model_dimension'] = actual
            row['drawing_reference_dimension'] = True
            recorded.append(row)
        evidence['annotations'].extend(recorded)
        evidence['requested']['annotation_count'] += len(recorded)
    evidence['overall_dimensions'] = {
        'inserted_count': len(recorded),
        'inserted_ids': [r['requested']['id'] for r in recorded],
        'values_mm': {
            r['requested']['id']: round(float(r['model_dimension']['value_si']) * 1000.0, 3)
            for r in recorded
        },
        'coverage_ratios': {
            r['requested']['id']: r['requested'].get('coverage_ratio')
            for r in recorded
        },
        'pending': pending,
    }
    return evidence['overall_dimensions']


def _component_match_keys(comp):
    keys = []
    try:
        c_path = str(read_member(comp, 'GetPathName') or '').strip()
        if c_path:
            keys.append(Path(c_path).stem.strip().casefold())
    except Exception:
        pass
    try:
        raw_name = str(read_member(comp, 'Name2') or '').strip()
    except Exception:
        raw_name = ''
    if raw_name:
        for seg in dict.fromkeys((raw_name, raw_name.split('/')[-1])):
            clean = seg.strip()
            if not clean:
                continue
            keys.append(clean.casefold())
            if '-' in clean:
                base, suffix = clean.rsplit('-', 1)
                if suffix.isdigit() and base.strip():
                    keys.append(base.strip().casefold())
    return list(dict.fromkeys(keys))


def insert_auto_bom_balloons(driver, drawing, view, view_id, bom_evidence, evidence, fallback_views=None):
    """在工程图视图自动生成 BOM 关联球标；主视图遮挡漏标件时自动向正交投影视图补标。"""
    module = _optional_typelib(drawing, view)
    drawing.ClearSelection2(True)
    view_name = str(read_member(view, 'GetName2'))
    existing_names = set()
    for ann in read_member(view, 'GetAnnotations') or ():
        try:
            existing_names.add(str(read_member(ann, 'GetName')))
        except Exception:
            pass

    created_notes = []
    if drawing.Extension.SelectByID2(view_name, 'DRAWINGVIEW', 0, 0, 0, False, 0, None, 0):
        try:
            auto_opt = drawing.Extension.CreateAutoBalloonOptions()
            if auto_opt is not None:
                for attr, val in (
                    ('Layout', 1),
                    ('Style', 1),
                    ('UpperTextContent', 1),
                    ('IgnoreMultiple', True),
                    ('InsertMagneticLine', False),
                    ('LeaderAttachmentToFaces', True),
                ):
                    try:
                        setattr(auto_opt, attr, val)
                    except Exception:
                        pass
                view.AutoBalloon5(auto_opt)
        except Exception:
            pass
    drawing.ClearSelection2(True)
    read_member(drawing, 'EditRebuild3')

    for ann in read_member(view, 'GetAnnotations') or ():
        try:
            a_obj = _as_iface(module, ann, 'IAnnotation')
            a_name = str(read_member(a_obj, 'GetName'))
            if a_name in existing_names:
                continue
            if int(read_member(a_obj, 'GetType')) == 6:
                spec_note = _as_iface(module, read_member(a_obj, 'GetSpecificAnnotation'), 'INote')
                created_notes.append((view_id, spec_note, False))
        except Exception:
            continue

    if not created_notes and hasattr(view, 'GetVisibleComponents'):
        bounds = [float(v) for v in read_member(view, 'GetOutline')]
        seen_paths = set()
        comps = list(read_member(view, 'GetVisibleComponents') or ())
        idx = 0
        for comp in comps:
            try:
                c_path = str(read_member(comp, 'GetPathName') or '')
                key = Path(c_path).stem if c_path else str(read_member(comp, 'Name2') or '')
                if not key or key in seen_paths:
                    continue
                seen_paths.add(key)
                target_ent = None
                for etype in (1, 3, 0):
                    ents = list(view.GetVisibleEntities2(comp, etype) or ())
                    if ents:
                        target_ent = ents[0]
                        break
                if target_ent is None:
                    continue
                drawing.ClearSelection2(True)
                if not view.SelectEntity(target_ent, False):
                    continue
                opt = drawing.Extension.CreateBalloonOptions()
                if opt is None:
                    continue
                opt.Style = 1
                opt.UpperTextContent = 1
                note = drawing.Extension.InsertBOMBalloon2(opt)
                if note is not None:
                    set_annotation_position(
                        note,
                        bounds[0] + (idx + 0.5) * max(bounds[2] - bounds[0], 0.02) / max(len(comps), 1),
                        bounds[1] - 0.012,
                        0,
                    )
                    created_notes.append((view_id, note, False))
                    idx += 1
            except Exception:
                continue
        drawing.ClearSelection2(True)
        read_member(drawing, 'EditRebuild3')

    # 若主视图因遮挡导致部分 BOM 项缺少球标，则依次从正交辅助视图自动补标
    bom_cells = (bom_evidence or {}).get('cells')
    initial_texts = []
    for _vid, note, _supp in created_notes:
        try:
            initial_texts.append(sanitize_bom_text(read_member(note, 'GetText')))
        except Exception:
            initial_texts.append('')
    initial_sync = evaluate_bom_balloon_sync(bom_cells, initial_texts)
    missing_by_key = {
        str(item.get('part_key') or '').strip().casefold(): str(item.get('item_no') or '')
        for item in initial_sync.get('missing_items', ())
        if str(item.get('part_key') or '').strip()
    }
    if missing_by_key and fallback_views:
        for fb_vid, fb_view in fallback_views:
            if not missing_by_key:
                break
            if fb_view is None or fb_vid == view_id or not hasattr(fb_view, 'GetVisibleComponents'):
                continue
            try:
                fb_bounds = [float(v) for v in read_member(fb_view, 'GetOutline')]
                fb_comps = list(read_member(fb_view, 'GetVisibleComponents') or ())
            except Exception:
                continue
            placed_idx = 0
            view_changed = False
            for comp in fb_comps:
                if not missing_by_key:
                    break
                match_key = next((k for k in _component_match_keys(comp) if k in missing_by_key), None)
                if match_key is None:
                    continue
                target_ent = None
                for etype in (1, 3, 0):
                    try:
                        ents = list(fb_view.GetVisibleEntities2(comp, etype) or ())
                    except Exception:
                        ents = []
                    if ents:
                        target_ent = ents[0]
                        break
                if target_ent is None:
                    continue
                try:
                    drawing.ClearSelection2(True)
                    if not fb_view.SelectEntity(target_ent, False):
                        continue
                    opt = drawing.Extension.CreateBalloonOptions()
                    if opt is None:
                        continue
                    opt.Style = 1
                    opt.UpperTextContent = 1
                    note = drawing.Extension.InsertBOMBalloon2(opt)
                    if note is not None:
                        set_annotation_position(
                            note,
                            fb_bounds[0] + (placed_idx + 1) * 0.014,
                            fb_bounds[1] - 0.012,
                            0,
                        )
                        created_notes.append((fb_vid, note, True))
                        missing_by_key.pop(match_key, None)
                        placed_idx += 1
                        view_changed = True
                except Exception:
                    continue
            if view_changed:
                drawing.ClearSelection2(True)
                read_member(drawing, 'EditRebuild3')

    balloon_texts = []
    supplemented_views = []
    supplemented_count = 0
    for ann_vid, note, supplemented in created_notes:
        text_val = ''
        try:
            text_val = sanitize_bom_text(read_member(note, 'GetText'))
        except Exception:
            text_val = ''
        balloon_texts.append(text_val)
        meta = {'view': ann_vid, 'text': text_val, 'auto_balloon': True}
        if supplemented:
            meta['supplemented'] = True
            supplemented_count += 1
            if ann_vid not in supplemented_views:
                supplemented_views.append(ann_vid)
        row = annotation_evidence(note, 'balloon', meta)
        row['text'] = text_val
        evidence['annotations'].append(row)
        evidence['requested']['annotation_count'] += 1

    sync = evaluate_bom_balloon_sync(bom_cells, balloon_texts)
    sync['supplemented_views'] = supplemented_views
    sync['supplemented_count'] = supplemented_count
    evidence['bom_balloon_sync'] = sync
    return sync


def model_view_name(requested,available):
    if requested in available:return requested
    aliases={'*Front':'*前视','*Back':'*后视','*Left':'*左视','*Right':'*右视',
             '*Top':'*上视','*Bottom':'*下视','*Isometric':'*等轴测'}
    alternate=aliases.get(requested)
    if alternate in available:return alternate
    raise ValueError('requested model view is unavailable: '+str(requested))


def insert_linked_bom(view,configuration,template,kind='parts_only'):
    template=Path(template).resolve()
    if not template.is_file():raise FileNotFoundError(template)
    types={'parts_only':1,'top_level':2,'indented':3}
    if kind not in types:raise ValueError('unsupported BOM type')
    table=view.InsertBomTable4(False,.22,.25,1,types[kind],
        '' if kind=='top_level' else configuration,str(template),False,0,False)
    if table is not None and kind=='top_level':
        configure_top_level_bom(table,configuration)
    return table


def configure_top_level_bom(table,configuration):
    """An empty InsertBomTable4 configuration does not select visible configs."""
    import pythoncom
    import win32com.client
    from solidworks_generator import _as_interface,ensure_solidworks_typelib
    feature=_as_interface(ensure_solidworks_typelib(),read_member(table,'BomFeature'),'IBomFeature')
    visible=win32com.client.VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_BOOL,[True])
    names=win32com.client.VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_BSTR,[configuration])
    if not feature.SetConfigurations(False,visible,names):
        raise RuntimeError('native BOM configuration binding failed')


class ManufacturingDriver(NativeMachineDriver,NativeExportsMixin,DrawingAnnotationsMixin):
    def _remember_drawing_document(self,model):
        if getattr(self,'_drawing_transaction_active',False):
            self.__dict__.setdefault('_drawing_open_documents',{})[id(model)]=model
        return model

    def open_document(self,*args,**kwargs):
        return self._remember_drawing_document(super().open_document(*args,**kwargs))

    def close_document(self,model):
        result=super().close_document(model)
        self.__dict__.get('_drawing_open_documents',{}).pop(id(model),None)
        return result
    def require_isolated_model(self,path):
        self.owned_path(path)
        if not Path(path).is_file(): raise FileNotFoundError(path)

    def resolve_owned_model(self,path):
        self.require_isolated_model(path)
        return self.open_document(path)

    def select_drawing_entity(self,drawing,reference):
        self.guard()
        if not drawing.Extension.SelectByID2(reference['name'],reference['type'],
                *[finite(v)/1000 for v in reference.get('point_mm',[0,0,0])],True,0,None,0):
            raise RuntimeError('drawing selection failed: '+reference['name'])

    def export_manufacturing(self,plan,assembly_receipt,destination):
        from drawing_review import DrawingEvidence,atomic_json
        self.guard()
        if plan['status']!='ready_for_native':raise ValueError('drawing plan has pending engineering data')
        for task in plan['tasks']:
            if task.get('drawing_details') is not None:
                from cad_checkpoint import digest_file
                from .drawing_details import validate_details
                path=assembly_receipt['documents'][task['node']]['path']
                self.require_isolated_model(path)
                if Path(path).suffix.lower()!='.sldprt' or task.get('import_model_dimensions'):
                    raise ValueError('explicit edge details require a standalone part without model dimension import')
                validate_details(task['drawing_details'],digest_file(path))
        folder=self.owned_path(destination);folder.mkdir(parents=True,exist_ok=False)
        atomic_json(folder/'drawing-index.json',{'schema_version':1,'pages':[
            {'task':task.get('id'),'evidence':f'evidence/drawing-{i+1:04d}.json'}
            for i,task in enumerate(plan['tasks'])]},exclusive=True)
        results=[]
        for index,task in enumerate(plan['tasks']):
            required=['slddrw']
            if getattr(self,'requires_pdf_evidence',False):required.append('pdf')
            if 'flat_DXF' in task.get('exports',[]):required.extend(('flat_dxf','flat_bend_reference'))
            evidence=DrawingEvidence(folder/'evidence'/f'drawing-{index+1:04d}.json',task,
                simulated_only=getattr(self,'simulated',False),
                partial_model_test=getattr(self,'partial_model_test',False),required_artifacts=required,
                model_path=assembly_receipt['documents'][task['node']]['path'])
            attempt=getattr(self.lease,'durable_attempt',None)
            if attempt:
                store,key,_=attempt
                evidence.data['request_receipt']={'database':str(store.path),'key':key}
            try:
                with evidence.observe_com():
                    result=self._export_manufacturing_unreviewed({**plan,'tasks':[task]},assembly_receipt,
                                                                 folder,_evidence=evidence)
                item=result['results'][0]
                evidence.artifact('slddrw',item['path'])
                for role in ('flat_dxf', 'flat_bend_reference'):
                    if item.get(role):
                        evidence.artifact(role, item[role])
                evidence.finish()
                item.update(drawing_evidence=str(evidence.path),acceptance_state='reviewing',delivery_accepted=False)
                results.append(item)
            except Exception as error:
                evidence.fail(error)
                raise
        return {'results':results,'native_status':'files_created_reopened',
                'acceptance_state':'reviewing','delivery_accepted':False,'manufacturing_approved':False}

    def _export_manufacturing_unreviewed(self,plan,assembly_receipt,destination,*,_evidence):
        self.guard()
        if plan['status']!='ready_for_native': raise ValueError('drawing plan has pending engineering data')
        folder = self.owned_path(destination)
        results = []
        for task in plan['tasks']:
            model_path = assembly_receipt['documents'][task['node']]['path']
            self.require_isolated_model(model_path)
            source_model=self.open_document(model_path,assembly_receipt['documents'][task['node']]['configuration'],readonly=True)
            available_views=list(read_member(source_model,'GetModelViewNames') or [])
            template=Path(task['template']).resolve()
            if not template.is_file():raise FileNotFoundError(template)
            drawing = self.app.NewDocument(str(template),12,task['width_mm']/1000,task['height_mm']/1000)
            if drawing is None: raise RuntimeError('manufacturing drawing NewDocument failed')
            from sw_compat.model_document import model_document
            drawing=model_document(drawing)
            self.lease.note_owned_document(str(read_member(drawing,'GetTitle')),handle_id=id(drawing))
            self._remember_drawing_document(drawing)
            if task.get('projection')=='first_angle':
                properties=read_member(drawing.GetCurrentSheet(),'GetProperties2')
                if len(properties)<5 or properties[4] not in (True,1):
                    raise RuntimeError('drawing template first-angle projection readback mismatch')
            if task.get('sheet_format'):
                sheet = drawing.GetCurrentSheet()
                sheet.SetTemplateName(task['sheet_format'])
                if not sheet.ReloadTemplate(True): raise RuntimeError('drawing sheet format reload failed')
            scale = task['scale']
            if len(scale)!=2 or min(map(finite,scale))<=0: raise ValueError('positive scale ratio required')
            drawing.GetCurrentSheet().SetScale(scale[0],scale[1],True,True)
            # Set document linear units to mm without inventing precision/tolerance.
            drawing.SetUnits(0,0,0,int(task.get('decimal_places',3)),False)
            views = {}
            for item in task['drawing_model']['views']:
                x,y = [finite(v)/1000 for v in item['position_mm']]
                if item['kind']=='model':
                    orientation=model_view_name(item['orientation'],available_views)
                    view = drawing.CreateDrawViewFromModelView3(model_path,orientation,x,y,0)
                elif item['kind']=='flat':
                    configuration = assembly_receipt['documents'][task['node']]['configuration']
                    view = drawing.CreateFlatPatternViewFromModelView3(model_path,configuration,x,y,0,False,False)
                else:
                    parent = views[item['parent']]
                    if not drawing.Extension.SelectByID2(str(read_member(parent,'GetName2')),'DRAWINGVIEW',0,0,0,False,0,None,0):
                        raise RuntimeError('projected view parent selection failed')
                    view = drawing.CreateUnfoldedViewAt3(x,y,0,False)
                if view is None: raise RuntimeError('native view creation failed')
                if item['kind']=='model':
                    configuration = assembly_receipt['documents'][task['node']]['configuration']
                    if task.get('configuration') and task['configuration'] != configuration:
                        raise ValueError('drawing task configuration conflicts with modified model receipt')
                    view.ReferencedConfiguration = configuration
                    if str(read_member(view,'ReferencedConfiguration')) != configuration:
                        raise RuntimeError('drawing model configuration readback mismatch')
                views[item['id']] = view
                drawing.ClearSelection2(True)
            dimension_source=None
            if task.get('import_model_dimensions'):
                from .model_dimensions import insert_model_dimensions
                dimension_source=insert_model_dimensions(self,drawing,source_model,views,task['required_model_dimensions'])
                if task.get('deduplicate_model_dimensions'):
                    from .model_dimensions import deduplicate_model_dimensions
                    _evidence.data['dimension_deduplication']=deduplicate_model_dimensions(
                        self,drawing,views,task.get('dimension_view_preferences'))
            layout_evidence=lock_view_layout(drawing,task,views)
            if task.get('drawing_details'):
                from .drawing_details import insert_dimensions,fill_title_block
                details=task['drawing_details']
                insert_dimensions(self,drawing,source_model,views,details.get('dimensions',[]),_evidence.data)
                title=fill_title_block(drawing,details.get('title_block',{}),place_unmatched_title_fields=bool(task.get('place_unmatched_title_fields',False)),sheet_width_mm=task['width_mm'])
                _evidence.data['title_block']=title
                _evidence.data['annotations'].extend(title['annotations'])
                _evidence.data['requested']['annotation_count']+=len(details.get('dimensions',[]))+len(title['annotations'])
            elif task.get('title_block'):
                from .drawing_details import fill_title_block
                title=fill_title_block(drawing,task['title_block'],place_unmatched_title_fields=bool(task.get('place_unmatched_title_fields',False)),sheet_width_mm=task['width_mm'])
                _evidence.data['title_block']=title
                _evidence.data['annotations'].extend(title['annotations'])
                _evidence.data['requested']['annotation_count']+=len(title['annotations'])
            if dimension_source is not None:
                from .model_dimensions import collect_model_dimensions,dimension_coverage
                imported=collect_model_dimensions(views)
                _evidence.data['model_dimension_import']=dimension_coverage(dimension_source,imported)
                _evidence.data['manufacturing_review']={'status':'pending_engineering_review',
                    'unverified_fields':['dimension_tolerances','material','part_number','revision','title_block'],
                    'pdf_dimension_text_correlation':'not_verified','manufacturing_approved':False}
                _evidence.data['requested']['annotation_count']+=len(imported)
                _evidence.data['annotations'].extend(imported)
            for dimension in task['dimensions']:
                drawing.ClearSelection2(True)
                for reference in dimension['references']: self.select_drawing_entity(drawing,reference)
                x,y = [finite(v)/1000 for v in dimension['position_mm']]
                method = {'horizontal':'AddHorizontalDimension2','vertical':'AddVerticalDimension2',
                          'general':'AddDimension2'}[dimension.get('kind','general')]
                display = getattr(drawing,method)(x,y,0)
                if display is None: raise RuntimeError('native drawing dimension failed')
                _evidence.data['annotations'].append(annotation_evidence(display,'dimension',dimension))
                # No cosmetic numeric override; dimension must come from selected model entities.
            for annotation in task['annotations']:
                drawing.ClearSelection2(True)
                if annotation.get('reference'): self.select_drawing_entity(drawing,annotation['reference'])
                note = drawing.InsertNote(annotation['text'])
                if note is None: raise RuntimeError('drawing note failed')
                x,y = [finite(v)/1000 for v in annotation['position_mm']]
                set_annotation_position(note,x,y,0)
                _evidence.data['annotations'].append(annotation_evidence(note,'note',annotation))
            bom = task['drawing_model']['bom']
            bom_evidence=None
            if bom:
                model_views = [views[v['id']] for v in task['drawing_model']['views'] if v['kind']=='model']
                if not model_views: raise ValueError('assembly BOM requires a model view')
                configuration = assembly_receipt['documents'][task['node']]['configuration']
                table=insert_linked_bom(model_views[0],configuration,task['bom_template'],task.get('bom_type','parts_only'))
                if table is None: raise RuntimeError('native linked BOM table failed')
                from solidworks_generator import _as_interface,ensure_solidworks_typelib
                native_table=_as_interface(ensure_solidworks_typelib(),table,'ITableAnnotation')
                if task.get('auto_layout'):
                    width=sum(float(native_table.GetColumnWidth(c))*1000 for c in range(int(read_member(native_table,'ColumnCount'))))
                    task['bom_position_mm']=[task['width_mm']-10-width,task['height_mm']-30]
                if task.get('bom_position_mm'):
                    x,y=[finite(v)/1000 for v in task['bom_position_mm']]
                    set_annotation_position(native_table,x,y,0)
                bom_evidence={'rows':int(read_member(native_table,'RowCount')),
                              'columns':int(read_member(native_table,'ColumnCount')),
                              'configuration':configuration}
                if bom_evidence['rows']<=1:
                    raise RuntimeError('native BOM has no component data rows')
                try:
                    raw_cells=_read_table_cells(native_table,bom_evidence['rows'],bom_evidence['columns'])
                    if task.get('bom_descriptions') or task.get('populate_bom_descriptions_from_models'):
                        model_desc=(collect_component_descriptions(source_model,ensure_solidworks_typelib())
                                    if task.get('populate_bom_descriptions_from_models') else {})
                        raw_cells,desc_report=populate_bom_table_descriptions(
                            native_table,raw_cells,
                            explicit_descriptions=task.get('bom_descriptions'),
                            model_descriptions=model_desc,
                        )
                        bom_evidence['description_population']=desc_report
                    bom_evidence['cells']=raw_cells
                except Exception as err:
                    bom_evidence['description_error']=str(err)
                if task.get('bom_position_mm'):
                    from .drawing_verification import default_title_block_mm
                    position=read_annotation_position(native_table)
                    bx,by=[float(v)*1000 for v in position[:2]]
                    tw=sum(float(native_table.GetColumnWidth(c))*1000 for c in range(bom_evidence['columns']))
                    th=sum(float(native_table.GetRowHeight(r))*1000 for r in range(bom_evidence['rows']))
                    bounds=[bx,by-th,bx+tw,by]
                    frame=layout_evidence['frame_bounds_mm']
                    if not all(math.isfinite(v) for v in bounds) or tw<=0 or th<=0 or bounds[0]<frame[0] or bounds[1]<frame[1] or bounds[2]>frame[2] or bounds[3]>frame[3]:
                        raise RuntimeError('BOM exceeds drawing frame')
                    base_reserved=list(task.get('reserved_rectangles_mm',[default_title_block_mm(task['width_mm'])]))
                    reserved_with_bom=base_reserved+[bounds]
                    if task.get('auto_layout'):
                        task['reserved_rectangles_mm']=reserved_with_bom
                        layout_evidence=lock_view_layout(drawing,task,views)
                    else:
                        verify_view_layout(drawing,{**task,'reserved_rectangles_mm':reserved_with_bom},views)
                    bom_evidence['bounds_mm']=bounds
                _evidence.data['annotations'].append(annotation_evidence(native_table,'bom',{'linked':True}))
                if task.get('auto_balloons'):
                    b_view_id=task.get('balloon_view','top')
                    target_b_view=views.get(b_view_id) or model_views[0]
                    fb_views=[(vid,views[vid]) for vid in ('front','right','top') if vid!=b_view_id and vid in views]
                    insert_auto_bom_balloons(self,drawing,target_b_view,b_view_id,bom_evidence,_evidence.data,fallback_views=fb_views)
            if task.get('auto_overall_dimensions'):
                insert_overall_envelope_dimensions(self,drawing,source_model,views,_evidence.data)
            for balloon in task['balloons']:
                drawing.ClearSelection2(True)
                self.select_drawing_entity(drawing,balloon['reference'])
                options = drawing.Extension.CreateBalloonOptions()
                if options is None: raise RuntimeError('balloon options unavailable')
                options.Style = 1
                options.UpperTextContent = 1  # Item number; follows assembly BOM, no invented text.
                note = drawing.Extension.InsertBOMBalloon2(options)
                if note is None: raise RuntimeError('BOM balloon insertion failed')
                x,y = [finite(v)/1000 for v in balloon['position_mm']]
                set_annotation_position(note,x,y,0)
                _evidence.data['annotations'].append(annotation_evidence(note,'balloon',balloon))
            output = folder/task['filename']
            view_names={name:str(read_member(view,'GetName2')) for name,view in views.items()}
            receipt = self.save_reopen(drawing,output,'')
            reopened=self.open_document(output,readonly=True)
            try:
                actual_views={}
                view=read_member(reopened,'GetFirstView')
                view=read_member(view,'GetNextView')
                by_name={}
                while view is not None:
                    by_name[str(read_member(view,'GetName2'))]=view
                    view=read_member(view,'GetNextView')
                for name,native_name in view_names.items():
                    if native_name not in by_name:raise RuntimeError('saved drawing view missing: '+native_name)
                    actual_views[name]=by_name[native_name]
                receipt['layout_readback']=verify_view_layout(reopened,task,actual_views)
                _evidence.data['layout_readback']=receipt['layout_readback']
                _evidence.data['views']=[{'id':name,'native_name':view_names[name],
                    'scale':float(read_member(view,'ScaleDecimal')),
                    'position_mm':[float(v)*1000 for v in read_member(view,'Position')],
                    'bounds_mm':[float(v)*1000 for v in read_member(view,'GetOutline')]}
                    for name,view in actual_views.items()]
                _evidence.data['annotations']=verify_annotation_evidence(reopened,_evidence.data['annotations'])
                _evidence.data['annotation_reopen_verified']=True
                if bom_evidence:
                    try:
                        from solidworks_generator import _as_interface as _sw_iface, ensure_solidworks_typelib as _sw_tl
                        from batch_drawing_export import parse_bom_quantities
                        _tl = _sw_tl()
                        reopen_v = read_member(reopened, 'GetFirstView')
                        found_tbl = None
                        while reopen_v is not None:
                            for _raw_t in (read_member(reopen_v, 'GetTableAnnotations') or ()):
                                _itbl = _sw_iface(_tl, _raw_t, 'ITableAnnotation')
                                _rc = int(read_member(_itbl, 'RowCount') or 0)
                                _cc = int(read_member(_itbl, 'ColumnCount') or 0)
                                if _rc > 1 and _cc >= 3:
                                    found_tbl = (_itbl, _rc, _cc)
                                    break
                            if found_tbl is not None:
                                break
                            reopen_v = read_member(reopen_v, 'GetNextView')
                        if found_tbl is not None:
                            _itbl, _rc, _cc = found_tbl
                            _reopened_cells = _read_table_cells(_itbl, _rc, _cc)
                            bom_evidence['rows'] = _rc
                            bom_evidence['columns'] = _cc
                            bom_evidence['cells'] = _reopened_cells
                            bom_evidence['reopen_verified'] = True
                            _reparsed = parse_bom_quantities(_reopened_cells)
                            _desc_pop = dict(bom_evidence.get('description_population') or {})
                            _desc_pop['missing_descriptions'] = list(_reparsed.get('missing_descriptions') or ())
                            bom_evidence['description_population'] = _desc_pop
                    except Exception as _bom_rb_err:
                        bom_evidence['reopen_verified'] = False
                        bom_evidence['reopen_error'] = str(_bom_rb_err)
                if dimension_source is not None:
                    _evidence.data['model_dimension_import']['reopened_verified']=True
                    if task.get('deduplicate_model_dimensions'):
                        from .model_dimensions import verify_hidden_dimensions
                        _evidence.data['dimension_deduplication']=verify_hidden_dimensions(actual_views,_evidence.data['dimension_deduplication'])
            finally:self.close_document(reopened)
            if bom_evidence:
                receipt['bom_readback']=bom_evidence
                _evidence.data['bom_readback']=bom_evidence
            for summary_key in ('title_block','overall_dimensions','bom_balloon_sync'):
                if summary_key in _evidence.data:
                    receipt[summary_key]=_evidence.data[summary_key]
            if 'flat_DXF' in task['exports']:
                import solidworks_generator as sw
                from sheet_cad_delivery import export_sheet_dxf_pair

                self.activate(source_model)
                module = sw.ensure_solidworks_typelib()
                part = sw._as_interface(module, source_model, 'IPartDoc')
                bodies = part.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
                if len(bodies) != 1:
                    raise RuntimeError('钣金多实体需逐实体绑定展开特征，再生成下料图')
                stem = Path(task['filename']).stem
                cutting = folder / (stem + '-flat.dxf')
                reference = folder / (stem + '-bend-reference.dxf')
                self.guard()
                audit = export_sheet_dxf_pair(part, model_path, cutting, reference)
                _evidence.data['flat_export'] = audit
                cutting_issues = [issue for issue in audit['cutting_audit']['issues']
                                  if issue != 'native_flat_size_not_supplied']
                if cutting_issues:
                    raise RuntimeError('钣金展开轮廓需要复核：' + ', '.join(cutting_issues))
                receipt.update(flat_dxf=str(cutting), flat_bend_reference=str(reference), flat_export=audit)
            self.close_document(source_model)
            results.append({'task':task['id'],**receipt,'manufacturing_approved':False})
        return {'results':results,'native_status':'files_created_reopened','manufacturing_approved':False}
