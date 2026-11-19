"""Evidence-backed region and role proposals. Never confirms production values."""
from collections import Counter
import re
from types import SimpleNamespace

from drawing_notes import annotate_sheet_parts, parse_thickness_value, reading_order
from drawing_styles import looks_red


_OTHER_THICKNESS_UNIT = re.compile(r'\d\s*(?:cm\b|厘米|inch(?:es)?\b|in\b|英寸|米(?!米)|m\b|["″])', re.I)


def _append_thickness(region, value, source, evidence, method, dependencies):
    # Legacy note parsing returns millimetres without parsing arbitrary units.
    # Keep incompatible explicit units visible instead of labelling them mm.
    if _OTHER_THICKNESS_UNIT.search(source):
        region.setdefault('rejected_parameter_sources', []).append({
            'source_text': source, 'sources': evidence, 'reason': 'unsupported_thickness_unit'})
        if 'thickness_unit_unconfirmed' not in region['pending']:
            region['pending'].append('thickness_unit_unconfirmed')
        return
    region['parameters'].append({'name': 'thickness', 'value': value, 'unit': 'mm',
        'range': [0.3, 12.0], 'range_basis': 'legacy_parser_supported_range', 'sources': evidence,
        'source_text': source, 'method': method, 'dependencies': dependencies, 'confirmed': False})


def _bounds(points):
    return [min(p[0] for p in points), min(p[1] for p in points),
            max(p[0] for p in points), max(p[1] for p in points)]


def _contains(outer, inner, tolerance=1e-6):
    return (outer[0]-tolerance <= inner[0] and outer[1]-tolerance <= inner[1]
            and outer[2]+tolerance >= inner[2] and outer[3]+tolerance >= inner[3])


def _geometry_bounds(row):
    geometry = row['geometry'] or {}
    if row['type'] in {'ARC', 'CIRCLE'}:
        x, y = geometry['center'][:2]
        radius = geometry['radius']
        # Full-circle envelope is conservative for an arc; no chord loses its bulge.
        return [x-radius, y-radius, x+radius, y+radius]
    points = geometry.get('points') or [geometry[k] for k in ('start', 'end') if k in geometry]
    return _bounds(points) if points else None


