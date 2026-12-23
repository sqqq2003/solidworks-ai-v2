"""Preview and resize a standalone SolidWorks part through an owned work copy."""
from collections import Counter
from pathlib import Path
import json
import math
import shutil
import subprocess
import sys

from roller_variant.native import sha


def _source(path):
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.casefold() != '.sldprt':
        raise ValueError('请选择 SolidWorks 零件（.SLDPRT）')
    return path


def _geometry(model, sw, module):
    part = sw._as_interface(module, model, 'IPartDoc')
    bodies = part.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
    boxes, cylinders, cylinder_details, planes = [], [], [], []
    rd = sw._com_read
    for raw_body in bodies:
        faces = sw._as_interface(module, raw_body, 'IBody2').GetFaces() or ()
        if not faces:
            raise RuntimeError('实体没有可读取的面')
        for raw_face in faces:
            face = sw._as_interface(module, raw_face, 'IFace2')
            box = tuple(float(v) * 1000 for v in rd(face, 'GetBox'))
            if len(box) != 6 or not all(map(math.isfinite, box)):
                raise RuntimeError('模型包络读取失败')
            boxes.append(box)
            surface = sw._as_interface(module, rd(face, 'GetSurface'), 'ISurface')
            if rd(surface, 'IsCylinder'):
                params = rd(surface, 'CylinderParams')
                if params and len(params) >= 7:
                    diam_mm = abs(float(params[6])) * 2000
                    c_axis = (float(params[3]), float(params[4]), float(params[5]))
                    norm_c = math.sqrt(sum(v * v for v in c_axis)) or 1.0
                    c_axis = tuple(v / norm_c for v in c_axis)
                    c_origin = (float(params[0]) * 1000, float(params[1]) * 1000, float(params[2]) * 1000)
                    cylinders.append((diam_mm, box))
                    cylinder_details.append({
                        'diameter_mm': diam_mm,
                        'axis': c_axis,
                        'origin_mm': c_origin,
                        'box_mm': box,
                    })
            elif rd(surface, 'IsPlane'):
                pp = rd(surface, 'PlaneParams')
                if pp and len(pp) >= 3:
                    normal = (float(pp[0]), float(pp[1]), float(pp[2]))
                    norm_p = math.sqrt(sum(v * v for v in normal)) or 1.0
                    normal = tuple(v / norm_p for v in normal)
                    planes.append({
                        'normal': normal,
                        'box_mm': box,
                    })
    if not boxes or not cylinders:
        raise RuntimeError('此入口需要可读取的实体和圆柱面，以核对滚筒轴端或方管圆孔')
    lower = tuple(min(box[i] for box in boxes) for i in range(3))
    upper = tuple(max(box[i + 3] for box in boxes) for i in range(3))
    return dict(
        lower=lower,
        upper=upper,
        cylinders=cylinders,
        cylinder_details=cylinder_details,
        planes=planes,
        bodies=len(bodies),
        faces=len(boxes),
    )


def _span(snapshot):
    return tuple(round(b - a, 3) for a, b in zip(snapshot['lower'], snapshot['upper']))


