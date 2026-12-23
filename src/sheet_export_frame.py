"""Bind an orthogonal export frame from the outer boundary (straight or circular-arc), never from holes."""
import math
from pathlib import Path


def _point_on_arc_span(pt, center, a0, sweep):
    ang = math.atan2(pt[1] - center[1], pt[0] - center[0])
    if sweep >= 0:
        offset = (ang - a0) % math.tau
        return offset <= sweep + 1e-9 or offset >= math.tau - 1e-9
    offset = (a0 - ang) % math.tau
    return offset <= (-sweep) + 1e-9 or offset >= math.tau - 1e-9


def _extract_outer_curve(profile):
    """Extract exact line+arc outer boundary segments with bounded complexity."""
    from profile_sanitize import _arc_midpoint, _sweep_through_mid
    if not profile.closed or profile.is_bend:
        return None
    if profile.kind.upper() == 'CIRCLE' and profile.circle_center is not None and profile.circle_radius is not None:
        r = float(profile.circle_radius)
        c = (float(profile.circle_center[0]), float(profile.circle_center[1]))
        if not math.isfinite(r) or r <= 1e-6:
            return None
        return {'kind': 'circle', 'center': c, 'radius': r}
    segs = profile.curve_segments
    if not segs or len(segs) > 500:
        return None
    parsed = []
    for s in segs:
        p0 = (float(s.start[0]), float(s.start[1]))
        p1 = (float(s.end[0]), float(s.end[1]))
        if not all(math.isfinite(v) for v in (*p0, *p1)):
            return None
        if s.center is None or abs(s.sweep_angle) <= 1e-10:
            length = math.dist(p0, p1)
            if length <= 1e-7:
                continue
            parsed.append({'kind': 'line', 'start': p0, 'end': p1, 'length': length})
        else:
            c = (float(s.center[0]), float(s.center[1]))
            r = math.dist(p0, c)
            sweep = float(s.sweep_angle)
            mid = _arc_midpoint(s)
            if mid is None or not math.isfinite(r) or r <= 1e-6 or not math.isfinite(sweep):
                return None
            a0 = math.atan2(p0[1] - c[1], p0[0] - c[0])
            parsed.append({
                'kind': 'arc', 'start': p0, 'end': p1, 'mid': mid,
                'center': c, 'radius': r, 'a0': a0, 'sweep': sweep,
                'length': r * abs(sweep),
            })
    if not parsed:
        return None
    return {'kind': 'segments', 'segments': parsed}


def _map_outer_segments(segs, sc, dc, ix, iy, sx, sy):
    from profile_sanitize import _sweep_through_mid

    def mp(pt):
        v = (pt[0] - sc[0], pt[1] - sc[1])
        return (dc[0] + sx * v[ix], dc[1] + sy * v[iy])

    out = []
    for seg in segs:
        if seg['kind'] == 'line':
            out.append({
                'kind': 'line',
                'start': mp(seg['start']),
                'end': mp(seg['end']),
                'length': seg['length'],
            })
        else:
            s_m = mp(seg['start'])
            e_m = mp(seg['end'])
            m_m = mp(seg['mid'])
            c_m = mp(seg['center'])
            a0 = math.atan2(s_m[1] - c_m[1], s_m[0] - c_m[0])
            sweep = _sweep_through_mid(c_m, s_m, m_m, e_m)
            out.append({
                'kind': 'arc',
                'start': s_m, 'end': e_m, 'mid': m_m,
                'center': c_m, 'radius': seg['radius'],
                'a0': a0, 'sweep': sweep, 'length': seg['length'],
            })
    return out


def _sample_segments(segs, sagitta_mm=0.001, max_samples=15000):
    pts = []
    arc_mids = []
    for seg in segs:
        if seg['kind'] == 'line':
            p0, p1 = seg['start'], seg['end']
            steps = max(2, min(32, int(math.ceil(seg['length'] / 5.0))))
            for k in range(steps + 1):
                t = k / steps
                pts.append((p0[0] + t * (p1[0] - p0[0]), p0[1] + t * (p1[1] - p0[1])))
        else:
            c, r, a0, sw = seg['center'], seg['radius'], seg['a0'], seg['sweep']
            cos_arg = max(-1.0, min(1.0, 1.0 - sagitta_mm / max(r, 0.01)))
            half_step = max(0.015, math.acos(cos_arg))
            steps = max(4, min(256, int(math.ceil(abs(sw) / (2.0 * half_step)))))
            for k in range(steps + 1):
                ang = a0 + sw * (k / steps)
                pts.append((c[0] + r * math.cos(ang), c[1] + r * math.sin(ang)))
            arc_mids.append((seg['mid'], r))
        if len(pts) > max_samples:
            raise ValueError('曲边采样超出预算，请分件核对')
    return pts, arc_mids