def propose_regions(rows, plan, *, units_confirmed, layout_name='Model', callouts=None):
    """Reuse legacy contour and note parsing without granting CAD authority.

    Bounding-box associations are candidates only, not proof of containment or
    of matching orthographic views. Keep nested contours visible (holes/frames).
    """
    rows = [row for row in rows if row['layout'] == layout_name]
    features = (plan or {}).get('features', [])
    by_id = {row['id']: row for row in rows}
    regions = []
    for feature in features:
        if feature['type'] != 'contour':
            continue
        points = feature['params'].get('points', [])
        if len(points) < 3:
            continue
        sources = [by_id[source] for source in feature['sources'] if source in by_id]
        if not sources or any(row['flags'] for row in sources):
            continue
        bounds = _bounds(points)
        for row in sources:
            envelope = _geometry_bounds(row)
            if envelope:
                bounds = [min(bounds[0], envelope[0]), min(bounds[1], envelope[1]),
                          max(bounds[2], envelope[2]), max(bounds[3], envelope[3])]
        regions.append({'id': layout_name+'/region-'+feature['id'], 'layout': layout_name,
                        'contour_feature': feature['id'],
                        'sources': list(dict.fromkeys(feature['sources'])), 'bounds': bounds,
                        'entity_candidates': [], 'nested_region_candidates': [],
                        'parameters': [], 'pending': ['outline_vs_hole_or_frame', 'geometric_associations_unconfirmed'],
                        'confirmed': False})
        if layout_name.casefold() != 'model':
            regions[-1]['pending'].append('layout_scale_and_view_mapping_unconfirmed')

    for region in regions:
        for other in regions:
            if other is not region and _contains(region['bounds'], other['bounds']):
                region['nested_region_candidates'].append(other['id'])
        for row in rows:
            if row['flags'] or row.get('annotation_parent_id'):
                continue
            envelope = _geometry_bounds(row)
            if envelope and _contains(region['bounds'], envelope):
                region['entity_candidates'].append(row['id'])

    ordered = reading_order([(i, tuple(region['bounds'])) for i, region in enumerate(regions)])
    for number, index in enumerate(ordered, 1):
        regions[index]['reading_order'] = number

    text_rows = [row for row in rows if row['type'] in {'TEXT', 'MTEXT', 'ATTRIB'}
                 and row['geometry'] and not row['flags'] and not row.get('annotation_parent_id')]
    texts = [SimpleNamespace(text=row['geometry']['text'], x=row['geometry']['insert'][0],
                             y=row['geometry']['insert'][1], height=row['geometry'].get('height', 0))
             for row in text_rows]
    # Unknown drawing units must not affect font-size thresholds or distances.
    notes = annotate_sheet_parts([(i, tuple(r['bounds'])) for i, r in enumerate(regions)], texts) if units_confirmed else {}
    for i, region in enumerate(regions):
        note = notes.get(i)
        if note and note.thickness_mm is not None:
            evidence = [row['id'] for row in text_rows
                        if parse_thickness_value(row['geometry']['text'], allow_bare=True) ==
                        (note.thickness_mm, note.thickness_source)]
            if evidence:
                _append_thickness(region, note.thickness_mm, note.thickness_source, evidence,
                                  'legacy_partition_text', ['region_assignment', 'text_height'])
        # Preserve explicit local conflicting notes instead of silently choosing one.
        for row in text_rows if units_confirmed else ():
            point = row['geometry']['insert']
            if not _contains(region['bounds'], [point[0], point[1], point[0], point[1]]):
                continue
            parsed = parse_thickness_value(row['geometry']['text'], allow_bare=False)
            if parsed and not any(row['id'] in p['sources'] for p in region['parameters']):
                _append_thickness(region, parsed[0], parsed[1], [row['id']],
                                  'explicit_local_text', ['region_assignment'])
        values = {p['value'] for p in region['parameters'] if p['name'] == 'thickness'}
        if len(values) > 1:
            region['pending'].append('conflicting_thickness_sources')
        if not values:
            region['pending'].append('thickness_source_missing')
        if note and note.quantity_source:
            region['quantity_candidate'] = {'value': note.quantity, 'source_text': note.quantity_source,
                                             'confirmed': False}

    roles = []
    for row in rows:
        candidates = []
        if row['type'] == 'DIMENSION':
            candidates.append({'role': 'dimension_annotation', 'basis': 'entity_type'})
        elif row['type'] in {'TEXT', 'MTEXT', 'ATTRIB'}:
            candidates.append({'role': 'annotation', 'basis': 'entity_type'})
        elif row['type']=='LEADER':
            candidates.append({'role':'leader_annotation','basis':'entity_type'})
        if row.get('annotation_parent_id'):
            candidates.append({'role':'dimension_component','basis':row['annotation_parent_id']})
        if row['geometry'] and not row['flags'] and not row.get('annotation_parent_id'):
            for feature in features:
                if row['id'] in feature['sources']:
                    role = {'contour': 'closed_contour', 'hole': 'hole',
                            'bend_line_candidate': 'open_straight_feature'}.get(feature['type'])
                    if role:
                        candidates.append({'role': role, 'basis': feature['id']})
            if row['type'] in {'LINE', 'ARC', 'LWPOLYLINE', 'POLYLINE'}:
                layer = row['effective_layer'].upper()
                linetype = row['effective_linetype'].upper()
                for role, hints, value in (
                    ('bend', ('BEND', 'FOLD', '折弯'), layer),
                    ('weld_mark', ('WELD', '焊', '打码'), layer),
                    ('centerline', ('CENTER',), linetype),
                    ('centerline', ('中心', '轴线'), layer),
                    ('hidden_edge', ('HIDDEN',), linetype)):
                    if any(hint in value for hint in hints):
                        candidates.append({'role': role, 'basis': 'style_hint_only'})
                rgb=row.get('effective_rgb')
                if rgb and looks_red(*rgb) and row.get('style_visible',True):
                    candidates.append({'role':'manufacturing_mark','basis':'red_color_hint_only'})
        linked_targets = []
        ambiguous_hits = []
        for entry in (callouts or {}).get('entries', []):
            if entry.get('status') == 'linked_candidate' and entry.get('intent') in {'non_bend_mark', 'reverse_bend', 'weld_instruction'}:
                for target in entry.get('targets', []):
                    if target['entity_id'] == row['id']:
                        linked_targets.append({
                            **target,
                            'intent': entry['intent'],
                            'leader_id': entry.get('leader_id'),
                            'note_ids': list(entry.get('note_ids', ())),
                            'source_texts': list(entry.get('source_texts', ())),
                        })
            elif entry.get('status') == 'ambiguous':
                for target in entry.get('targets', []):
                    if target['entity_id'] == row['id']:
                        ambiguous_hits.append({
                            'leader_id': entry.get('leader_id'),
                            'intent': entry.get('intent'),
                            'note_ids': list(entry.get('note_ids', ())),
                            'source_texts': list(entry.get('source_texts', ())),
                            'reasons': list(entry.get('pending', ())),
                        })
        for target in linked_targets:
            role_name = (
                'reverse_bend' if target['intent'] == 'reverse_bend'
                else 'weld_instruction_target' if target['intent'] == 'weld_instruction'
                else 'weld_or_stamp_mark'
            )
            candidates.append({
                'role': role_name,
                'basis': 'leader_annotation',
                'segment_index': target['segment_index'],
                'intent': target['intent'],
                'leader_id': target['leader_id'],
                'note_ids': target['note_ids'],
                'source_texts': target['source_texts'],
            })
        hinted = {
            ('weld_mark' if c['role'] in {'weld_or_stamp_mark', 'weld_instruction_target'} else c['role'])
            for c in candidates if c['basis'] in {'style_hint_only', 'leader_annotation'}
        }
        if 'reverse_bend' in hinted:
            hinted.discard('bend')
        pending_reasons = ['role_conflict'] if len(hinted) > 1 else ['operator_role_confirmation']
        linked_intents = {t['intent'] for t in linked_targets}
        if len(linked_intents) > 1:
            pending_reasons.append('conflicting_text_callouts')
            if 'role_conflict' not in pending_reasons:
                pending_reasons.append('role_conflict')
        if any(t['intent'] == 'non_bend_mark' for t in linked_targets):
            pending_reasons.append('non_bend_callout_evidence_requires_review')
        if any(t['intent'] == 'weld_instruction' for t in linked_targets):
            pending_reasons.append('weld_callout_evidence_requires_review')
        if any(t['intent'] == 'reverse_bend' for t in linked_targets):
            pending_reasons.append('reverse_bend_direction_reference_required')
        if ambiguous_hits:
            pending_reasons.append('ambiguous_callout_intersection')
        has_style_mark_hint = any(
            (c.get('basis') == 'style_hint_only' and c.get('role') == 'weld_mark')
            or c.get('basis') == 'red_color_hint_only'
            for c in candidates
        )
        if linked_targets:
            text_evidence_status = 'leader_linked_text'
        elif ambiguous_hits:
            text_evidence_status = 'ambiguous_callout_hit'
        elif has_style_mark_hint:
            text_evidence_status = 'style_only_no_text_evidence'
        else:
            text_evidence_status = 'none'
        role_row = {
            'entity_id': row['id'],
            'candidates': candidates,
            'pending': pending_reasons,
            'text_evidence_status': text_evidence_status,
            'confirmed': False,
        }
        if ambiguous_hits:
            role_row['ambiguous_callout_hits'] = ambiguous_hits
        roles.append(role_row)

    links = []
    for index, first in enumerate(regions):
        a = first['bounds']
        for second in regions[index+1:]:
            b = second['bounds']
            if _contains(a, b) or _contains(b, a):
                continue
            for axis, lo, hi, cross_lo, cross_hi in (('x', 0, 2, 1, 3), ('y', 1, 3, 0, 2)):
                # Relative tolerance after millimetre conversion; not a drawing scale guess.
                tolerance = max(0.05, max(a[hi]-a[lo], b[hi]-b[lo])*0.001)
                separated = a[cross_hi] < b[cross_lo] or b[cross_hi] < a[cross_lo]
                if units_confirmed and separated and abs(a[lo]-b[lo]) <= tolerance and abs(a[hi]-b[hi]) <= tolerance:
                    links.append({'regions': [first['id'], second['id']], 'aligned_axis': axis,
                                  'basis': 'aligned_equal_projected_span', 'confirmed': False,
                                  'pending': ['same_part_identity', 'projection_convention', 'feature_correspondence']})
    return {'status': 'review_required', 'regions': regions, 'roles': roles,
            'view_links': links, 'region_count': len(regions),
            'role_counts': dict(Counter(c['role'] for role in roles for c in role['candidates'])),
            'confirmed': False, 'native_write_allowed': False}


def region_briefs(analysis, limit=20):
    """Bounded UI/AI data; full source annotations remain in local evidence."""
    ordered = sorted(analysis['regions'], key=lambda region: region.get('reading_order', 0))
    return [{'id': r['id'], 'layout': r['layout'], 'reading_order': r.get('reading_order'), 'bounds': r['bounds'],
             'parameters': [{key: p[key] for key in ('name', 'value', 'unit', 'confirmed')}
                            for p in r['parameters'][:3]],
             'parameter_count': len(r['parameters']), 'pending': r['pending'],
             'confirmed': False} for r in ordered[:limit]]