def _measure_wall_thickness(snapshot, axis):
    planes = snapshot.get('planes')
    cyl_details = snapshot.get('cylinder_details')
    if planes is None and cyl_details is None:
        return None
    lower, upper = snapshot['lower'], snapshot['upper']
    total_axial = upper[axis] - lower[axis]
    transverse = [i for i in range(3) if i != axis]

    # 1. Check rectangular hollow cavity (square/rectangular tube) via inner/outer long planes.
    rect_walls = []
    if planes:
        for ti in transverse:
            outer_lo, outer_hi = lower[ti], upper[ti]
            mid_ti = (outer_lo + outer_hi) / 2.0
            span_ti = outer_hi - outer_lo
            lo_candidates = []
            hi_candidates = []
            for p in planes:
                n = p['normal']
                box = p['box_mm']
                if abs(n[axis]) >= 0.05 or abs(n[ti]) <= 0.95:
                    continue
                if total_axial > 1.0 and (box[axis + 3] - box[axis]) <= 0.5 * total_axial:
                    continue
                coord = (box[ti] + box[ti + 3]) / 2.0
                if outer_lo + 0.05 < coord < mid_ti - 0.05:
                    lo_candidates.append(round(coord - outer_lo, 3))
                elif mid_ti + 0.05 < coord < outer_hi - 0.05:
                    hi_candidates.append(round(outer_hi - coord, 3))
            if lo_candidates and hi_candidates:
                rect_walls.append(min(lo_candidates))
                rect_walls.append(min(hi_candidates))
    if rect_walls:
        unique_walls = sorted({round(w, 3) for w in rect_walls})
        return {
            'kind': 'rectangular_hollow',
            'thicknesses_mm': sorted(rect_walls),
            'unique_mm': unique_walls,
        }

    # 2. Check coaxial hollow cylinder (roller/round tube) via overlapping long axial cylinders.
    if cyl_details:
        axial_long = [
            c for c in cyl_details
            if abs(c['axis'][axis]) > 0.9 and (c['box_mm'][axis + 3] - c['box_mm'][axis]) > 40.0
        ]
        cyl_walls = []
        for i, outer in enumerate(axial_long):
            d_out = outer['diameter_mm']
            ob = outer['box_mm']
            for j, inner in enumerate(axial_long):
                if i == j:
                    continue
                d_in = inner['diameter_mm']
                if not (0.5 * d_out <= d_in < d_out - 0.05):
                    continue
                ib = inner['box_mm']
                overlap = min(ob[axis + 3], ib[axis + 3]) - max(ob[axis], ib[axis])
                if overlap <= 40.0:
                    continue
                if all(
                    abs((outer['origin_mm'][ti] if outer.get('origin_mm') else (ob[ti] + ob[ti + 3]) / 2.0)
                        - (inner['origin_mm'][ti] if inner.get('origin_mm') else (ib[ti] + ib[ti + 3]) / 2.0)) <= 0.2
                    for ti in transverse
                ):
                    cyl_walls.append(round((d_out - d_in) / 2.0, 3))
        if cyl_walls:
            return {
                'kind': 'cylindrical_hollow',
                'thicknesses_mm': sorted(cyl_walls),
                'unique_mm': sorted({round(w, 3) for w in cyl_walls}),
            }

    return {'kind': 'not_modeled_hollow', 'thicknesses_mm': [], 'unique_mm': []}


def _extract_shaft_end_signatures(snapshot, axis, centered):
    cyl_details = snapshot.get('cylinder_details')
    if cyl_details is None:
        return None
    lower, upper = snapshot['lower'], snapshot['upper']
    transverse = [i for i in range(3) if i != axis]
    diam_counts = Counter()
    short_segments = []
    for item in cyl_details:
        if abs(item['axis'][axis]) <= 0.9:
            continue
        diam = round(float(item['diameter_mm']), 3)
        diam_counts[diam] += 1
        box = item['box_mm']
        start, end = box[axis], box[axis + 3]
        span = end - start
        if span <= 40.0:
            mid = (start + end) / 2.0
            before_end = mid - lower[axis]
            after_end = upper[axis] - mid
            anchor = 'center' if centered else ('start' if before_end <= after_end else 'end')
            offset = round(mid - (lower[axis] + upper[axis]) / 2.0, 3) if centered else round(min(before_end, after_end), 3)
            cross = tuple(round(box[j] - lower[j % 3], 3) for ti in transverse for j in (ti, ti + 3))
            short_segments.append({
                'diameter_mm': diam,
                'span_mm': round(span, 3),
                'anchor': anchor,
                'offset_mm': offset,
                'cross': cross,
            })
    short_segments.sort(key=lambda r: (r['diameter_mm'], r['anchor'], r['offset_mm'], r['span_mm'], r['cross']))
    return {
        'diameter_counts': dict(sorted(diam_counts.items())),
        'short_segments': short_segments,
    }