def _dist_point_to_seg(pt, seg):
    if seg['kind'] == 'line':
        s, e = seg['start'], seg['end']
        dx, dy = e[0] - s[0], e[1] - s[1]
        d2 = dx * dx + dy * dy
        t = max(0.0, min(1.0, ((pt[0] - s[0]) * dx + (pt[1] - s[1]) * dy) / d2)) if d2 > 1e-24 else 0.0
        return math.dist(pt, (s[0] + t * dx, s[1] + t * dy))
    c, r = seg['center'], seg['radius']
    if _point_on_arc_span(pt, c, seg['a0'], seg['sweep']):
        return abs(math.dist(pt, c) - r)
    return min(math.dist(pt, seg['start']), math.dist(pt, seg['end']))


def _segments_match(mapped, dst, tolerance_mm):
    perim_m = sum(s['length'] for s in mapped)
    perim_d = sum(s['length'] for s in dst)
    if abs(perim_m - perim_d) > max(tolerance_mm * 2.5, 0.05):
        return False
    arc_len_m = sum(s['length'] for s in mapped if s['kind'] == 'arc')
    arc_len_d = sum(s['length'] for s in dst if s['kind'] == 'arc')
    # Reject polyline approximations of circular arcs even when densely sampled.
    if abs(arc_len_m - arc_len_d) > max(tolerance_mm * 2.5, 0.05):
        return False
    pts_m, arcs_m = _sample_segments(mapped)
    pts_d, arcs_d = _sample_segments(dst)
    for pt in pts_m:
        if min(_dist_point_to_seg(pt, s) for s in dst) > tolerance_mm:
            return False
    for pt in pts_d:
        if min(_dist_point_to_seg(pt, s) for s in mapped) > tolerance_mm:
            return False
    # Every arc midpoint must lie on a matching-radius arc on the opposite contour.
    dst_arcs = [s for s in dst if s['kind'] == 'arc']
    map_arcs = [s for s in mapped if s['kind'] == 'arc']
    rad_tol = max(tolerance_mm * 2.5, 0.05)
    for mid, r in arcs_m:
        if not any(_dist_point_to_seg(mid, s) <= tolerance_mm and abs(s['radius'] - r) <= rad_tol for s in dst_arcs):
            return False
    for mid, r in arcs_d:
        if not any(_dist_point_to_seg(mid, s) <= tolerance_mm and abs(s['radius'] - r) <= rad_tol for s in map_arcs):
            return False
    return True


