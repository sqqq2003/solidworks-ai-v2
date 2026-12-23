"""Read-only comparison under a declared axis mapping, never infer a frame from holes."""
import hashlib
import math
from dataclasses import replace
from pathlib import Path

AXIS_MAPS = {
    'xy': (0, 1, 1, 1), '-xy': (0, 1, -1, 1), 'x-y': (0, 1, 1, -1), '-x-y': (0, 1, -1, -1),
    'yx': (1, 0, 1, 1), '-yx': (1, 0, -1, 1), 'y-x': (1, 0, 1, -1), '-y-x': (1, 0, -1, -1),
}


def _hole_rectangle(hole):
    """Strictly recognize a closed 4-corner orthogonal straight-sided rectangular hole at any angle."""
    if not hole.closed or hole.is_bend or hole.kind.upper() == 'CIRCLE':
        return None
    segs = hole.curve_segments
    if not segs or any(s.center is not None for s in segs):
        return None
    if math.dist(segs[-1].end, segs[0].start) > 1e-3:
        return None
    pts = []
    for idx, seg in enumerate(segs):
        nxt = segs[(idx + 1) % len(segs)]
        if math.dist(seg.end, nxt.start) > 1e-3:
            return None
        if not pts or math.dist(pts[-1], seg.start) > 1e-5:
            pts.append((float(seg.start[0]), float(seg.start[1])))
    if len(pts) < 4:
        return None
    # Merge consecutive collinear straight segments (e.g. split edge on exported LINE_LOOP).
    changed = True
    while changed and len(pts) >= 4:
        changed = False
        n = len(pts)
        for i in range(n):
            p_prev = pts[(i - 1) % n]
            p_cur = pts[i]
            p_next = pts[(i + 1) % n]
            u = (p_cur[0] - p_prev[0], p_cur[1] - p_prev[1])
            v = (p_next[0] - p_cur[0], p_next[1] - p_cur[1])
            lu, lv = math.hypot(*u), math.hypot(*v)
            if lu <= 1e-5 or lv <= 1e-5:
                pts.pop(i)
                changed = True
                break
            cross = abs(u[0] * v[1] - u[1] * v[0])
            dot = u[0] * v[0] + u[1] * v[1]
            if cross <= 1e-4 * lu * lv and dot > 0:
                pts.pop(i)
                changed = True
                break
    if len(pts) != 4:
        return None
    edges = []
    lengths = []
    for i in range(4):
        p0, p1 = pts[i], pts[(i + 1) % 4]
        vec = (p1[0] - p0[0], p1[1] - p0[1])
        length = math.hypot(*vec)
        if not math.isfinite(length) or length <= 1e-4:
            return None
        edges.append(vec)
        lengths.append(length)
    if abs(lengths[0] - lengths[2]) > 2e-3 or abs(lengths[1] - lengths[3]) > 2e-3:
        return None
    for i in range(4):
        u, v = edges[i], edges[(i + 1) % 4]
        lu, lv = lengths[i], lengths[(i + 1) % 4]
        if abs(u[0] * v[0] + u[1] * v[1]) > 2e-3 * lu * lv:
            return None
    area2 = abs(sum(pts[i][0] * pts[(i + 1) % 4][1] - pts[(i + 1) % 4][0] * pts[i][1] for i in range(4)))
    if area2 <= 1e-6:
        return None
    cx = sum(p[0] for p in pts) / 4.0
    cy = sum(p[1] for p in pts) / 4.0
    side_a = (lengths[0] + lengths[2]) * 0.5
    side_b = (lengths[1] + lengths[3]) * 0.5
    return (cx, cy), [[p[0], p[1]] for p in pts], min(side_a, side_b), max(side_a, side_b)


def _normalize_slots(analysis):
    from profile_edit import _hole_capsule
    profiles = []
    for hole in analysis.profiles:
        candidate = replace(hole, kind='LINE_LOOP') if hole.kind.upper() in ('LWPOLYLINE', 'POLYLINE') else hole
        profiles.append(candidate if (_hole_capsule(candidate) is not None or _hole_rectangle(candidate) is not None) else hole)
    return replace(analysis, profiles=tuple(profiles))