def _extract_hole_signatures(snapshot, axis, centered):
    lower, upper = snapshot['lower'], snapshot['upper']
    transverse = [i for i in range(3) if i != axis]
    cyl_details = snapshot.get('cylinder_details')
    if cyl_details is not None:
        items = [
            (float(c['diameter_mm']), c['box_mm'])
            for c in cyl_details
            if abs(c['axis'][axis]) <= 0.9
        ]
    else:
        items = [
            (float(diam), box)
            for diam, box in snapshot.get('cylinders', ())
            if (box[axis + 3] - box[axis]) <= 40.0
        ]
    holes = []
    mid_axis = (lower[axis] + upper[axis]) / 2.0
    for diam, box in items:
        start, end = box[axis], box[axis + 3]
        mid = (start + end) / 2.0
        before_end = mid - lower[axis]
        after_end = upper[axis] - mid
        anchor = 'center' if centered else ('start' if before_end <= after_end else 'end')
        offset = round(mid - mid_axis, 3) if centered else round(min(before_end, after_end), 3)
        trans_coords = tuple(
            round((box[ti] + box[ti + 3]) / 2.0 - lower[ti], 3)
            for ti in transverse
        )
        depth_mm = round(max(box[ti + 3] - box[ti] for ti in transverse), 3)
        holes.append({
            'diameter_mm': round(diam, 3),
            'transverse_mm': trans_coords,
            'anchor': anchor,
            'axial_offset_mm': offset,
            'depth_mm': depth_mm,
        })
    holes.sort(key=lambda h: (h['diameter_mm'], h['anchor'], h['axial_offset_mm'], h['transverse_mm'], h['depth_mm']))
    return holes


def _extract_end_cuts(snapshot, axis):
    planes = snapshot.get('planes')
    if planes is None:
        return None
    lower, upper = snapshot['lower'], snapshot['upper']
    cuts = {'start': [], 'end': []}
    for p in planes:
        n_axis = abs(float(p['normal'][axis]))
        if n_axis <= 0.05:
            continue
        box = p['box_mm']
        angle_deg = round(math.degrees(math.acos(min(1.0, n_axis))), 2)
        if abs(box[axis] - lower[axis]) <= 0.5:
            cuts['start'].append(angle_deg)
        if abs(box[axis + 3] - upper[axis]) <= 0.5:
            cuts['end'].append(angle_deg)
    cuts['start'].sort()
    cuts['end'].sort()
    return cuts


def _values_close_seq(a_seq, b_seq, tol=0.05):
    return len(a_seq) == len(b_seq) and all(
        math.isclose(float(a), float(b), rel_tol=0, abs_tol=tol) for a, b in zip(a_seq, b_seq)
    )


def _hole_match(a, b, tol=0.05):
    return (
        math.isclose(a['diameter_mm'], b['diameter_mm'], rel_tol=0, abs_tol=tol)
        and a['anchor'] == b['anchor']
        and math.isclose(a['axial_offset_mm'], b['axial_offset_mm'], rel_tol=0, abs_tol=tol)
        and _values_close_seq(a['transverse_mm'], b['transverse_mm'], tol=tol)
        and math.isclose(a['depth_mm'], b['depth_mm'], rel_tol=0, abs_tol=tol)
    )


def _match_hole_lists(expected_holes, actual_holes, tol=0.05):
    if len(expected_holes) != len(actual_holes):
        return False, expected_holes, actual_holes
    remaining = list(actual_holes)
    unmatched_exp = []
    for eh in expected_holes:
        idx = next((k for k, ah in enumerate(remaining) if _hole_match(eh, ah, tol=tol)), None)
        if idx is None:
            unmatched_exp.append(eh)
        else:
            remaining.pop(idx)
    return not unmatched_exp and not remaining, unmatched_exp, remaining