def check_export_holes(source, cutting, profile, *, scale=None, preserve_holes=False, part_resize=None, tolerance_mm=.02):
    from cad_analyzer import analyze_cad_file, primitive_bounds
    from profile_edit import resize_profile_dimensions
    from profile_sanitize import densify_closed_profile
    from profile_selection import outermost_containing_profile_index
    from sheet_hole_compare import AXIS_MAPS, compare_sheet_holes, _normalize_slots
    from sheet_cad_delivery import audit_cutting_dxf
    from sheet_desktop_delivery import sha

    norm_resize = None
    if part_resize is not None:
        from sheet_part_resize import normalize_part_resize_spec
        norm_resize = normalize_part_resize_spec(part_resize, expected_profile=profile)

    hashes = {str(Path(p).resolve()): sha(p) for p in (source, cutting)}
    result = {
        'status': 'frame_review_required',
        'frame_basis': 'outer_boundary_only_no_hole_fitting',
        'file_sha256': hashes,
        'source_profile': profile,
        'scale': scale,
        'preserve_holes': preserve_holes,
        **({'part_resize': norm_resize} if norm_resize is not None else {}),
        'native_api_transform_verified': False,
        'production_approved': False,
    }
    # Reuse the input/unit/parameter validation without claiming an alignment.
    compare_sheet_holes(source, cutting, profile=profile, scale=scale, preserve_holes=preserve_holes, part_resize=norm_resize)
    a = _normalize_slots(analyze_cad_file(source))
    i = profile - 1
    b = primitive_bounds(a.profiles[i])
    w, h = b[2] - b[0], b[3] - b[1]
    if norm_resize is not None:
        from sheet_part_resize import apply_part_resize
        a, _ = apply_part_resize(a, i, norm_resize)
        b = primitive_bounds(densify_closed_profile(a.profiles[i]))
        w, h = b[2] - b[0], b[3] - b[1]
    elif scale is not None:
        a = resize_profile_dimensions(a, i, width_mm=w * scale, height_mm=h * scale, preserve_circle_holes=preserve_holes)
        b = primitive_bounds(a.profiles[i])
        w, h = b[2] - b[0], b[3] - b[1]
    audit = audit_cutting_dxf(cutting, expected_size_mm=[w, h])
    if audit['issues']:
        locations = audit['topology'].get('issue_locations', [])[:6]
        points = '、'.join(f"({x:g}, {y:g})" for x,y in (item['xy_mm'] for item in locations))
        details = '；问题位置（mm）' + points if points else ''
        raise ValueError('下料切割路径未通过检查' + details)
    observed = analyze_cad_file(cutting)
    outer = [j for j in range(len(observed.profiles)) if outermost_containing_profile_index(observed.profiles, j) == j]
    if len(outer) != 1:
        raise ValueError('下料文件应只有一个外轮廓')

    src_curve = _extract_outer_curve(a.profiles[i])
    dst_curve = _extract_outer_curve(observed.profiles[outer[0]])
    if src_curve is None or dst_curve is None:
        return dict(result, reason='curved_or_complex_outer_frame_not_supported')

    if src_curve['kind'] == 'circle' or dst_curve['kind'] == 'circle':
        if src_curve['kind'] == 'circle' and dst_curve['kind'] == 'circle' and abs(src_curve['radius'] - dst_curve['radius']) <= tolerance_mm:
            matches = list(AXIS_MAPS)
        else:
            matches = []
    else:
        ob = primitive_bounds(observed.profiles[outer[0]])
        sc = ((b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0)
        dc = ((ob[0] + ob[2]) / 2.0, (ob[1] + ob[3]) / 2.0)
        matches = []
        for name, (ix, iy, sx, sy) in AXIS_MAPS.items():
            if any(abs(actual_ext - exp_ext) > tolerance_mm for actual_ext, exp_ext in zip((ob[2] - ob[0], ob[3] - ob[1]), ((w, h)[ix], (w, h)[iy]))):
                continue
            mapped = _map_outer_segments(src_curve['segments'], sc, dc, ix, iy, sx, sy)
            if _segments_match(mapped, dst_curve['segments'], tolerance_mm):
                matches.append(name)

    if any(sha(p) != h_val for p, h_val in hashes.items()):
        raise ValueError('定位期间图纸变化')
    result['candidate_axis_maps'] = matches
    if not matches:
        return dict(
            result,
            status='mismatch',
            reason='outer_frame_mismatch',
        )
    if len(matches) > 1:
        candidate_comparisons = []
        for axis_name in matches:
            comp = compare_sheet_holes(
                source, cutting, profile=profile, axis_map=axis_name,
                scale=scale, preserve_holes=preserve_holes, part_resize=norm_resize, tolerance_mm=tolerance_mm,
            )
            if comp['file_sha256'] != hashes:
                raise ValueError('孔槽检查期间图纸变化')
            candidate_comparisons.append((axis_name, comp))
        matched_comparisons = [
            (axis_name, comp) for axis_name, comp in candidate_comparisons if comp['geometry_matches_declared_frame']
        ]
        if len(matched_comparisons) == len(matches):
            first_map, first_comp = matched_comparisons[0]
            return dict(
                result,
                status='matched',
                axis_map=first_map,
                outer_frame_verified=True,
                symmetry_invariant=True,
                hole_comparison=first_comp,
            )
        if not matched_comparisons:
            return dict(
                result,
                status='mismatch',
                reason='holes_mismatch_under_all_candidate_frames',
            )
        return dict(
            result,
            status='frame_review_required',
            reason='outer_frame_ambiguous',
        )
    comparison = compare_sheet_holes(
        source, cutting, profile=profile, axis_map=matches[0],
        scale=scale, preserve_holes=preserve_holes, part_resize=norm_resize, tolerance_mm=tolerance_mm,
    )
    if comparison['file_sha256'] != hashes:
        raise ValueError('孔槽检查期间图纸变化')
    return dict(
        result,
        status='matched' if comparison['geometry_matches_declared_frame'] else 'mismatch',
        axis_map=matches[0],
        outer_frame_verified=True,
        hole_comparison=comparison,
    )