def _features(analysis, index):
    from profile_edit import _hole_capsule
    from profile_selection import contained_hole_indices
    features = []
    for i in contained_hole_indices(analysis.profiles, index):
        hole = analysis.profiles[i]
        capsule = _hole_capsule(hole)
        if capsule is not None:
            a, b, r = capsule
            features.append({
                'profile': i + 1,
                'kind': 'circle' if hole.kind.upper() == 'CIRCLE' else 'obround',
                'a': a, 'b': b, 'radius_mm': r,
                'center': [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2],
                'width_mm': 2 * r,
                'length_mm': math.dist(a, b) + 2 * r,
            })
            continue
        rect = _hole_rectangle(hole)
        if rect is not None:
            center, corners, width_mm, length_mm = rect
            features.append({
                'profile': i + 1,
                'kind': 'rectangle',
                'corners': corners,
                'center': [center[0], center[1]],
                'width_mm': width_mm,
                'length_mm': length_mm,
            })
            continue
        raise ValueError('存在尚未支持对照的孔型，不能跳过该孔')
    if len(features) > 1000:
        raise ValueError('孔槽对照最多1000个，需分件检查')
    return features


def _rectangle_corner_error(corners_a, corners_b):
    rev = list(reversed(corners_a))
    orders = [corners_a[k:] + corners_a[:k] for k in range(4)] + [rev[k:] + rev[:k] for k in range(4)]
    return min(max(math.dist(p, q) for p, q in zip(order, corners_b)) for order in orders)