def audit_geometry_items(before, after, axis, target, centered):
    """Itemized save-reopen verification of length, section, shaft ends, wall, holes, end cuts, topology."""
    deviations = []
    itemized = {}

    # 1. Length
    before_len = round(_span(before)[axis], 3)
    after_len = round(_span(after)[axis], 3)
    len_ok = math.isclose(after_len, float(target), rel_tol=0, abs_tol=0.05)
    itemized['length'] = {
        'status': 'passed' if len_ok else 'deviation',
        'passed': len_ok,
        'before_mm': before_len,
        'expected_mm': round(float(target), 3),
        'actual_mm': after_len,
    }
    if not len_ok:
        deviations.append({
            'item': 'length',
            'label': '总长',
            'expected': round(float(target), 3),
            'actual': after_len,
            'message': f'总长偏差：期望 {round(float(target), 3)} mm，实测 {after_len} mm',
        })

    # 2. Section
    transverse = [i for i in range(3) if i != axis]
    before_sec = [round(_span(before)[i], 3) for i in transverse]
    after_sec = [round(_span(after)[i], 3) for i in transverse]
    sec_ok = _values_close_seq(before_sec, after_sec, tol=0.05)
    itemized['section'] = {
        'status': 'passed' if sec_ok else 'deviation',
        'passed': sec_ok,
        'expected_mm': before_sec,
        'actual_mm': after_sec,
    }
    if not sec_ok:
        deviations.append({
            'item': 'section',
            'label': '截面尺寸',
            'expected': before_sec,
            'actual': after_sec,
            'message': f'截面尺寸偏差：原件 {before_sec} mm，改型后 {after_sec} mm',
        })

    # 3. Shaft end diameters
    before_shaft = _extract_shaft_end_signatures(before, axis, centered)
    after_shaft = _extract_shaft_end_signatures(after, axis, centered)
    if before_shaft is None or after_shaft is None:
        itemized['shaft_end_diameters'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_cylinder_axis_details',
        }
    elif not before_shaft['diameter_counts'] and not after_shaft['diameter_counts']:
        itemized['shaft_end_diameters'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_axial_cylinders',
        }
    else:
        counts_ok = before_shaft['diameter_counts'] == after_shaft['diameter_counts']
        segs_ok = len(before_shaft['short_segments']) == len(after_shaft['short_segments'])
        if segs_ok:
            rem_segs = list(after_shaft['short_segments'])
            for es in before_shaft['short_segments']:
                match_idx = next(
                    (
                        k for k, asg in enumerate(rem_segs)
                        if math.isclose(es['diameter_mm'], asg['diameter_mm'], rel_tol=0, abs_tol=0.05)
                        and es['anchor'] == asg['anchor']
                        and math.isclose(es['offset_mm'], asg['offset_mm'], rel_tol=0, abs_tol=0.05)
                        and math.isclose(es['span_mm'], asg['span_mm'], rel_tol=0, abs_tol=0.05)
                        and _values_close_seq(es['cross'], asg['cross'], tol=0.05)
                    ),
                    None,
                )
                if match_idx is None:
                    segs_ok = False
                    break
                rem_segs.pop(match_idx)
        shaft_ok = counts_ok and segs_ok
        itemized['shaft_end_diameters'] = {
            'status': 'passed' if shaft_ok else 'deviation',
            'passed': shaft_ok,
            'expected_diameters': before_shaft['diameter_counts'],
            'actual_diameters': after_shaft['diameter_counts'],
            'short_segment_count_expected': len(before_shaft['short_segments']),
            'short_segment_count_actual': len(after_shaft['short_segments']),
        }
        if not shaft_ok:
            deviations.append({
                'item': 'shaft_end_diameters',
                'label': '轴端直径与短轴段定位',
                'expected': before_shaft,
                'actual': after_shaft,
                'message': (
                    f"轴端直径/短轴段偏差：期望 {before_shaft['diameter_counts']}（{len(before_shaft['short_segments'])}段），"
                    f"实测 {after_shaft['diameter_counts']}（{len(after_shaft['short_segments'])}段）"
                ),
            })

    # 4. Wall thickness
    before_wall = _measure_wall_thickness(before, axis)
    after_wall = _measure_wall_thickness(after, axis)
    if before_wall is None or after_wall is None:
        itemized['wall_thickness'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_plane_or_cylinder_details',
        }
    elif before_wall['kind'] == 'not_modeled_hollow' and after_wall['kind'] == 'not_modeled_hollow':
        itemized['wall_thickness'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'not_modeled_hollow',
        }
    else:
        wall_ok = (
            before_wall['kind'] == after_wall['kind']
            and _values_close_seq(before_wall['thicknesses_mm'], after_wall['thicknesses_mm'], tol=0.05)
        )
        itemized['wall_thickness'] = {
            'status': 'passed' if wall_ok else 'deviation',
            'passed': wall_ok,
            'kind': before_wall['kind'],
            'expected_mm': before_wall['thicknesses_mm'],
            'actual_mm': after_wall['thicknesses_mm'],
        }
        if not wall_ok:
            deviations.append({
                'item': 'wall_thickness',
                'label': '壁厚',
                'expected': before_wall,
                'actual': after_wall,
                'message': f"壁厚偏差：原件 {before_wall['thicknesses_mm']} mm，改型后 {after_wall['thicknesses_mm']} mm",
            })

    # 5. Hole positions
    before_holes = _extract_hole_signatures(before, axis, centered)
    after_holes = _extract_hole_signatures(after, axis, centered)
    if not before_holes and not after_holes:
        itemized['hole_positions'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_transverse_holes',
        }
    else:
        holes_ok, unmatched_exp, unmatched_act = _match_hole_lists(before_holes, after_holes, tol=0.05)
        itemized['hole_positions'] = {
            'status': 'passed' if holes_ok else 'deviation',
            'passed': holes_ok,
            'hole_count_expected': len(before_holes),
            'hole_count_actual': len(after_holes),
            'expected': before_holes,
            'actual': after_holes,
        }
        if not holes_ok:
            deviations.append({
                'item': 'hole_positions',
                'label': '孔位与孔径',
                'expected': unmatched_exp if len(before_holes) == len(after_holes) else before_holes,
                'actual': unmatched_act if len(before_holes) == len(after_holes) else after_holes,
                'message': (
                    f"孔位/孔径偏差：原件 {len(before_holes)} 个孔，改型后 {len(after_holes)} 个孔；"
                    f"未匹配期望={unmatched_exp[:3]}，未匹配实测={unmatched_act[:3]}"
                ),
            })

    # 6. End cuts
    before_cuts = _extract_end_cuts(before, axis)
    after_cuts = _extract_end_cuts(after, axis)
    if before_cuts is None or after_cuts is None:
        itemized['end_cuts'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_plane_details',
        }
    elif not any(before_cuts.values()) and not any(after_cuts.values()):
        itemized['end_cuts'] = {
            'status': 'not_applicable',
            'passed': True,
            'reason': 'no_planar_end_faces',
        }
    else:
        cuts_ok = (
            _values_close_seq(before_cuts['start'], after_cuts['start'], tol=0.5)
            and _values_close_seq(before_cuts['end'], after_cuts['end'], tol=0.5)
        )
        itemized['end_cuts'] = {
            'status': 'passed' if cuts_ok else 'deviation',
            'passed': cuts_ok,
            'expected_deg': before_cuts,
            'actual_deg': after_cuts,
        }
        if not cuts_ok:
            deviations.append({
                'item': 'end_cuts',
                'label': '端切角度',
                'expected': before_cuts,
                'actual': after_cuts,
                'message': f"端切角度/端面偏差：原件 {before_cuts}，改型后 {after_cuts}",
            })

    # 7. Topology
    topo_ok = (before['bodies'], before['faces']) == (after['bodies'], after['faces'])
    itemized['topology'] = {
        'status': 'passed' if topo_ok else 'deviation',
        'passed': topo_ok,
        'expected': [before['bodies'], before['faces']],
        'actual': [after['bodies'], after['faces']],
    }
    if not topo_ok:
        deviations.append({
            'item': 'topology',
            'label': '实体与面数量',
            'expected': [before['bodies'], before['faces']],
            'actual': [after['bodies'], after['faces']],
            'message': f"拓扑数量偏差：原件 bodies={before['bodies']}, faces={before['faces']}；改型后 bodies={after['bodies']}, faces={after['faces']}",
        })

    return {'itemized_checks': itemized, 'deviations': deviations}


def _interface(snapshot, axis, centered):
    lower, upper = snapshot['lower'], snapshot['upper']
    transverse = [i for i in range(3) if i != axis]
    entries = []
    for diameter, box in snapshot['cylinders']:
        start, end = box[axis], box[axis + 3]
        # Longitudinal cylinders may grow with the part. Short faces and holes
        # retain their length and are checked against the selected axial datum.
        span = end - start
        midpoint = (start + end) / 2
        before, after = midpoint - lower[axis], upper[axis] - midpoint
        axial = ('long',) if span > 40 else (
            ('center', round(midpoint - (lower[axis] + upper[axis]) / 2, 3), round(span, 3))
            if centered else ('start' if before <= after else 'end', round(min(before, after), 3), round(span, 3))
        )
        cross = tuple(round(box[j] - lower[j % 3], 3) for i in transverse for j in (i, i + 3))
        entries.append((round(diameter, 3), cross, axial))
    return Counter(entries)


def compare_geometry(before, after, axis, target, centered):
    return {
        'length': math.isclose(_span(after)[axis], target, rel_tol=0, abs_tol=.05),
        'section': all(_span(before)[i] == _span(after)[i] for i in range(3) if i != axis),
        'topology': (before['bodies'], before['faces']) == (after['bodies'], after['faces']),
        'cylindrical_interfaces': _interface(before, axis, centered) == _interface(after, axis, centered),
    }