def compare_sheet_holes(source, cutting, *, profile, axis_map=None, scale=None, preserve_holes=False, part_resize=None, tolerance_mm=.02):
    from cad_analyzer import analyze_cad_file, primitive_bounds
    from profile_selection import outermost_containing_profile_index
    from profile_edit import resize_profile_dimensions
    from profile_sanitize import densify_closed_profile
    from sheet_cad_delivery import audit_cutting_dxf
    if type(profile) is not int or profile < 1:
        raise ValueError('需要明确的来源外轮廓编号（从1开始）')
    if type(tolerance_mm) not in (float, int) or not math.isfinite(tolerance_mm) or not 0 < tolerance_mm <= .1:
        raise ValueError('对照公差必须大于0且不超过0.1 mm')
    if part_resize is not None and (scale is not None or preserve_holes):
        raise ValueError('逐件改尺寸参数与旧版缩放比例不能同时指定')
    if type(preserve_holes) is not bool or (preserve_holes and scale is None):
        raise ValueError('保持孔槽尺寸需要明确缩放比例')
    if scale is not None and (type(scale) not in (float, int) or not math.isfinite(scale) or scale <= 0):
        raise ValueError('缩放倍数须为有限正数')
    norm_resize = None
    if part_resize is not None:
        from sheet_part_resize import normalize_part_resize_spec
        norm_resize = normalize_part_resize_spec(part_resize, expected_profile=profile)
    if axis_map is not None and axis_map not in AXIS_MAPS:
        raise ValueError('不支持该坐标映射')
    source = Path(source).resolve(strict=True)
    cutting = Path(cutting).resolve(strict=True)
    for path in (source, cutting):
        if path.suffix.casefold() != '.dxf' or path.stat().st_size > 50 * 1024 * 1024:
            raise ValueError('仅检查50MB以内的DXF工作文件')
    sha = lambda path: hashlib.sha256(path.read_bytes()).hexdigest()
    before = {str(p): sha(p) for p in (source, cutting)}
    import ezdxf
    from dxf_extract.geometry import UNITS_TO_MM
    if ezdxf.readfile(source).units not in UNITS_TO_MM:
        raise ValueError('来源DXF单位尚未明确，不能推测为毫米')
    analysis = _normalize_slots(analyze_cad_file(source))
    index = profile - 1
    if not 0 <= index < len(analysis.profiles) or outermost_containing_profile_index(analysis.profiles, index) != index:
        raise ValueError('请选择来源零件外轮廓')
    bounds = primitive_bounds(analysis.profiles[index])
    w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
    if norm_resize is not None:
        from sheet_part_resize import apply_part_resize
        analysis, _ = apply_part_resize(analysis, index, norm_resize)
        bounds = primitive_bounds(densify_closed_profile(analysis.profiles[index]))
        w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
    elif scale is not None:
        analysis = resize_profile_dimensions(analysis, index, width_mm=w * scale, height_mm=h * scale, preserve_circle_holes=preserve_holes)
        bounds = primitive_bounds(analysis.profiles[index])
        w, h = bounds[2] - bounds[0], bounds[3] - bounds[1]
    report = {
        'scope': 'circle_obround_and_rectangle_comparison_under_declared_axis_map',
        'source': str(source), 'cutting': str(cutting),
        'file_sha256': before, 'profile': profile, 'axis_map': axis_map, 'scale': scale,
        'preserve_holes': preserve_holes, 'tolerance_mm': tolerance_mm,
        **({'part_resize': norm_resize} if norm_resize is not None else {}),
        'native_frame_verified': False, 'production_approved': False, 'issues': [],
    }
    if axis_map is None:
        return dict(report, status='alignment_required', geometry_matches_declared_frame=False, issues=['explicit_axis_mapping_required'])
    ix, iy, sx, sy = AXIS_MAPS[axis_map]
    size = [(w, h)[ix], (w, h)[iy]]
    audit = audit_cutting_dxf(cutting, expected_size_mm=size, tolerance_mm=tolerance_mm)
    report['cutting_audit'] = audit
    if audit['issues']:
        return dict(report, status='mismatch', geometry_matches_declared_frame=False, issues=['cutting_path_audit_failed'])
    observed = _normalize_slots(analyze_cad_file(cutting))
    outers = [i for i in range(len(observed.profiles)) if outermost_containing_profile_index(observed.profiles, i) == i]
    if len(outers) != 1:
        raise ValueError('下料文件应仅包含一个零件外轮廓')
    ob = primitive_bounds(observed.profiles[outers[0]])
    if any(abs(a - b) > tolerance_mm for a, b in zip((ob[2] - ob[0], ob[3] - ob[1]), size)):
        report['issues'].append('declared_axis_extent_mismatch')
    expected = _features(analysis, index)
    actual = _features(observed, outers[0])
    sc = ((bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2)
    oc = ((ob[0] + ob[2]) / 2, (ob[1] + ob[3]) / 2)

    def mapped(p):
        v = (p[0] - sc[0], p[1] - sc[1])
        return (oc[0] + sx * v[ix], oc[1] + sy * v[iy])

    for item in expected:
        item['center'] = list(mapped(item['center']))
        if item['kind'] == 'rectangle':
            item['corners'] = [list(mapped(c)) for c in item['corners']]
        else:
            item['a'] = mapped(item['a'])
            item['b'] = mapped(item['b'])
    report.update(expected=expected, actual=actual, expected_count=len(expected), actual_count=len(actual))
    if len(expected) != len(actual):
        report['issues'].append('hole_or_slot_count_mismatch')
    used = set()
    matches = []
    for e in expected:
        candidates = []
        for i, a in enumerate(actual):
            if (e['kind'] != a['kind'] or abs(e['width_mm'] - a['width_mm']) > tolerance_mm or
                    abs(e['length_mm'] - a['length_mm']) > tolerance_mm):
                continue
            if e['kind'] == 'rectangle':
                if math.dist(e['center'], a['center']) > tolerance_mm:
                    continue
                error = _rectangle_corner_error(e['corners'], a['corners'])
            else:
                error = min(
                    max(math.dist(e['a'], a['a']), math.dist(e['b'], a['b'])),
                    max(math.dist(e['a'], a['b']), math.dist(e['b'], a['a'])),
                )
            if error <= tolerance_mm:
                candidates.append((i, error))
        if len(candidates) != 1 or candidates[0][0] in used:
            report['issues'].append('missing_mismatched_or_ambiguous_hole')
            continue
        i, error = candidates[0]
        used.add(i)
        matches.append({'source_profile': e['profile'], 'cutting_profile': actual[i]['profile'], 'endpoint_error_mm': error})
    if len(used) != len(actual):
        report['issues'].append('unmatched_cutting_holes')
    if any(sha(Path(p)) != value for p, value in before.items()):
        raise ValueError('检查期间文件发生变化，请重新读取')
    report.update(
        matches=matches,
        status='matches_declared_frame_pending_engineering_review' if not report['issues'] else 'mismatch',
        geometry_matches_declared_frame=not report['issues'],
        files_unchanged=True,
    )
    return report