def resize_comparison(before, after, axis, centered):
    transverse = max((index for index in range(3) if index != axis),
                     key=lambda index: _span(before)[index])

    def project(snapshot):
        low, high = snapshot['lower'], snapshot['upper']
        longitudinal = (low[axis] + high[axis]) / 2 if centered else low[axis]
        lateral = (low[transverse] + high[transverse]) / 2
        markers = set()
        for diameter, bounds in snapshot['cylinders']:
            if bounds[axis + 3] - bounds[axis] > 40:
                continue
            x = (bounds[axis] + bounds[axis + 3]) / 2 - longitudinal
            y = (bounds[transverse] + bounds[transverse + 3]) / 2 - lateral
            markers.add((round(x, 3), round(y, 3), round(diameter, 3)))
        return {
            'bounds_mm': [round(low[axis] - longitudinal, 3), round(low[transverse] - lateral, 3),
                          round(high[axis] - longitudinal, 3), round(high[transverse] - lateral, 3)],
            'cylinder_markers': sorted(markers),
        }

    return {'axis': 'XYZ'[axis], 'transverse': 'XYZ'[transverse],
            'alignment': 'center' if centered else 'start',
            'original': project(before), 'resized': project(after)}


def _capture(model):
    import solidworks_generator as sw
    from roller_variant.native import ensure_configuration
    module = sw.ensure_solidworks_typelib()
    rd = sw._com_read
    config = rd(rd(rd(model, 'ConfigurationManager'), 'ActiveConfiguration'), 'Name')
    ensure_configuration(model, config)
    geometry = _geometry(model, sw, module)
    bounds = _span(geometry)
    axis = max(range(3), key=bounds.__getitem__)
    candidates = {}
    linear_raw = {}
    for feature in sw._features(model, module):
        display = rd(feature, 'GetFirstDisplayDimension')
        while display is not None:
            dimension = sw._as_interface(module, display, 'IDisplayDimension').GetDimension2(0)
            if dimension is not None:
                name = '@'.join(rd(dimension, 'FullName').split('@')[:2])
                value = float(rd(dimension, 'SystemValue')) * 1000
                try:
                    dim_type = int(rd(dimension, 'GetType'))
                except Exception:
                    dim_type = 0
                if math.isclose(value, bounds[axis], rel_tol=0, abs_tol=.01):
                    candidates[name] = round(value, 3)
                if dim_type == 0 and math.isfinite(value) and 5.0 < value <= bounds[axis] + 0.01:
                    linear_raw[name] = round(value, 3)
            display = feature.GetNextDisplayDimension(display)
    all_linear_dimensions = dict(sorted(linear_raw.items(), key=lambda kv: (-kv[1], kv[0])))
    dimension_mode = 'exact_total_length' if candidates else 'manual_delta_dimension'
    return dict(
        configuration=config,
        span_mm=bounds,
        axis=axis,
        candidates=candidates,
        all_linear_dimensions=all_linear_dimensions,
        dimension_mode=dimension_mode,
    ), geometry


def compute_target_dimension_value(preview, dimension, target_mm):
    """Compute target driving-dimension value from exact total-length or manual delta selection."""
    target = float(target_mm)
    candidates = preview.get('candidates') or {}
    all_linear = preview.get('all_linear_dimensions') or {}
    available = {**all_linear, **candidates}
    if not math.isfinite(target) or target <= 0 or dimension not in available:
        raise ValueError('请选择已预览的驱动尺寸并填写有效目标总长')
    before_total = float(preview['span_mm'][preview['axis']])
    dim_before = float(available[dimension])
    delta = round(target - before_total, 4)
    if dimension in candidates:
        mode = 'exact_total_length'
        dim_target = round(target, 4)
    else:
        mode = 'manual_delta_dimension'
        dim_target = round(dim_before + delta, 4)
    if not math.isfinite(dim_target) or dim_target <= 0:
        raise ValueError(f'所选驱动尺寸 {dimension} 目标值 ({dim_target:g} mm) 必须大于 0')
    return {
        'mode': mode,
        'dimension': dimension,
        'before_total_mm': before_total,
        'target_total_mm': target,
        'delta_mm': delta,
        'dim_before_mm': dim_before,
        'dim_target_mm': dim_target,
    }


def _native(sw_exe, operation):
    from ql5050px.native_machine import NativeMachineDriver
    from sw_owned_launch import sheet_batch_session
    from sw_session import current_lease, run_on_task_sta

    def work():
        with sheet_batch_session(sw_exe):
            return operation(NativeMachineDriver(current_lease(), Path.cwd()))

    return run_on_task_sta(work, timeout=240, task_name='existing-part-resize')


def _read(driver, path):
    model = driver.open_document(path, readonly=True)
    try:
        return _capture(model)
    finally:
        driver.close_document(model)


def preview_part(path, sw_exe):
    source = _source(path)
    revision = sha(source)

    def preview(driver):
        if driver.guard().GetDocumentDependencies2(str(source), True, False, False):
            raise ValueError('此零件含外部依赖，请走装配副本改型')
        data, _ = _read(driver, source)
        if sha(source) != revision:
            raise RuntimeError('原件已变化，请重新预览')
        if not data.get('candidates') and not data.get('all_linear_dimensions'):
            raise ValueError('未找到与实体总长一致的原生尺寸，也未读取到可用线性驱动尺寸')
        return {**data, 'source': str(source), 'source_sha256': revision}

    return _native(sw_exe, preview)


def resize_part(preview, dimension, target_mm, centered, output, sw_exe):
    from part_verification import assert_native_save
    from ql5050px.native_machine import read_member
    from roller_variant.native import ensure_configuration

    source = _source(preview['source'])
    dim_plan = compute_target_dimension_value(preview, dimension, target_mm)
    target = dim_plan['target_total_mm']
    dim_target = dim_plan['dim_target_mm']
    if sha(source) != preview['source_sha256']:
        raise ValueError('原件已变化，请重新预览')
    root = Path(output).expanduser().resolve()

    def execute(driver):
        if driver.guard().GetDocumentDependencies2(str(source), True, False, False):
            raise ValueError('此零件含外部依赖，请走装配副本改型')
        root.mkdir(parents=True, exist_ok=False)
        copy = root / (source.stem + '-改长.SLDPRT')
        result = dict(source=str(source), copy=str(copy), dimension=dimension, target_mm=target,
                      dimension_mode=dim_plan['mode'],
                      dimension_before_mm=dim_plan['dim_before_mm'],
                      dimension_target_mm=dim_target,
                      source_sha256=preview['source_sha256'], centered=bool(centered), production_approved=False)
        try:
            shutil.copy2(source, copy)
            if sha(copy) != preview['source_sha256']:
                raise RuntimeError('工作副本与预览的原件不一致')
            model = driver.open_document(copy)
            try:
                ensure_configuration(model, preview['configuration'])
                state, before = _capture(model)
                state_dims = {**(state.get('all_linear_dimensions') or {}), **(state.get('candidates') or {})}
                prev_dims = {**(preview.get('all_linear_dimensions') or {}), **(preview.get('candidates') or {})}
                if (state['span_mm'] != tuple(preview['span_mm']) or
                        state['configuration'] != preview['configuration'] or
                        state['axis'] != preview['axis'] or
                        state_dims.get(dimension) != prev_dims.get(dimension)):
                    raise RuntimeError('模型尺寸或配置与预览不一致')
                parameter = model.Parameter(dimension)
                if parameter is None:
                    raise RuntimeError('驱动尺寸已无法定位')
                driver.guard()
                configurations = read_member(model, 'GetConfigurationNames') or ()
                if tuple(configurations) == (preview['configuration'],):
                    parameter.SystemValue = dim_target / 1000
                elif int(parameter.SetSystemValue3(dim_target / 1000, 3, [preview['configuration']])) != 0:
                    raise RuntimeError('此配置的驱动尺寸写入失败')
                if not read_member(model, 'EditRebuild3'):
                    raise RuntimeError('SolidWorks 重建失败')
                saved, errors, _ = model.Save3(1, 0, 0)
                if not saved:
                    raise RuntimeError(f'保存失败，SolidWorks 错误码 {errors}')
                assert_native_save(copy, errors)
            finally:
                driver.close_document(model)
            reopened, after = _read(driver, copy)
            reopened_dims = {**(reopened.get('all_linear_dimensions') or {}), **(reopened.get('candidates') or {})}
            actual_dim_val = reopened_dims.get(dimension)
            checks = compare_geometry(before, after, preview['axis'], target, centered)
            checks['configuration'] = reopened['configuration'] == preview['configuration']
            checks['dimension'] = actual_dim_val is not None and math.isclose(
                float(actual_dim_val), dim_target, rel_tol=0, abs_tol=0.05
            )
            checks['source_hash'] = sha(source) == preview['source_sha256']
            audit = audit_geometry_items(before, after, preview['axis'], target, centered)
            itemized = audit['itemized_checks']
            deviations = list(audit['deviations'])
            if not checks['configuration']:
                deviations.append({
                    'item': 'configuration',
                    'label': '激活配置',
                    'expected': preview['configuration'],
                    'actual': reopened['configuration'],
                    'message': f"配置偏差：期望 {preview['configuration']!r}，实测 {reopened['configuration']!r}",
                })
            if not checks['dimension']:
                deviations.append({
                    'item': 'dimension',
                    'label': '驱动尺寸读回',
                    'expected': round(dim_target, 3),
                    'actual': actual_dim_val,
                    'message': f"驱动尺寸 {dimension} 偏差：期望 {round(dim_target, 3)} mm，实测 {actual_dim_val} mm",
                })
            checks['shaft_end_diameters'] = itemized['shaft_end_diameters']['passed']
            checks['wall_thickness'] = itemized['wall_thickness']['passed']
            checks['hole_positions'] = itemized['hole_positions']['passed']
            checks['end_cuts'] = itemized['end_cuts']['passed']
            result.update(
                configuration=preview['configuration'],
                dimension_after_mm=actual_dim_val,
                allowed_changes=['length'],
                preserved_interfaces=[
                    'section',
                    'shaft_end_diameters',
                    'wall_thickness',
                    'hole_positions',
                    'end_cuts',
                    'topology',
                ],
                before_mm=_span(before),
                after_mm=_span(after),
                checks=checks,
                itemized_checks=itemized,
                deviations=deviations,
                comparison=resize_comparison(before, after, preview['axis'], centered),
                status='verified' if (all(checks.values()) and not deviations) else 'needs_review',
            )
        except Exception as error:
            result.update(status='failed', error=str(error))
        if copy.exists():
            result['copy_sha256'] = sha(copy)
        (root / '原件改长复验.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
        return result

    return _native(sw_exe, execute)


def call_resize_worker(action, *arguments, timeout=600.0):
    """Use a fresh process for each native lease, including after preview."""
    from runtime_env_selector import resolve_cli_python
    try:
        completed = subprocess.run(
            [resolve_cli_python(sys.executable), '-X', 'utf8', str(Path(__file__).resolve()), action],
            input=json.dumps(arguments, ensure_ascii=False), encoding='utf-8', errors='replace',
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except subprocess.TimeoutExpired as exc:
        limit_text = f'{float(timeout):g}' if timeout is not None else '未知'
        raise TimeoutError(
            f'原件改型子进程执行超时（超过 {limit_text} 秒未返回，已停止等待；'
            '未强制结束 SolidWorks 进程，请检查是否有弹窗阻塞）'
        ) from exc
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith('PART_RESIZE_RESULT '):
            response = json.loads(line.removeprefix('PART_RESIZE_RESULT '))
            if 'error' in response:
                raise RuntimeError(response['error'])
            return response['result']
    raise RuntimeError(completed.stderr.strip() or '原件改型进程未返回结果')


if __name__ == '__main__':
    try:
        action = {'preview': preview_part, 'resize': resize_part}[sys.argv[1]]
        response = {'result': action(*json.load(sys.stdin))}
    except Exception as error:
        response = {'error': str(error)}
    print('PART_RESIZE_RESULT ' + json.dumps(response, ensure_ascii=False), flush=True)
